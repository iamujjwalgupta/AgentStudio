"""The API other applications call: invoke an agent with a workspace API key, describe
that call (OpenAPI), and read a run back. Same paths, rules and answers as the Next.js
app (src/app/api/v1/agents/[id]/invoke, src/app/api/v1/runs/[id], src/lib/api-keys.ts,
src/lib/api-runs.ts).

A key runs the published version only, and only the agents it was made for; a
signed-in member of the workspace may call it too. Calls are server to server: no
cross-origin headers are sent, so a key never needs to sit in a web page.
"""

import asyncio
import contextlib
import math
import re
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from app.api.deps import Session, optional_user
from app.db import tenancy
from app.domain.schedule import to_iso_string
from app.engine.context import Deps, message_of
from app.engine.guardrails import dlp_options, mask_pii
from app.engine.orchestrator import start_run
from app.engine.run_start import budget_check
from app.export.js import number, text, truthy
from app.repositories.api_keys import PREFIX, hash_key
from app.repositories.mcp import tools_named
from app.repositories.platform import controls
from app.security.limits import check_rate_limit

router = APIRouter(tags=["public api"])

# The longest ?wait=true holds the request open.
MAX_WAIT_S = 240
_ID = re.compile(r"^[0-9a-f-]{36}$", re.I)


@dataclass
class Caller:
    kind: str  # "key" | "session"
    org_id: str
    user: dict[str, str]
    key: dict[str, Any] | None = None


def _presented_key(request: Request) -> str | None:
    """The key sent as `Authorization: Bearer as_live_…` (or `X-API-Key`), if any."""
    m = re.match(r"^Bearer\s+(.+)$", request.headers.get("authorization") or "", re.I)
    raw = (m.group(1).strip() if m else "") or (request.headers.get("x-api-key") or "").strip()
    return raw or None


async def resolve_caller(request: Request, session: Session) -> Caller | str:
    """Who is calling: an API key, or a person signed in. A request that carries a key
    is judged by the key alone, never by a cookie riding along. Returns why not as text."""
    deps = Deps.of(request.app)
    raw = _presented_key(request)
    if raw:
        if not raw.startswith(PREFIX):
            return "That is not an Agent Studio API key. Keys start with as_live_."
        key = await deps.one(
            """select k.id::text as id, k.org_id::text as org_id, k.name, k.prefix, k.agent_ids::text[] as agent_ids,
                      k.created_by::text as created_by, k.created_by_name,
                      (u.disabled_at is not null
                       or exists (select 1 from scim_users s
                                   where s.org_id = k.org_id and s.user_id = k.created_by and not s.active)) as ended
                 from api_keys k left join users u on u.id = k.created_by
                where k.key_hash = :h and k.revoked_at is null""",
            h=hash_key(raw),
        )
        if not key:
            return "That API key is not valid, or has been revoked."
        if not key["created_by"]:
            return "The account that created this API key no longer exists. Ask an admin for a new key."
        if key["ended"]:
            return "The person who created this API key no longer has access here. Ask an admin for a new key."
        platform = await controls(session, key["org_id"])
        if platform.suspended:
            return platform.why_suspended
        # Recorded at most once a minute, so a busy integration does not write on every call.
        with contextlib.suppress(Exception):  # a missed timestamp must not refuse the call
            await deps.q(
                """update api_keys set last_used_at = now()
                    where id = cast(:k as uuid)
                      and (last_used_at is null or last_used_at < now() - interval '1 minute')""",
                k=key["id"],
            )
        # Runs are started on behalf of the person who created the key, and say which key.
        tenancy.enter(key["org_id"])
        return Caller("key", key["org_id"], {"id": key["created_by"], "name": f"API key “{key['name']}”"}, key)
    me = await optional_user(request, session)
    if me is None:
        return (
            "Send an API key in the Authorization header (Bearer as_live_…). Admins create keys under Workspace → "
            "API keys."
        )
    return Caller("session", me.org_id, {"id": me.id, "name": me.name})


def origin_of(request: Request) -> str:
    """The address callers reached us on, as they see it (behind a proxy too)."""
    host = request.headers.get("x-forwarded-host") or request.headers.get("host")
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    return f"{proto}://{host}" if host else f"{request.url.scheme}://{request.url.netloc}"


