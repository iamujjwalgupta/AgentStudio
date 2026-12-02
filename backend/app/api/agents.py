"""Agents. For now, the list: the same path, parameters and JSON as the Next.js app."""

from fastapi import APIRouter

from app.api.deps import CurrentUser, Session
from app.repositories.agents import ListQuery, list_agents_page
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
