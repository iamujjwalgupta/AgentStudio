"""Runs: starting one, the list behind the Runs page, one run with its steps and
held actions, and a live feed of a run as it works. Same paths, rules and answers
as the Next.js app (src/app/api/runs)."""

import asyncio
from collections.abc import AsyncIterator
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import text

from app.api.deps import CurrentUser, Session
from app.domain.output import contract_of
from app.domain.schedule import to_iso_string
from app.domain.spec import empty_spec
from app.engine.context import Deps
from app.engine.orchestrator import OPEN, RunRefused, add_step, request_cancel
from app.engine.run_start import Refused, is_uuid, start_agent_run
from app.export.js import stringify
from app.export.prompt import normalise_inputs
from app.observability import otel
from app.repositories.approvals import CANNOT_DECIDE, can_decide, other_approver_count, own_run_reason
from app.repositories.mcp import tools_named
from app.repositories.run_outputs import run_outputs
from app.repositories.runs import RunFilters, list_runs, recovers, run_summary, stuck_sql
from app.security import worker_keys

router = APIRouter(tags=["runs"])

FINISHED = ("completed", "failed", "rejected", "cancelled")


def js_value(v: Any) -> Any:
    """A database value as node-postgres hands it to JSON: ids as text, times as ISO
    strings, exact numbers as their digits."""
    if isinstance(v, UUID):
        return str(v)
    if isinstance(v, datetime):
        return to_iso_string(v)
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, Decimal):
        return format(v, "f")
    return v


def js_row(row: Any) -> dict[str, Any]:
    return {k: js_value(v) for k, v in dict(row).items()}


async def _rows(session: Any, sql: str, **params: Any) -> list[dict[str, Any]]:
    return [js_row(r) for r in (await session.execute(text(sql), params)).mappings().all()]


async def _one(session: Any, sql: str, **params: Any) -> dict[str, Any] | None:
    rows = await _rows(session, sql, **params)
    return rows[0] if rows else None


@router.get("/runs/list", operation_id="listRuns")
async def get_runs(request: Request, user: CurrentUser, session: Session) -> dict:
    """One page of runs, newest first, filtered by q (agent or task text), status
    (running, awaiting_approval, completed, failed, rejected, stuck), trigger (manual,
    schedule, api, team, rehearsal, test), agent, days (0 = all time; default 30),
    page and pageSize. With summary=1, also the counts and the agents that have run."""
    params = dict(request.query_params)
    f = RunFilters.from_params(params)
    recovering = recovers(request.app.state.settings)
    page = await list_runs(session, user.org_id, f, recovering)
    summary = await run_summary(session, user.org_id, f, recovering) if params.get("summary") == "1" else None
    return {**page, "summary": summary, "timezone": user.timezone or "UTC"}


@router.get("/runs", operation_id="recentRuns")
async def recent_runs(user: CurrentUser, session: Session) -> dict:
    """The workspace's last 50 runs."""
    runs = await _rows(
        session,
        """select r.id, r.status, r.started_at, r.ended_at, r.input, a.name as agent_name
             from runs r join agents a on a.id = r.agent_id
            where r.org_id = cast(:o as uuid) and r.eval_result_id is null
            order by r.started_at desc limit 50""",
        o=user.org_id,
    )
    return {"runs": runs}


@router.post("/runs", operation_id="startRun", status_code=202, response_model=None)
async def start(request: Request, user: CurrentUser) -> dict | JSONResponse:
    """Start a run: {agentId, input, useDraft, dryRun, values}. Answers 202 {runId} at
    once; the run carries on in the background. Refused with {error, missing?}: 404 no
    such agent, 409 retired, 400 no instructions or required inputs missing, 402 a usage
    limit, 429 the agent's own rate limit."""
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        return JSONResponse({"error": "Send the run as JSON."}, status_code=400)
    deps = Deps.of(request.app)
    try:
        r = await start_agent_run(
            deps,
            {"id": user.id, "name": user.name, "org_id": user.org_id},
            agent_id=body.get("agentId"),
            input=body.get("input"),
            use_draft=body.get("useDraft"),
            dry_run=body.get("dryRun"),
            values=body.get("values"),
        )
    except RunRefused as e:
        return JSONResponse({"error": str(e)}, status_code=429)
    if isinstance(r, Refused):
        return JSONResponse(r.body(), status_code=r.status)
    return {"runId": r[0]}


async def _approvals(session: Any, run_id: str) -> list[dict[str, Any]]:
    return await _rows(
        session,
        """select a.*, us.name as decided_by_name from approvals a left join users us on us.id = a.decided_by
            where a.run_id = cast(:r as uuid) order by a.created_at asc""",
        r=run_id,
    )