def unfinished(status: str) -> bool:
    return status in ("running", "awaiting_approval", "awaiting_outcome_check")


MESSAGES = {
    "running": "The agent is still working. Ask the statusUrl again in a few seconds.",
    "awaiting_approval": "The agent is waiting for a person to approve an action in Agent Studio. Ask the statusUrl "
    "again later.",
    "completed": "Finished.",
    "rejected": "Stopped: a person rejected an action the agent wanted to take.",
    "awaiting_outcome_check": "The agent is waiting for a person to confirm whether an action happened. Ask the "
    "statusUrl again later.",
    "cancelled": "Stopped: someone cancelled the run. Anything it had already carried out was not undone.",
}


async def run_result(deps: Deps, run_id: str, origin: str) -> dict[str, Any] | None:
    """A run as another application sees it: where it has got to, its answer once there
    is one, and what it is waiting for when an action is held for a person."""
    run = await deps.one(
        """select r.id::text as id, r.org_id::text as org_id, r.agent_id::text as agent_id, a.name as agent_name,
                  r.version, r.status, r.spec,
                  r.output, r.error, r.review, r.dry_run, r.model, r.input_tokens, r.output_tokens, r.cost_usd,
                  r.started_at, r.ended_at
             from runs r join agents a on a.id = r.agent_id where r.id = cast(:r as uuid)""",
        r=run_id,
    )
    if not run:
        return None
    spec = run["spec"] or {}
    steps = await deps.q("select tool from run_steps where run_id = cast(:r as uuid) order by idx asc", r=run_id)
    held = (
        await deps.q(
            """select tool, created_at from approvals where run_id = cast(:r as uuid) and status = 'pending'
                order by created_at""",
            r=run_id,
        )
        if run["status"] == "awaiting_approval"
        else []
    )
    named = {}
    if held:
        async with deps.session() as s:
            named = await tools_named(s, run["org_id"], [h["tool"] for h in held])
    output = run["output"]
    guardrails = spec.get("guardrails") if isinstance(spec, dict) else None
    if output and isinstance(guardrails, dict) and truthy(guardrails.get("dlpEnabled")):
        # As in the TypeScript, the guardrails are passed as they are; they carry no
        # `enabled`, so the answer reads as stored (it was masked when the run finished).
        output = mask_pii(output, guardrails)["text"]
    return {
        "runId": run["id"],
        "agentId": run["agent_id"],
        "agentName": run["agent_name"],
        "version": run["version"],
        "status": run["status"],
        "message": MESSAGES.get(run["status"], "The run failed."),
        "output": output,
        "error": run["error"],
        # Completed runs only: "passed", or "needs_review" with what disagrees. A caller
        # acting on the output automatically should hold off until a person has looked.
        "review": (
            {"status": run["review"].get("status"), "issues": run["review"].get("issues") or []}
            if isinstance(run["review"], dict)
            else None
        ),
        "waitingFor": [
            {
                "action": named[h["tool"]].label if h["tool"] in named else h["tool"],
                "since": to_iso_string(h["created_at"]),
            }
            for h in held
        ],
        "dryRun": bool(run["dry_run"]),
        "stepsCount": len(steps),
        "toolsCalled": [s["tool"] for s in steps if s["tool"]],
        "usage": {
            "model": run["model"] or None,
            "inputTokens": run["input_tokens"] or 0,
            "outputTokens": run["output_tokens"] or 0,
            "costUsd": float(run["cost_usd"] or 0),
        },
        "startedAt": to_iso_string(run["started_at"]),
        "endedAt": to_iso_string(run["ended_at"]) if run["ended_at"] else None,
        "statusUrl": f"{origin}/api/v1/runs/{run['id']}",
        # The same run in Agent Studio, for a person to open.
        "runUrl": f"{origin}/runs/{run['id']}",
    }


async def wait_for_run(deps: Deps, run_id: str, seconds: float) -> None:
    """Polls until the run finishes or stops for approval, or the time is up."""
    until = asyncio.get_running_loop().time() + seconds
    while asyncio.get_running_loop().time() < until:
        r = await deps.one("select status from runs where id = cast(:r as uuid)", r=run_id)
        if not r or r["status"] != "running":
            return
        await asyncio.sleep(1)


