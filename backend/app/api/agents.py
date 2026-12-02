"""Agents: the list, the quick look, and retiring / restoring. Same paths, parameters,
rules and messages as the Next.js app."""

import uuid

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.api.deps import CurrentUser, Session
from app.domain.schedule import to_iso_string
from app.repositories import agent_detail as detail
from app.repositories.agents import ListQuery, list_agents_page
from app.repositories.identity import write_audit
from app.schemas.agents import AgentListPage

router = APIRouter(tags=["agents"])


def _int(value: str | None) -> int | None:
    """Lenient like the Next.js route (Number(x) || default): "abc" or "" means the default."""
    try:
        return int(value) if value else None
    except ValueError:
        return None


@router.get("/agents/list", operation_id="listAgents", response_model=AgentListPage, response_model_exclude_unset=True)
async def list_agents(
    user: CurrentUser,
    session: Session,
    q: str | None = None,
    archetype: str | None = None,
    status: str | None = None,
    industry: str | None = None,
    process: str | None = None,
    flag: str | None = None,
    sort: str | None = None,
    page: str | None = None,
    pageSize: str | None = None,  # noqa: N803 - the Next.js app's parameter name
    meta: str | None = None,
) -> dict:
    """One page of the agents in the workspace being viewed, filtered, searched and sorted.

    Unknown values fall back to their defaults. With meta (the default; meta=0 turns it
    off) the response also carries the summary bar's numbers and the filter counts.
    """
    query = ListQuery.clean(
        q=q,
        archetype=archetype,
        status=status,
        industry=industry,
        process=process,
        flag=flag,
        sort=sort,
        page=_int(page),
        page_size=_int(pageSize),
        meta=meta != "0",
    )
    return await list_agents_page(session, user.org_id, query)


# ---- one agent: quick look, retire / restore ---------------------------------------


class RetireIn(BaseModel):
    action: str | None = None


def _valid_id(agent_id: str) -> str:
    try:
        return str(uuid.UUID(agent_id))
    except ValueError:
        raise HTTPException(status_code=404, detail="Not found") from None


@router.get("/agents/{agent_id}/summary", operation_id="agentSummary")
async def agent_summary(agent_id: str, user: CurrentUser, session: Session) -> dict:
    """What the Agents list's quick look shows: the live version's tools, data, skills
    and schedule, and the last five runs."""
    agent = await detail.get_agent(session, user.org_id, _valid_id(agent_id))
    if not agent:
        raise HTTPException(status_code=404, detail="Not found")
    return await detail.summary(session, user.org_id, agent)


@router.post("/agents/{agent_id}/retire", operation_id="retireAgent")
async def retire_agent(agent_id: str, body: RetireIn, user: CurrentUser, session: Session) -> dict:
    """Retire an agent ({"action": "retire"}) or bring it back ({"action": "restore"}).

    Retiring stops it running, on a schedule or by hand, and keeps every version, run
    and approval it produced. Anyone may retire: a safety valve must never be harder to
    reach than the risky action. Restoring puts it back into production, so it needs the
    same authority as publishing.
    """
    if body.action not in ("retire", "restore"):
        raise HTTPException(status_code=400, detail="Choose retire or restore.")
    agent = await detail.get_agent(session, user.org_id, _valid_id(agent_id))
    if not agent:
        raise HTTPException(status_code=404, detail="Not found")

    if body.action == "retire":
        if agent["status"] == "retired":
            raise HTTPException(status_code=409, detail="That agent is already retired.")
        await detail.set_status(session, user.org_id, agent["id"], "retired")
        await detail.sync_schedule(session, agent["id"])
        runs = await detail.run_count(session, agent["id"])
        await write_audit(
            session, user.org_id, user.id, user.name, "Retired agent", "agent", agent["id"],
            {"name": agent["name"], "wasVersion": agent["published_ver"], "runsKept": runs},
        )  # fmt: skip
        await session.commit()
        return {"ok": True, "status": "retired"}

    if not user.can_publish:
        raise HTTPException(
            status_code=403,
            detail="Only the workspace owner and admins can restore an agent, because it goes live again.",
        )
    if agent["status"] != "retired":
        raise HTTPException(status_code=409, detail="That agent is not retired.")
    # Back to what it was: live again if it had a published version, else a draft.
    back = "published" if agent["published_ver"] else "draft"
    await detail.set_status(session, user.org_id, agent["id"], back)
    sched = await detail.sync_schedule(session, agent["id"])
    audit_detail = {"name": agent["name"], "status": back}
    if sched["next"]:
        audit_detail["nextRun"] = to_iso_string(sched["next"])
    await write_audit(session, user.org_id, user.id, user.name, "Restored agent", "agent", agent["id"], audit_detail)
    await session.commit()
    return {"ok": True, "status": back, "schedule": sched}