@router.get("/runs/{run_id}", operation_id="getRun", response_model=None)
async def get_run(run_id: str, request: Request, user: CurrentUser, session: Session) -> dict | JSONResponse:
    """A run with its steps, its held actions (and whether this person may decide them),
    the run that started it and the runs it started, and its presented result."""
    run = (
        await _one(
            session,
            f"""select r.*, a.name as agent_name, us.name as started_by_name,
                       {stuck_sql(recovers(request.app.state.settings))} as stuck
                  from runs r join agents a on a.id = r.agent_id left join users us on us.id = r.started_by
                 where r.id = cast(:r as uuid) and r.org_id = cast(:o as uuid)""",
            r=run_id,
            o=user.org_id,
        )
        if is_uuid(run_id)
        else None
    )
    if not run:
        return JSONResponse({"error": "Not found"}, status_code=404)
    state = run.pop("state", None)
    steps = await _rows(session, "select * from run_steps where run_id = cast(:r as uuid) order by idx asc", r=run_id)
    # The same rule as the Approvals page: who may decide, and why not when they cannot.
    eligible = can_decide(user.is_owner, user.role)
    others = await other_approver_count(session, user.org_id, user.id) if eligible else 0
    mine = run["started_by"] == user.id
    blocked = CANNOT_DECIDE if not eligible else own_run_reason(others) if mine and others > 0 else None
    approvals = []
    asked = await _approvals(session, run_id)
    named = await tools_named(session, user.org_id, [a["tool"] for a in asked])
    for a in asked:
        tool = named.get(a["tool"])
        approvals.append(
            {
                **a,
                "tool_label": tool.label if tool else a["tool"],
                "tool_risk": tool.risk if tool else "medium",
                "canDecide": not blocked,
                "blocked": blocked,
                "selfWouldApprove": eligible and mine and others == 0,
            }
        )
    parent = None
    if run["parent_run_id"]:
        parent = await _one(
            session,
            """select r.id, r.agent_id, a.name as agent_name from runs r
                 join agents a on a.id = r.agent_id where r.id = cast(:r as uuid)""",
            r=run["parent_run_id"],
        )
    children = await _rows(
        session,
        """select r.id, r.agent_id, a.name as agent_name, r.status, r.started_at, r.ended_at, r.input, r.output
             from runs r join agents a on a.id = r.agent_id
            where r.parent_run_id = cast(:r as uuid) order by r.started_at asc""",
        r=run_id,
    )
    # A run waiting for runs it started, and not for a decision about itself (app/adk/teams.py).
    waiting = state.get("waitingOn") if run["status"] == "awaiting_approval" and isinstance(state, dict) else None
    # The run's presented result, the latest when it presented more than once.
    deliverable = await _one(
        session,
        """select id, spec, created_at from deliverables where run_id = cast(:r as uuid)
            order by created_at desc limit 1""",
        r=run_id,
    )
    # The files it wrote: its deliverables, shown first (documents first).
    files = await run_outputs(session, user.org_id, [run_id, *(str(c["id"]) for c in children)])
    return {
        "run": {**run, "spec": worker_keys.without(run["spec"])},
        "steps": steps,
        "approvals": approvals,
        "parentRun": parent,
        # Each with the files it wrote: a team's own run writes none.
        "childRuns": [{**c, "outputs": files.get(str(c["id"]), [])} for c in children],
        "waitingOn": waiting or [],
        "deliverable": deliverable,
        "outputs": files.get(run_id, []),
        # What the run was to hand back (app/domain/output.py): its main deliverable is shown first.
        "contract": contract_of(run["spec"] if isinstance(run["spec"], dict) else {}).as_json(),
        # Where to look it up in the traces, for those who look after the workspace's agents.
        **({"traceId": otel.trace_id_of(run_id)} if otel.enabled() and user.can_publish else {}),
    }


CANNOT_CANCEL = "Only the person who started this run, the workspace owner, admins and approvers can cancel it."
ENDED = "This run has already ended."


def may_cancel(user: Any, started_by: str | None) -> bool:
    return started_by == user.id or user.is_owner or user.role in ("admin", "approver")


@router.post("/runs/{run_id}/cancel", operation_id="cancelRun", response_model=None)
async def cancel(run_id: str, request: Request, user: CurrentUser, session: Session) -> dict | JSONResponse:
    """Cancel a run (ADR-005 §2.7). A run waiting for a person ends at once, its pending
    approvals withdrawn; a run being worked on stops before its next model or tool call. What it
    already did is not undone. Answers {status}: "cancelled", or "running" until its worker
    stops. 404 no such run, 403 not allowed, 409 already ended."""
    run = (
        await _one(
            session,
            """select id, status, started_by from runs where id = cast(:r as uuid) and org_id = cast(:o as uuid)""",
            r=run_id,
            o=user.org_id,
        )
        if is_uuid(run_id)
        else None
    )
    if not run:
        return JSONResponse({"error": "Not found"}, status_code=404)
    deps = Deps.of(request.app)
    actor = {"id": user.id, "name": user.name}
    if not may_cancel(user, run["started_by"]):
        await deps.audit(user.org_id, actor, "Run cancel refused", "run", run_id, {"reason": CANNOT_CANCEL})
        return JSONResponse({"error": CANNOT_CANCEL}, status_code=403)
    if run["status"] not in OPEN:
        return JSONResponse({"error": ENDED, "status": run["status"]}, status_code=409)
    await session.commit()  # nothing of this session's is held while the run is stopped
    await add_step(deps, run_id, kind="approval", title=f"Cancel requested by {user.name}", status="rejected")
    status = await request_cancel(deps, run_id)
    if status is None:
        now = await _one(session, "select status from runs where id = cast(:r as uuid)", r=run_id)
        return JSONResponse({"error": ENDED, "status": (now or {}).get("status")}, status_code=409)
    await deps.audit(user.org_id, actor, "Cancelled run", "run", run_id, {"status": status, "was": run["status"]})
    return {"status": status}