async def _admit(request: Request, session: Any, agent_id: str) -> tuple[Caller, dict[str, Any]] | JSONResponse:
    caller = await resolve_caller(request, session)
    if isinstance(caller, str):
        return JSONResponse({"error": caller}, status_code=401)
    agent = (
        await Deps.of(request.app).one(
            """select id::text as id, org_id::text as org_id, name, status, draft_spec, published_ver from agents
                where id = cast(:a as uuid) and org_id = cast(:o as uuid)""",
            a=agent_id,
            o=caller.org_id,
        )
        if _ID.match(agent_id) and _is_uuid(agent_id)
        else None
    )
    covered = caller.key is None or caller.key["agent_ids"] is None or agent_id.lower() in caller.key["agent_ids"]
    if not agent or not covered:
        error = (
            f"The API key “{caller.key['name']}” is not allowed to run this agent. An admin can widen it under "
            "Workspace → API keys."
            if agent and caller.key is not None
            else "Agent not found"
        )
        return JSONResponse({"error": error}, status_code=403 if agent else 404)
    return caller, agent


def _is_uuid(v: str) -> bool:
    import uuid

    try:
        uuid.UUID(v)
    except ValueError:
        return False
    return True


async def _published(deps: Deps, agent: dict[str, Any]) -> tuple[Any, int | None]:
    if agent["published_ver"]:
        v = await deps.one(
            "select spec, version from agent_versions where agent_id = cast(:a as uuid) and version = :v",
            a=agent["id"],
            v=agent["published_ver"],
        )
        if v:
            return v["spec"], v["version"]
    return agent["draft_spec"], None


@router.options("/v1/agents/{agent_id}/invoke", include_in_schema=False)
async def invoke_options() -> Response:
    return Response(status_code=204)


