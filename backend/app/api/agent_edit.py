"""Building an agent: the agent page's data, creating, saving and publishing an agent,
the Brief step's lookups, what changed between versions, team settings, and
compiling a brief into a spec. Same paths, rules and answers as the Next.js routes
(src/app/api/agents, src/app/api/compile); GET /api/agents/{id}/page is what the
Next.js page read on the server before showing the builder."""

import json
import re
import uuid
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.api.deps import CurrentUser, Session
from app.api.runs import js_row, js_value
from app.domain.schedule import to_iso_string
from app.domain.spec import empty_spec
from app.domain.spec_diff import diff_specs
from app.engine.context import Deps
from app.engine.orchestrator import start_run
from app.engine.run_start import budget_check
from app.engine.runtime_choice import started, starting_runtime, switch_problem
from app.export.js import stringify, trim
from app.llm.drafting import drafting_error
from app.repositories import agent_detail as detail
from app.repositories import agent_edit as edit
from app.repositories import mcp as mcp_store
from app.repositories.identity import write_audit
from app.repositories.mcp import tools_named
from app.security import worker_keys

router = APIRouter(tags=["agent builder"])
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)


def _is_id(v: str) -> bool:
    try:
        uuid.UUID(v)
    except ValueError:
        return False
    return True


def _plain(v: Any) -> Any:
    """A value as JSON gives it back: times as ISO strings, ids as text."""
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_plain(x) for x in v]
    return js_value(v)