def _event(name: str, data: Any) -> bytes:
    return f"event: {name}\ndata: {stringify(data)}\n\n".encode()


POLL_SECONDS = 1.0


@router.get("/runs/{run_id}/stream", operation_id="streamRun", response_model=None)
async def stream_run(run_id: str, request: Request, user: CurrentUser) -> StreamingResponse | JSONResponse:
    """Server-sent events while a run works: init {run, steps, approvals}, then each new
    step, the approvals every second, and done {status, output, error} when it ends."""
    sessionmaker = request.app.state.sessionmaker
    async with sessionmaker() as session:
        initial = (
            await _one(
                session,
                """select r.id, r.org_id, r.status, r.output, r.error, r.agent_id, a.name as agent_name
                     from runs r join agents a on a.id = r.agent_id
                    where r.id = cast(:r as uuid) and r.org_id = cast(:o as uuid)""",
                r=run_id,
                o=user.org_id,
            )
            if is_uuid(run_id)
            else None
        )
    if not initial:
        return JSONResponse({"error": "Not found"}, status_code=404)

    async def events() -> AsyncIterator[bytes]:
        # A session per poll, as the TypeScript's pooled queries: a feed left open for an
        # hour must not hold a database connection for that hour.
        async with sessionmaker() as session:
            steps = await _rows(
                session, "select * from run_steps where run_id = cast(:r as uuid) order by idx asc", r=run_id
            )
            approvals = await _approvals(session, run_id)
        last = steps[-1]["idx"] if steps else -1
        yield _event("init", {"run": initial, "steps": steps, "approvals": approvals})
        if initial["status"] in FINISHED:
            yield _event("done", {k: initial[k] for k in ("status", "output", "error")})
            return
        while True:
            await asyncio.sleep(POLL_SECONDS)
            async with sessionmaker() as session:
                current = await _one(
                    session, "select status, output, error from runs where id = cast(:r as uuid)", r=run_id
                )
                if not current:
                    return
                new_steps = await _rows(
                    session,
                    "select * from run_steps where run_id = cast(:r as uuid) and idx > :i order by idx asc",
                    r=run_id,
                    i=last,
                )
                approvals = await _approvals(session, run_id)
            for st in new_steps:
                last = max(last, st["idx"])
                yield _event("step", st)
            yield _event("approvals", approvals)
            if current["status"] in FINISHED:
                yield _event("done", current)
                return

    return StreamingResponse(
        events(),
        headers={
            "Content-Type": "text/event-stream; charset=utf-8",
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
        },
    )


@router.get("/agents/{agent_id}/run-form", operation_id="runForm", response_model=None)
async def run_form(agent_id: str, user: CurrentUser, session: Session) -> dict | JSONResponse:
    """What the run form needs: the agent's name, the spec it will run (the published
    version when there is one, the reviewed article, else the draft), and its inputs."""
    agent = (
        await _one(
            session,
            """select id, name, status, published_ver, draft_spec from agents
                where id = cast(:a as uuid) and org_id = cast(:o as uuid)""",
            a=agent_id,
            o=user.org_id,
        )
        if is_uuid(agent_id)
        else None
    )
    if not agent:
        return JSONResponse({"error": "Not found"}, status_code=404)
    published = None
    if agent["status"] == "published" and agent["published_ver"]:
        published = await _one(
            session,
            "select spec from agent_versions where agent_id = cast(:a as uuid) and version = :v",
            a=agent_id,
            v=agent["published_ver"],
        )
    chosen = (published or {}).get("spec") or agent["draft_spec"] or {}
    spec = {**empty_spec(), **(chosen if isinstance(chosen, dict) else {})}
    try:
        inputs = normalise_inputs(spec.get("inputs"))
    except Exception:  # noqa: BLE001 - a spec too broken to read asks for nothing
        inputs = []
    return {
        "agentId": agent["id"],
        "agentName": agent["name"],
        "spec": worker_keys.without(spec),
        "published": bool(published),
        "inputs": inputs,
    }