@router.get("/v1/agents/{agent_id}/invoke", operation_id="describeInvoke", response_model=None)
async def describe(agent_id: str, request: Request, session: Session) -> dict | JSONResponse:
    """The OpenAPI 3.0 description of invoking this agent."""
    got = await _admit(request, session, agent_id)
    if isinstance(got, JSONResponse):
        return got
    _caller, agent = got
    spec, _ = await _published(Deps.of(request.app), agent)
    spec = spec if isinstance(spec, dict) else {}
    name = agent["name"]
    run_schema = {
        "type": "object",
        "properties": {
            "runId": {"type": "string"},
            "agentId": {"type": "string"},
            "agentName": {"type": "string"},
            "status": {
                "type": "string",
                "enum": [
                    "running",
                    "awaiting_approval",
                    "awaiting_outcome_check",
                    "completed",
                    "failed",
                    "rejected",
                    "cancelled",
                ],
            },
            "message": {"type": "string", "description": "Where the run has got to, in words."},
            "output": {
                "type": "string",
                "nullable": True,
                "description": "The agent's answer, once the run has completed.",
            },
            "error": {"type": "string", "nullable": True},
            "waitingFor": {
                "type": "array",
                "description": "Actions held for a person to approve in Agent Studio.",
                "items": {
                    "type": "object",
                    "properties": {"action": {"type": "string"}, "since": {"type": "string", "format": "date-time"}},
                },
            },
            "usage": {
                "type": "object",
                "properties": {
                    "inputTokens": {"type": "integer"},
                    "outputTokens": {"type": "integer"},
                    "costUsd": {"type": "number"},
                },
            },
            "statusUrl": {"type": "string", "description": "GET this, with the same key, to see the run again."},
            "runUrl": {"type": "string", "description": "The run in Agent Studio, for a person."},
        },
    }
    return {
        "openapi": "3.0.3",
        "info": {
            "title": f"{name} - Agent Studio API",
            "description": spec.get("purpose") or f"Automated autonomous agent: {name}",
            "version": str(agent["published_ver"] or 1),
        },
        "servers": [{"url": f"{origin_of(request)}/api/v1"}],
        "components": {
            "securitySchemes": {
                "apiKey": {
                    "type": "http",
                    "scheme": "bearer",
                    "description": "A workspace API key (as_live_…), created by an admin under Workspace → API keys.",
                }
            }
        },
        "security": [{"apiKey": []}],
        "paths": {
            f"/agents/{agent_id}/invoke": {
                "post": {
                    "summary": f"Invoke {name}",
                    "description": f"Start a run of {name}'s published version. Without wait, it answers at once (202) "
                    "with a runId and a statusUrl to ask again; with wait=true it holds on until the run finishes, "
                    f"up to {MAX_WAIT_S} seconds.",
                    "parameters": [
                        {
                            "name": "wait",
                            "in": "query",
                            "required": False,
                            "description": f"true to wait for the result (up to {MAX_WAIT_S}s), or a number of "
                            "seconds to wait.",
                            "schema": {"type": "string", "example": "true"},
                        }
                    ],
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "properties": {
                                        "input": {
                                            "type": "string",
                                            "description": "Primary user prompt or instruction to direct the agent.",
                                            "example": "Analyze data and execute assigned procedure.",
                                        },
                                        "inputs": {
                                            "type": "object",
                                            "description": "Values for the agent's run form, by field key.",
                                            "additionalProperties": True,
                                        },
                                        "dryRun": {
                                            "type": "boolean",
                                            "description": "If true, rehearses without carrying out approval-gated "
                                            "actions.",
                                            "default": False,
                                        },
                                    },
                                    "required": ["input"],
                                }
                            }
                        },
                    },
                    "responses": {
                        "200": {
                            "description": "The run has finished (completed, failed, rejected or cancelled).",
                            "content": {"application/json": {"schema": run_schema}},
                        },
                        "202": {
                            "description": "The run is still going, or waiting for an approval. Ask statusUrl again.",
                            "content": {"application/json": {"schema": run_schema}},
                        },
                        "401": {"description": "No API key, or not a valid one."},
                        "402": {"description": "A usage limit has been reached."},
                        "403": {"description": "The key is not allowed to run this agent."},
                        "409": {"description": "The agent has no published version, or is retired."},
                        "429": {"description": "Per-agent rate limit exceeded (RPM or TPM)"},
                    },
                }
            },
            "/runs/{runId}": {
                "get": {
                    "summary": "See a run again",
                    "description": "Where a run started with this key has got to, and its answer once it has one.",
                    "parameters": [{"name": "runId", "in": "path", "required": True, "schema": {"type": "string"}}],
                    "responses": {
                        "200": {
                            "description": "The run has finished.",
                            "content": {"application/json": {"schema": run_schema}},
                        },
                        "202": {
                            "description": "Still going, or waiting for an approval.",
                            "content": {"application/json": {"schema": run_schema}},
                        },
                        "404": {"description": "No such run for this key."},
                    },
                }
            },
        },
    }


