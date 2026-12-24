"""The Sandbox: read an agent written for Google ADK, LangChain, OpenAI Agents or Palantir
Foundry, test how it reasons on the workspace's Gemini key, and add it as a draft. Same
paths, rules, messages and answers as the Next.js app (src/app/api/sandbox).

Anyone in the workspace may use it, as in Next.js. A test runs on the workspace's Gemini
connection (or the server's Gemini key) and counts towards usage and limits."""

import json
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.api.deps import CurrentUser, Session
from app.engine.runtime_choice import started
from app.export.js import UNDEFINED, or_, slice16, trim, truthy
from app.export.js import text as js_text
from app.llm.metering import LimitError
from app.repositories.identity import write_audit
from app.sandbox.bench import (
    all_examples,
    available_engines,
    bench_step,
    connected_kinds,
    parse_any,
    suggest_tool,
    tool_catalog,
)
from app.sandbox.js import clean, len16, lower, opt, prop, string
from app.sandbox.promote import Refused, checked_draft
from app.sandbox.readers import spread
from app.security.crypto import Secret

router = APIRouter(tags=["sandbox"])

FRAMEWORK_LABELS = {
    "gcp": "Google Cloud (GCP)",
    "azure": "Microsoft Azure",
    "aws": "Amazon Web Services (AWS)",
    "docker": "Docker Container",
    "adk": "Google ADK",
    "langchain": "LangChain",
    "foundry": "Palantir Foundry AIP",
    "openai": "OpenAI Swarm",
    "sandbox": "Sandbox",
}


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


async def _body(request: Request) -> dict[str, Any]:
    """`await req.json().catch(() => ({}))`."""
    try:
        body = json.loads(await request.body())
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _keys(request: Request) -> tuple[Secret, str | None]:
    s = request.app.state.settings
    return s.secrets, s.server_gemini_key


def _slice(v: Any, n: int) -> str:
    """String(v).slice(0, n), in UTF-16 units."""
    return slice16(string(v), n)


@router.get("/sandbox/templates", operation_id="sandboxTemplates")
async def get_templates(user: CurrentUser) -> dict:
    """Example agents for every supported framework, each with a couple of test prompts."""
    return {"examples": all_examples()}


@router.post("/sandbox/parse", operation_id="sandboxParse", response_model=None)
async def post_parse(request: Request, user: CurrentUser, session: Session) -> dict | JSONResponse:
    """What an agent's code does: the framework is detected unless one is named. With the
    Agent Studio action each imported tool most likely maps to, the catalogue to choose
    from, and which connections the workspace has."""
    body = await _body(request)
    code = body.get("code", UNDEFINED)
    framework = body.get("framework", UNDEFINED)
    if framework is UNDEFINED:
        framework = "auto"
    if not trim(string(or_(code, ""))):
        return _error(400, "Paste or upload the agent's code first.")
    if len16(string(code)) > 400_000:
        return _error(413, "That file is too large to read here.")
    language = body.get("language")
    try:
        agent = parse_any(string(code), framework, language if truthy(language) else None)
    except Exception as e:  # noqa: BLE001 - what could not be read is told
        return _error(422, f"The code could not be read: {e}")
    return {
        "agent": agent,
        "suggestions": [suggest_tool(t) for t in agent["tools"]],
        "catalog": tool_catalog(),
        "connected": await connected_kinds(session, user.org_id),
    }


@router.get("/sandbox/bench", operation_id="sandboxEngines")
async def get_engines(request: Request, user: CurrentUser, session: Session) -> dict:
    """Which models this workspace can test with."""
    secret, server_key = _keys(request)
    return {"engines": await available_engines(session, secret, server_key, user.org_id)}


@router.post("/sandbox/bench", operation_id="sandboxStep", response_model=None)
async def post_step(request: Request, user: CurrentUser, session: Session) -> dict | JSONResponse:
    """One step of a test: the conversation so far goes to the model, and what it said
    comes back with any tool calls it made. Nothing is executed; the tester supplies each
    tool's result and calls again."""
    body = await _body(request)
    engine, agent = body.get("engine"), body.get("agent")
    tools, transcript = body.get("tools"), body.get("transcript")
    if engine != "gemini":
        return _error(400, "Testing runs on Gemini: add a Gemini key under Connections.")
    if not truthy(opt(agent, "name")) or not isinstance(transcript, list) or not transcript:
        return _error(400, "Nothing to send yet.")
    if len(transcript) > 80:
        return _error(400, "This test has gone on long enough. Start a new one.")
    steps = prop(agent, "steps")
    secret, server_key = _keys(request)
    try:
        step = await bench_step(
            session,
            request.app.state.http,
            secret=secret,
            server_key=server_key,
            org_id=user.org_id,
            user_id=user.id,
            engine=engine,
            agent={
                "name": _slice(prop(agent, "name"), 120),
                "purpose": _slice(or_(prop(agent, "purpose"), ""), 2000),
                "instruction": _slice(or_(prop(agent, "instruction"), ""), 20000),
                "steps": [string(s) for s in steps][:40] if isinstance(steps, list) else [],
            },
            tools=tools[:40] if isinstance(tools, list) else [],
            transcript=transcript,
        )
    except LimitError as e:
        await session.commit()  # alerts sent on the way
        return _error(429, str(e))
    except Exception as e:  # noqa: BLE001 - every failure is told
        await session.commit()  # usage recorded on the way
        return _error(502, str(e) or "The model could not be reached.")
    await session.commit()
    return step


