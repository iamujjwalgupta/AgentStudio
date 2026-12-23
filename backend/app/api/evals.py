"""The Evals tab: an agent's evaluation cases, running them (recorded or live, on one or two
variants), and what came of it (app/evals/). Anyone who can run the agent can evaluate it;
exporting a case, which carries its recorded data, is for people who may publish."""

import json
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from app.api.agent_edit import _body, _plain
from app.api.deps import CurrentUser
from app.api.runs import may_cancel
from app.engine.context import Deps
from app.evals import bundle, cases
from app.evals.runner import Refused, agent_row, set_aside, spent_today, start_batch, sweep
from app.export.js import stringify

router = APIRouter(tags=["evaluations"])


def _who(user: Any) -> dict[str, Any]:
    return {"id": user.id, "name": user.name, "org_id": user.org_id}


def _no(e: Refused) -> JSONResponse:
    return JSONResponse({"error": str(e)}, status_code=e.status)


@router.get("/agents/{agent_id}/evals", operation_id="agentEvals", response_model=None)
async def overview(agent_id: str, request: Request, user: CurrentUser) -> dict | JSONResponse:
    """The agent's cases, its last evaluations, and what a live one may spend."""
    deps = Deps.of(request.app)
    try:
        agent = await agent_row(deps, user.org_id, agent_id)
    except Refused as e:
        return _no(e)
    await sweep(deps, agent["id"])
    s = deps.settings
    limits = {
        "maxUsd": s.evals_max_usd,
        "dailyUsd": s.evals_daily_usd,
        "spentToday": await spent_today(deps, user.org_id),
        # What evaluations running now may still spend, so not free for another.
        "setAside": await set_aside(deps, user.org_id),
        "maxCases": s.evals_max_cases,
    }
    return _plain({**await cases.overview(deps, agent), "limits": limits, "canExport": user.can_publish})


@router.post("/agents/{agent_id}/evals/cases", operation_id="createEvalCase", response_model=None)
async def create(agent_id: str, request: Request, user: CurrentUser) -> dict | JSONResponse:
    """Add a case: {name, message, inputs, on_approval, approval_note, answers, checks, source_run_id?}."""
    deps, body = Deps.of(request.app), await _body(request)
    try:
        agent = await agent_row(deps, user.org_id, agent_id)
        source = body.get("source_run_id")
        if source is not None:  # only a run of this agent
            source = (await cases.case_from_run(deps, agent, source))["source_run_id"]
        return {"case": _plain(await cases.create_case(deps, _who(user), agent, cases.clean_case(body), source))}
    except Refused as e:
        return _no(e)


@router.get("/agents/{agent_id}/evals/from-run/{run_id}", operation_id="evalCaseFromRun", response_model=None)
async def from_run(agent_id: str, run_id: str, request: Request, user: CurrentUser) -> dict | JSONResponse:
    """A finished run as a case to read, change and save. Nothing is stored."""
    deps = Deps.of(request.app)
    try:
        agent = await agent_row(deps, user.org_id, agent_id)
        return {"case": _plain(await cases.case_from_run(deps, agent, run_id))}
    except Refused as e:
        return _no(e)


@router.patch("/agents/{agent_id}/evals/cases/{case_id}", operation_id="updateEvalCase", response_model=None)
async def update(agent_id: str, case_id: str, request: Request, user: CurrentUser) -> dict | JSONResponse:
    deps, body = Deps.of(request.app), await _body(request)
    try:
        agent = await agent_row(deps, user.org_id, agent_id)
        return {"case": _plain(await cases.update_case(deps, _who(user), agent, case_id, body))}
    except Refused as e:
        return _no(e)


@router.delete("/agents/{agent_id}/evals/cases/{case_id}", operation_id="deleteEvalCase", response_model=None)
async def delete(agent_id: str, case_id: str, request: Request, user: CurrentUser) -> dict | JSONResponse:
    """Delete a case and its recordings. Past evaluations keep what came of it."""
    deps = Deps.of(request.app)
    try:
        agent = await agent_row(deps, user.org_id, agent_id)
        await cases.delete_case(deps, _who(user), agent, case_id)
    except Refused as e:
        return _no(e)
    return {"ok": True}


@router.post("/agents/{agent_id}/evals/run", operation_id="runEvals", status_code=202, response_model=None)
async def run(agent_id: str, request: Request, user: CurrentUser) -> dict | JSONResponse:
    """Evaluate: {mode: "recorded" | "live", variants: [{version | null, runtime?}] (one or two),
    caseIds?, maxUsd (live)}. Answers 202 {batchId}; it carries on in the background."""
    deps, body = Deps.of(request.app), await _body(request)
    try:
        batch = await start_batch(
            deps,
            _who(user),
            agent_id,
            mode=body.get("mode", "recorded"),
            variants=body.get("variants"),
            case_ids=body.get("caseIds"),
            max_usd=body.get("maxUsd"),
        )
    except Refused as e:
        return _no(e)
    return {"batchId": batch}


@router.get("/agents/{agent_id}/evals/batches/{batch_id}", operation_id="evalBatch", response_model=None)
async def batch(agent_id: str, batch_id: str, request: Request, user: CurrentUser) -> dict | JSONResponse:
    deps = Deps.of(request.app)
    try:
        agent = await agent_row(deps, user.org_id, agent_id)
        await sweep(deps, agent["id"])
        return _plain(await cases.batch_detail(deps, agent, batch_id))
    except Refused as e:
        return _no(e)


@router.post("/agents/{agent_id}/evals/batches/{batch_id}/cancel", operation_id="cancelEvals", response_model=None)
async def cancel(agent_id: str, batch_id: str, request: Request, user: CurrentUser) -> dict | JSONResponse:
    """Stop an evaluation: its runs stop before their next step, and no other case starts."""
    deps = Deps.of(request.app)
    try:
        agent = await agent_row(deps, user.org_id, agent_id)
        b = await cases.batch_detail(deps, agent, batch_id)
    except Refused as e:
        return _no(e)
    if not may_cancel(user, b["started_by_id"]):
        return JSONResponse(
            {"error": "Only the person who started it, the workspace owner, admins and approvers can stop it."},
            status_code=403,
        )
    row = await deps.one(
        """update eval_batches set cancel_requested_at = coalesce(cancel_requested_at, now())
            where id = cast(:b as uuid) and status = 'running' returning id""",
        b=batch_id,
    )
    if not row:
        return JSONResponse({"error": "This evaluation has already ended."}, status_code=409)
    return {"ok": True}


@router.get("/agents/{agent_id}/evals/cases/{case_id}/export", operation_id="exportEvalCase", response_model=None)
async def export(agent_id: str, case_id: str, request: Request, user: CurrentUser) -> Response:
    """?version=N (or none: the draft). The case, its agent and its recording as one file."""
    if not user.can_publish:
        return JSONResponse({"error": "Only the workspace owner and admins can export a case."}, status_code=403)
    deps, raw = Deps.of(request.app), request.query_params.get("version")
    try:
        agent = await agent_row(deps, user.org_id, agent_id)
        version = int(raw) if raw and raw.isdigit() and len(raw) < 9 else None
        body = await bundle.export(deps, user.org_id, agent, case_id, version)
    except Refused as e:
        return _no(e)
    await deps.audit(user.org_id, _who(user), "Exported evaluation case", "agent", agent["id"], {"case": case_id})
    return Response(
        json.dumps(json.loads(stringify(body) or "{}"), ensure_ascii=False, indent=1) + "\n",
        media_type="application/json",
        headers={"content-disposition": 'attachment; filename="eval-case.json"'},
    )