@router.post("/v1/agents/{agent_id}/invoke", operation_id="invokeAgent", response_model=None)
async def invoke(agent_id: str, request: Request, session: Session) -> JSONResponse:
    """Start a run of the agent's published version: {input, inputs, dryRun}, ?wait=true
    (or a number of seconds) to wait for the result. 202 while it is going, 200 once it
    has finished; 401, 402, 403, 404, 409 and 429 refuse it."""
    got = await _admit(request, session, agent_id)
    if isinstance(got, JSONResponse):
        return got
    caller, agent = got
    deps = Deps.of(request.app)
    if agent["status"] == "retired":
        return JSONResponse({"error": "This agent is retired and cannot be invoked."}, status_code=409)
    # What runs from outside is what was reviewed: a key never runs a draft.
    if caller.kind == "key" and not agent["published_ver"]:
        return JSONResponse(
            {
                "error": f"{agent['name']} has no published version yet. API keys run published agents only; "
                "publish it in Agent Studio first."
            },
            status_code=409,
        )
    spec, version = await _published(deps, agent)
    spec = spec if isinstance(spec, dict) else {}
    guardrails: dict[str, Any] = spec["guardrails"] if isinstance(spec.get("guardrails"), dict) else {}

    rpm = guardrails.get("rateLimitRpm") or 60
    check = await check_rate_limit(deps.sessionmaker, agent_id, rpm, guardrails.get("rateLimitTpm"))
    if not check["allowed"]:
        over_tokens = check["remainingTpm"] == 0
        limit = f"{text(guardrails['rateLimitTpm'])} tokens a minute" if over_tokens else f"{text(rpm)} RPM"
        return JSONResponse(
            {
                "error": "Too Many Requests",
                "message": f"Rate limit of {limit} exceeded for {agent['name']}.",
                "retryAfterSeconds": check["retryAfterSeconds"],
            },
            status_code=429,
            headers={"Retry-After": str(check["retryAfterSeconds"])},
        )

    try:
        body: Any = await request.json()
    except ValueError:
        body = {}
    body = body if isinstance(body, dict) else {}
    raw_input = body.get("input") or body.get("prompt") or "Execute assigned agent procedure."
    inputs = body.get("parameters") or body.get("inputs") or {}
    dry_run = truthy(body.get("dryRun"))
    # ?wait=true waits as long as allowed; ?wait=30 waits up to 30 seconds.
    wait_param = request.query_params.get("wait")
    if wait_param is None and "wait" in body:
        wait_param = text(body["wait"])
    if not wait_param or wait_param in ("false", "0"):
        wait_s: float = 0
    elif wait_param == "true":
        wait_s = MAX_WAIT_S
    else:
        n = number(wait_param)
        wait_s = min(MAX_WAIT_S, max(0, n if math.isfinite(n) else 0))

    effective = raw_input
    detections: list[Any] = []
    if truthy(guardrails.get("dlpEnabled")):
        masked = mask_pii(text(raw_input), dlp_options(guardrails))
        effective, detections = masked["text"], masked["detections"]

    # Runs started from outside meet the same usage limits as any other.
    why = await budget_check(deps, agent["org_id"], agent["id"])
    if why:
        return JSONResponse({"error": why}, status_code=402)

    try:
        # Started here; it carries on in the background either way.
        run_id = await start_run(
            deps,
            org_id=agent["org_id"],
            agent_id=agent["id"],
            spec=spec,
            version=version,
            input=effective if isinstance(effective, str) else text(effective),
            user=caller.user,
            trigger="api",
            dry_run=dry_run,
            inputs=inputs if isinstance(inputs, dict) else {},
            api_key_id=caller.key["id"] if caller.key else None,
            # Counted above. (The Next.js code counted it twice, so an agent allowed N runs a
            # minute could be invoked only N/2 times, and at 1 a minute never.)
            rate_counted=True,
        )
        if wait_s:
            await wait_for_run(deps, run_id, wait_s)
        result = await run_result(deps, run_id, origin_of(request))
        if not result:
            raise RuntimeError("The run could not be read back.")
    except Exception as e:  # noqa: BLE001 - answered as the TypeScript answers it
        return JSONResponse({"error": "Invocation failed", "detail": message_of(e)}, status_code=500)
    return JSONResponse(
        {**result, "dlp": {"applied": truthy(guardrails.get("dlpEnabled")), "inputDetections": detections}},
        status_code=202 if unfinished(result["status"]) else 200,
    )


@router.get("/v1/runs/{run_id}", operation_id="getRunForApi", response_model=None)
async def get_run_for_api(run_id: str, request: Request, session: Session) -> JSONResponse:
    """Where a run has got to, and its answer once it has one. A key sees only the runs
    it started; a signed-in person, any run in the workspace they are viewing. 202 while
    the run is going or waiting for an approval, 200 once it has finished."""
    caller = await resolve_caller(request, session)
    if isinstance(caller, str):
        return JSONResponse({"error": caller}, status_code=401)
    deps = Deps.of(request.app)
    found = (
        await deps.one(
            """select id from runs where id = cast(:r as uuid) and org_id = cast(:o as uuid)
                 and (cast(:k as uuid) is null or api_key_id = cast(:k as uuid))""",
            r=run_id,
            o=caller.org_id,
            k=caller.key["id"] if caller.key else None,
        )
        if _ID.match(run_id) and _is_uuid(run_id)
        else None
    )
    if not found:
        return JSONResponse({"error": "No such run for this key."}, status_code=404)
    result = await run_result(deps, run_id, origin_of(request))
    if not result:
        return JSONResponse({"error": "No such run for this key."}, status_code=404)
    return JSONResponse(result, status_code=202 if unfinished(result["status"]) else 200)
