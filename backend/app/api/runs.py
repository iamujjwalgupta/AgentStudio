"""Runs: the list behind the Runs page. A single run's page (live steps, results,
deliverables) is still the Next.js app's; it moves with the run engine."""

from fastapi import APIRouter, Request

from app.api.deps import CurrentUser, Session
from app.repositories.runs import RunFilters, list_runs, run_summary

router = APIRouter(tags=["runs"])


@router.get("/runs/list", operation_id="listRuns")
async def get_runs(request: Request, user: CurrentUser, session: Session) -> dict:
    """One page of runs, newest first, filtered by q (agent or task text), status
    (running, awaiting_approval, completed, failed, rejected, stuck), trigger (manual,
    schedule, api, team, rehearsal, test), agent, days (0 = all time; default 30),
    page and pageSize. With summary=1, also the counts and the agents that have run."""
    params = dict(request.query_params)
    f = RunFilters.from_params(params)
    page = await list_runs(session, user.org_id, f)
    summary = await run_summary(session, user.org_id, f) if params.get("summary") == "1" else None
    return {**page, "summary": summary, "timezone": user.timezone or "UTC"}