async def _body(request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


async def _agent_row(request: Request, session: Any, org_id: str, agent_id: str) -> dict[str, Any] | None:
    """The agent, with its outside agents' keys sealed even where they were stored before keys
    were: nothing done with this row shows one or copies it on."""
    if not _is_id(agent_id):
        return None
    from sqlalchemy import text

    row = (
        (
            await session.execute(
                text("select * from agents where id = cast(:a as uuid) and org_id = cast(:o as uuid)"),
                {"a": agent_id, "o": org_id},
            )
        )
        .mappings()
        .first()
    )
    if not row:
        return None
    agent = js_row(row)
    agent["draft_spec"] = worker_keys.seal(agent["draft_spec"], request.app.state.settings.secrets, org_id)
    return agent


def _who(user: Any) -> tuple[str, str]:
    return user.id, user.name


@router.get("/agents/lookup", operation_id="agentLookup")
async def lookup(request: Request, user: CurrentUser, session: Session) -> dict:
    """?name=… is that name taken by another agent? ?industry=…&process=… live agents in
    that area, to copy a brief from. `exclude` leaves out the agent being edited."""
    p = request.query_params
    ex = p.get("exclude") or ""
    exclude = ex if _UUID.match(ex) else None
    name = trim(p.get("name") or "")[:200]
    if name:
        return {"taken": await edit.agent_named(session, user.org_id, name, exclude)}
    industry = trim(p.get("industry") or "")[:100] or None
    process = trim(p.get("process") or "")[:20] or None
    if not industry and not process:
        return {"similar": []}
    return {"similar": await edit.similar_agents(session, user.org_id, industry, process, exclude)}


@router.get("/agents/start", operation_id="newAgentStart")
async def start(request: Request, user: CurrentUser, session: Session) -> dict:
    """The New agent page: live briefs to start from, the workspace AI key a new agent
    starts on, and the tools, connections and skills the builder offers. Nothing is
    created here; the agent is written only when it is saved or published."""
    deps = Deps.of(request.app)
    data = await edit.start_data(session, user.org_id, user, deps.keys, adk_enabled=deps.settings.adk_runtime_enabled)
    # The first read of a workspace that never had an AI key records its seed, as in Next.js.
    await session.commit()
    data["ctx"]["newAgents"] = starting_runtime(deps.settings)
    return _plain(data)


@router.post("/agents", operation_id="createAgent", response_model=None)
async def create(request: Request, user: CurrentUser, session: Session) -> dict | JSONResponse:
    """Create an agent from a spec ({spec}), or an empty one."""
    from sqlalchemy import text

    spec = started((await _body(request)).get("spec") or empty_spec(), request.app.state.settings)
    refused = switch_problem(
        spec, None, Deps.of(request.app).settings.adk_runtime_enabled
    ) or worker_keys.address_problem(spec)
    if refused:
        return JSONResponse({"error": refused}, status_code=400)
    spec = worker_keys.seal(spec, request.app.state.settings.secrets, user.org_id)
    row = (
        (
            await session.execute(
                text(
                    """insert into agents (org_id, name, description, archetype, owner_id, draft_spec)
                       values (cast(:o as uuid), :n, :d, :a, cast(:u as uuid), cast(:s as jsonb)) returning *"""
                ),
                {
                    "o": user.org_id,
                    "n": spec.get("name") or "Untitled agent",
                    "d": spec.get("purpose") or "",
                    "a": spec.get("archetype") or "analyst",
                    "u": user.id,
                    "s": stringify(spec),
                },
            )
        )
        .mappings()
        .one()
    )
    agent = js_row(row)
    await write_audit(
        session, user.org_id, user.id, user.name, "Created agent", "agent", agent["id"], {"name": agent["name"]}
    )  # noqa: E501
    await session.commit()
    return {"agent": agent}


@router.get("/agents/{agent_id}/page", operation_id="agentPage", response_model=None)
async def page(agent_id: str, request: Request, user: CurrentUser, session: Session) -> dict | JSONResponse:
    """Everything the agent page shows: the draft, the live version, runs, versions, the
    tools, connections and skills to choose from, and what this person may do."""
    data = (
        await edit.page_data(
            session,
            user.org_id,
            agent_id,
            user,
            Deps.of(request.app).keys,
            adk_enabled=Deps.of(request.app).settings.adk_runtime_enabled,
        )
        if _is_id(agent_id)
        else None
    )
    if data is None:
        return JSONResponse({"error": "Not found"}, status_code=404)
    # Sealed for the browser even where they were stored before keys were; the live version's
    # as the draft's, so that the same key is not shown as a change.
    ring = request.app.state.settings.secrets
    data["initialSpec"] = worker_keys.seal(data["initialSpec"], ring, user.org_id)
    data["publishedSpec"] = worker_keys.seal(data["publishedSpec"], ring, user.org_id, data["initialSpec"])
    data["initialSpec"], data["publishedSpec"] = (worker_keys.shown(data[k]) for k in ("initialSpec", "publishedSpec"))
    return _plain(data)


@router.get("/agents/{agent_id}", operation_id="getAgent", response_model=None)
async def get_one(agent_id: str, request: Request, user: CurrentUser, session: Session) -> dict | JSONResponse:
    from sqlalchemy import text

    agent = await _agent_row(request, session, user.org_id, agent_id)
    if not agent:
        return JSONResponse({"error": "Not found"}, status_code=404)
    versions = (
        (
            await session.execute(
                text(
                    """select v.version, v.note, v.created_at, us.name as by from agent_versions v
                       left join users us on us.id = v.created_by where v.agent_id = cast(:a as uuid)
                       order by v.version desc"""
                ),
                {"a": agent_id},
            )
        )
        .mappings()
        .all()
    )
    runs = (
        (
            await session.execute(
                text(
                    """select id, status, trigger, started_at, ended_at, input from runs
                        where agent_id = cast(:a as uuid) and eval_result_id is null
                        order by started_at desc limit 20"""
                ),
                {"a": agent_id},
            )
        )
        .mappings()
        .all()
    )
    agent["draft_spec"] = worker_keys.shown(agent["draft_spec"])
    return {"agent": agent, "versions": [js_row(v) for v in versions], "runs": [js_row(r) for r in runs]}


@router.patch("/agents/{agent_id}", operation_id="saveAgentDraft", response_model=None)
async def save(agent_id: str, request: Request, user: CurrentUser, session: Session) -> dict | JSONResponse:
    """Save the draft ({spec}). Skills this workspace does not own are dropped rather than
    refused: a stale id should save cleanly and simply lose the skill, as a run would."""
    from sqlalchemy import text

    spec = (await _body(request)).get("spec")
    if not isinstance(spec, dict):
        return JSONResponse({"error": "Send the agent's spec."}, status_code=400)
    if not _is_id(agent_id):
        return JSONResponse({"error": "Not found"}, status_code=404)
    # The runtime it names: ADK only where it is enabled (runtime_choice.switch_problem).
    # Publishing checks it again, and a published version is never changed by a draft.
    before = await _agent_row(request, session, user.org_id, agent_id)
    if not before:
        return JSONResponse({"error": "Not found"}, status_code=404)
    # A page opened before the agent was moved does not know its runtime, and so does not change it.
    # Choosing Classic says so.
    kept = before["draft_spec"].get("runtime") if isinstance(before["draft_spec"], dict) else None
    if "runtime" not in spec and kept:
        spec["runtime"] = kept
    refused = switch_problem(
        spec, before["draft_spec"], Deps.of(request.app).settings.adk_runtime_enabled
    ) or worker_keys.address_problem(spec, before["draft_spec"])
    if refused:
        return JSONResponse({"error": refused}, status_code=400)
    spec["skills"] = await edit.granted_skills(session, user.org_id, spec)
    spec = worker_keys.seal(spec, request.app.state.settings.secrets, user.org_id, before["draft_spec"])
    row = (
        (
            await session.execute(
                text(
                    """update agents set draft_spec = cast(:s as jsonb), name = :n, description = :d, archetype = :a,
                              updated_at = now()
                        where id = cast(:id as uuid) and org_id = cast(:o as uuid) returning *"""
                ),
                {
                    "id": agent_id,
                    "o": user.org_id,
                    "s": stringify(spec),
                    "n": spec.get("name") or "Untitled agent",
                    "d": spec.get("purpose") or "",
                    "a": spec.get("archetype"),
                },
            )
        )
        .mappings()
        .first()
    )
    if not row:
        return JSONResponse({"error": "Not found"}, status_code=404)
    agent = js_row(row)
    await detail.sync_schedule(session, agent_id)
    await write_audit(
        session, user.org_id, user.id, user.name, "Saved draft", "agent", agent_id, {"name": agent["name"]}
    )
    await session.commit()
    agent["draft_spec"] = worker_keys.shown(agent["draft_spec"])
    return {"agent": agent}


@router.post("/agents/{agent_id}/publish", operation_id="publishAgent", response_model=None)
async def publish(agent_id: str, request: Request, user: CurrentUser, session: Session) -> dict | JSONResponse:
    """Publish the draft as the next version ({note}), after the same checks the Review step shows."""
    from sqlalchemy import text

    if not user.can_publish:
        return JSONResponse({"error": "Only the workspace owner and admins can publish an agent."}, status_code=403)
    note = (await _body(request)).get("note")
    agent = await _agent_row(request, session, user.org_id, agent_id)
    if not agent:
        return JSONResponse({"error": "Not found"}, status_code=404)
    spec = agent["draft_spec"]
    deps = Deps.of(request.app)
    fails = await edit.publish_checks(
        session,
        user.org_id,
        spec,
        deps.keys,
        adk_runtime_enabled=deps.settings.adk_runtime_enabled,
        agent_id=str(agent["id"]),
    )
    if fails:
        return JSONResponse({"error": " ".join(fails)}, status_code=400)
    # After the highest version saved, not the live one: a version can exist above the live
    # one (Phase 0's test copy was reset to v1 with a v2 kept), and reusing its number fails.
    highest = (
        await session.execute(
            text("select max(version) from agent_versions where agent_id = cast(:a as uuid)"), {"a": agent_id}
        )
    ).scalar()
    nxt = max(agent["published_ver"] or 0, highest or 0) + 1
    await session.execute(
        text(
            """insert into agent_versions (agent_id, version, spec, note, created_by)
               values (cast(:a as uuid), :v, cast(:s as jsonb), :n, cast(:u as uuid))"""
        ),
        {
            "a": agent_id,
            "v": nxt,
            "s": stringify(spec),
            "n": note or ("First published version." if nxt == 1 else "Updated."),
            "u": user.id,
        },
    )
    updated = (
        (
            await session.execute(
                text(
                    """update agents set status = 'published', published_ver = :v, updated_at = now()
                        where id = cast(:a as uuid) returning *"""
                ),
                {"a": agent_id, "v": nxt},
            )
        )
        .mappings()
        .one()
    )
    # Publishing is what arms a schedule; the published spec is what will run.
    sched = await detail.sync_schedule(session, agent_id)
    await write_audit(
        session, user.org_id, user.id, user.name, "Published agent", "agent", agent_id,
        {"version": nxt, "name": agent["name"], **({"nextRun": to_iso_string(sched["next"])} if sched["next"] else {})},
    )  # fmt: skip
    await session.commit()
    out = js_row(updated)
    out["draft_spec"] = worker_keys.shown(worker_keys.seal(out["draft_spec"], deps.settings.secrets, user.org_id, spec))
    return {"agent": out, "version": nxt, "schedule": _plain(sched)}


@router.get("/agents/{agent_id}/diff", operation_id="agentDiff", response_model=None)
async def diff(agent_id: str, request: Request, user: CurrentUser, session: Session) -> dict | JSONResponse:
    """What changed: ?from=2&to=3 between two versions, or ?from=2&to=draft (the default)
    what publishing would change."""
    from sqlalchemy import text

    agent = await _agent_row(request, session, user.org_id, agent_id)
    if not agent:
        return JSONResponse({"error": "Not found"}, status_code=404)
    to = request.query_params.get("to") or "draft"
    frm = request.query_params.get("from") or (str(agent["published_ver"]) if agent["published_ver"] else "")

    async def spec_of(ref: str) -> dict[str, Any] | None:
        if ref == "draft":
            return {"spec": agent["draft_spec"], "label": "the draft"}
        if not re.fullmatch(r"-?\d+", ref.strip() or "x"):
            return None
        v = (
            (
                await session.execute(
                    text("select spec, version from agent_versions where agent_id = cast(:a as uuid) and version = :v"),
                    {"a": agent_id, "v": int(ref)},
                )
            )
            .mappings()
            .first()
        )
        return {"spec": v["spec"], "label": f"v{v['version']}"} if v else None

    if not frm:
        return {"error": "There is no published version to compare against yet.", "unavailable": True}
    a, b = await spec_of(frm), await spec_of(to)
    if not a or not b:
        return JSONResponse({"error": "That version does not exist."}, status_code=404)
    # Named rather than shown as ids: a reviewer cannot judge "a skill was attached" without knowing which one.
    names = {
        r[0]: r[1]
        for r in (
            await session.execute(
                text("select id::text, label from skills where org_id = cast(:o as uuid)"), {"o": user.org_id}
            )
        ).all()
    }
    granted = [t.get("id") for x in (a, b) for t in x["spec"].get("tools") or [] if isinstance(t, dict)]
    tools = await tools_named(session, user.org_id, granted)
    result = diff_specs(
        a["spec"],
        b["spec"],
        lambda t: tools[t].risk if t in tools else "low",
        lambda k: names.get(k) or "a skill since deleted",
    )
    return {"from": a["label"], "to": b["label"], **json.loads(stringify(result))}


@router.get("/agents/{agent_id}/swarm", operation_id="agentTeam", response_model=None)
async def team(agent_id: str, request: Request, user: CurrentUser, session: Session) -> dict | JSONResponse:
    """The agent's team settings, the other agents it could work with, and the outside agents
    (A2A) this workspace knows, with why one cannot be used yet."""
    from sqlalchemy import text

    agent = await _agent_row(request, session, user.org_id, agent_id)
    if not agent:
        return JSONResponse({"error": "Agent not found"}, status_code=404)
    others = (
        (
            await session.execute(
                text(
                    """select id, name, description, archetype, status from agents
                        where org_id = cast(:o as uuid) and id <> cast(:a as uuid) order by name"""
                ),
                {"o": user.org_id, "a": agent_id},
            )
        )
        .mappings()
        .all()
    )
    spec = worker_keys.shown(agent["draft_spec"]) if isinstance(agent["draft_spec"], dict) else {}
    swarm = spec.get("swarm") or {
        "enabled": False,
        "strategy": "router",
        "supervisorRole": "Triage & Delegate",
        "workers": [],
    }  # noqa: E501
    outside = [
        {
            "toolId": r["tool_id"],
            "name": r["title"],
            "connection": r["connection"],
            "effect": r["effect"],
            "problem": mcp_store.problem_of(r, r["tool_id"]),
        }
        for r in await mcp_store.workspace_tools(session, user.org_id)
        if r["kind"] == "a2a" and r["offered"]
    ]
    return {
        "ok": True,
        "swarm": swarm,
        "availableAgents": [js_row(o) for o in others],
        "outsideAgents": outside,
    }


@router.post("/agents/{agent_id}/swarm", operation_id="saveAgentTeam", response_model=None)
async def save_team(agent_id: str, request: Request, user: CurrentUser, session: Session) -> dict | JSONResponse:
    """Save the team ({swarm}), and with {action: "dispatch", input} start a team run on the draft."""
    from sqlalchemy import text

    agent = await _agent_row(request, session, user.org_id, agent_id)
    if not agent:
        return JSONResponse({"error": "Agent not found"}, status_code=404)
    body = await _body(request)
    swarm, action = body.get("swarm"), body.get("action")
    spec = agent["draft_spec"] if isinstance(agent["draft_spec"], dict) else {}
    if swarm:
        refused = worker_keys.address_problem({"swarm": swarm}, spec)
        if refused:
            return JSONResponse({"error": refused}, status_code=400)
        spec = worker_keys.seal({**spec, "swarm": swarm}, request.app.state.settings.secrets, user.org_id, spec)
        await session.execute(
            text(
                """update agents set draft_spec = cast(:s as jsonb), updated_at = now()
                    where id = cast(:a as uuid) and org_id = cast(:o as uuid)"""
            ),
            {"s": stringify(spec), "a": agent_id, "o": user.org_id},
        )
        workers = swarm.get("workers") if isinstance(swarm, dict) else None
        await write_audit(
            session, user.org_id, user.id, user.name, "Updated Multi-Agent Swarm Configuration", "agent", agent_id,
            {"strategy": swarm.get("strategy") if isinstance(swarm, dict) else None,
             "workerCount": len(workers) if isinstance(workers, list) else 0},
        )  # fmt: skip
        await session.commit()
    if action == "dispatch":
        deps = Deps.of(request.app)
        why = await budget_check(deps, user.org_id, agent_id)
        if why:
            return JSONResponse({"error": why}, status_code=402)
        prompt = (
            body.get("input") or f"Execute multi-agent swarm task: {agent['name']} acting as Supervisor Coordinator."
        )
        run_id = await start_run(
            deps,
            org_id=user.org_id,
            agent_id=agent_id,
            spec=spec,
            version=None,
            input=prompt,
            user={"id": user.id, "name": user.name},
            trigger="swarm",
        )
        return {"ok": True, "runId": run_id, "message": "Swarm execution dispatched successfully"}
    return {"ok": True, "message": "Swarm configuration saved"}


@router.post("/compile", operation_id="compileBrief", response_model=None)
async def compile_brief(request: Request, user: CurrentUser, session: Session) -> dict | JSONResponse:
    """Turn a plain-English brief ({brief}) into a spec, on the workspace AI key."""
    brief = (await _body(request)).get("brief")
    if not isinstance(brief, str) or not trim(brief):
        return JSONResponse({"error": "Describe the work first."}, status_code=400)
    deps = Deps.of(request.app)
    try:
        spec = await edit.compile_brief(session, deps.http, deps.keys, user.org_id, user.id, brief)
    except Exception as e:  # noqa: BLE001 - told in words fit for this person
        await session.rollback()
        return JSONResponse(
            {"error": drafting_error(e, user.can_manage_members, "The brief could not be compiled.")}, status_code=500
        )
    await write_audit(
        session, user.org_id, user.id, user.name, "Compiled brief into a specification", "agent", None,
        {"name": spec["name"]},
    )  # fmt: skip
    await session.commit()
    return {"spec": spec}