@router.post("/sandbox/promote", operation_id="sandboxPromote", response_model=None)
async def post_promote(request: Request, user: CurrentUser, session: Session) -> dict | JSONResponse:
    """Add the imported agent to the workspace as a draft. Nothing runs until it is
    published. What it may bring in is decided here (app/sandbox/promote.py), whatever was
    sent; `changes` says what was put right. (Next.js stored the draft before checking the framework label, so an odd
    label left a draft behind an error; here nothing is stored then.)"""
    try:
        body = json.loads(await request.body())
    except ValueError as e:
        return _error(500, str(e))
    try:
        spec = prop(body, "spec")
        if not truthy(spec) or not truthy(prop(spec, "name")):
            return _error(400, "Invalid agent specification to promote.")
        chosen = or_(prop(body, "name"), prop(spec, "name"))
        if not isinstance(chosen, str):
            raise TypeError("(name || spec.name).trim is not a function")
        agent_name = trim(chosen)
        archetype = or_(prop(spec, "archetype"), "analyst")
        description = or_(prop(spec, "purpose"), prop(spec, "brief"), "Imported agent from sandbox environment.")
        draft = {
            **spread(spec),
            "name": agent_name,
            "archetype": archetype,
            "domain": or_(prop(spec, "domain"), "General"),
            "purpose": or_(prop(spec, "purpose"), description),
            "brief": or_(prop(spec, "brief"), description),
            "steps": or_(prop(spec, "steps"), []),
            "tools": or_(prop(spec, "tools"), []),
            "guardrails": or_(
                prop(spec, "guardrails"),
                {
                    "maxSteps": 12,
                    "requireCitations": True,
                    "escalateOnAmbiguity": True,
                    "stayInScope": True,
                    "extra": "",
                },
            ),
            "output": or_(
                prop(spec, "output"),
                {"format": "Markdown summary report", "instructions": "Detail reasoning steps and action outcomes."},
            ),
            "inputs": or_(prop(spec, "inputs"), []),
            "skills": or_(prop(spec, "skills"), []),
            "sources": or_(prop(spec, "sources"), []),
            "trigger": or_(prop(spec, "trigger"), {"type": "manual"}),
        }
        framework = body.get("framework", UNDEFINED)
        if framework is UNDEFINED:
            framework = "sandbox"
        label = FRAMEWORK_LABELS.get(lower(framework, "framework"), framework)
    except TypeError as e:
        return _error(500, str(e))
    try:
        draft, changes = await checked_draft(
            session, user.org_id, clean(draft), adk_enabled=request.app.state.settings.adk_runtime_enabled
        )
    except Refused as e:
        return _error(400, str(e))
    draft = started(draft, request.app.state.settings)
    archetype = draft["archetype"]

    row = (
        await session.execute(
            text(
                """insert into agents (org_id, name, description, archetype, status, owner_id, draft_spec)
                   values (cast(:o as uuid), :name, :description, :archetype, 'draft', cast(:u as uuid),
                           cast(:spec as jsonb))
                   returning id::text as id, name"""
            ),
            {
                "o": user.org_id,
                "name": draft["name"],
                "description": js_text(description)[:20_000],
                "archetype": archetype,
                "u": user.id,
                "spec": json.dumps(draft),
            },
        )
    ).one()
    await write_audit(
        session, user.org_id, user.id, user.name, f"Promoted {string(label)} agent to workspace", "agent", row.id,
        {
            "name": row.name, "archetype": archetype, "framework": label,
            "toolsCount": len(draft["tools"]),
            "hasSource": truthy(body.get("sourceCode")),
            **({"changes": changes} if changes else {}),
        },
    )  # fmt: skip
    await session.commit()
    return {"ok": True, "agentId": row.id, "name": row.name, "changes": changes}
