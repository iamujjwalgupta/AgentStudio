"""One page of the Agents list, filtered, searched and sorted in the database.

A port of src/lib/agent-list.ts (listAgentsPage, summaryFor, facetsFor): the same
SQL, so the two apps return the same rows, counts and facets for the same query.

Domains are written "Industry · CODE (function)", e.g. "Automobile · P2P (Vendor
Payment Excise)". They are split here into industry, process code and function,
which is what the list shows and filters on; a free-text domain has no industry
or code and is shown as written.
"""

import math
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

ARCHETYPES = ("analyst", "author", "operator", "sentinel")
STATUSES = ("published", "draft", "retired", "all")
FLAGS = ("scheduled", "recent", "awaiting")
PAGE_SIZES = (10, 25, 50, 100)
DEFAULT_PAGE_SIZE = 25

ORDER = {
    "updated": "b.updated_at desc",
    "name": "lower(b.name) asc, b.updated_at desc",
    "lastrun": "lr.started_at desc nulls last, b.updated_at desc",
    "runs": "run_count desc, b.updated_at desc",
    "domain": "lower(coalesce(b.domain, '')) asc, b.updated_at desc",
}

# Parsing the domain once, in SQL, so filters and facets agree with what is shown.
BASE = r"""
  select a.id, a.name, a.description, a.archetype, a.status, a.published_ver, a.next_run_at,
         a.schedule_caveat, a.updated_at, a.owner_id,
         a.draft_spec->>'domain' as domain,
         nullif(split_part(a.draft_spec->>'domain', ' · ', 1), coalesce(a.draft_spec->>'domain', '')) as industry,
         substring(a.draft_spec->>'domain' from '· *([A-Za-z0-9]{2,6}) *(?:\(|$)') as process,
         substring(a.draft_spec->>'domain' from '· *[A-Za-z0-9]{2,6} *\(([^)]*)\)') as process_name
    from agents a
   where a.org_id = cast(:org as uuid)"""


@dataclass
class ListQuery:
    q: str = ""
    archetype: str = "all"
    status: str = "all"
    industry: str = ""
    process: str = ""
    flag: str = ""
    sort: str = "updated"
    page: int = 1
    page_size: int = DEFAULT_PAGE_SIZE
    meta: bool = True

    @classmethod
    def clean(
        cls,
        *,
        q: str | None = None,
        archetype: str | None = None,
        status: str | None = None,
        industry: str | None = None,
        process: str | None = None,
        flag: str | None = None,
        sort: str | None = None,
        page: int | None = None,
        page_size: int | None = None,
        meta: bool = True,
    ) -> "ListQuery":
        """Anything unknown falls back to its default, as in the Next.js app."""
        return cls(
            q=(q or "").strip()[:200],
            archetype=archetype if archetype in ARCHETYPES else "all",
            status=status if status in STATUSES else "all",
            industry=(industry or "").strip()[:100],
            process=(process or "").strip()[:20],
            flag=flag if flag in FLAGS else "",
            sort=sort if sort in ORDER else "updated",
            page=page or 1,
            page_size=page_size if page_size in PAGE_SIZES else DEFAULT_PAGE_SIZE,
            meta=meta,
        )


def _like_escape(s: str) -> str:
    """A search for "50%" means the text, not a pattern."""
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _filter(query: ListQuery) -> tuple[str, dict[str, Any]]:
    where: list[str] = []
    params: dict[str, Any] = {}
    if query.status != "all":
        where.append("b.status = :status")
        params["status"] = query.status
    if query.archetype != "all":
        where.append("b.archetype = :archetype")
        params["archetype"] = query.archetype
    if query.industry:
        where.append("b.industry = :industry")
        params["industry"] = query.industry
    if query.process == "other":
        where.append("b.process is null")
    elif query.process:
        where.append("b.process = :process")
        params["process"] = query.process
    if query.flag == "scheduled":
        where.append("b.next_run_at is not null and b.status = 'published'")
    if query.flag == "recent":
        where.append(
            "exists (select 1 from runs r where r.agent_id = b.id and r.eval_result_id is null"
            " and r.started_at > now() - interval '7 days')"
        )
    if query.flag == "awaiting":
        where.append(
            "exists (select 1 from approvals ap join runs r on r.id = ap.run_id"
            " where r.agent_id = b.id and ap.status = 'pending')"
        )
    if query.q:
        where.append(
            "(b.name ilike :needle or b.description ilike :needle"
            " or coalesce(b.domain, '') ilike :needle or b.archetype ilike :needle)"
        )
        params["needle"] = f"%{_like_escape(query.q)}%"
    return (" and ".join(where) if where else "true"), params


async def list_agents_page(session: AsyncSession, org_id: str, query: ListQuery) -> dict[str, Any]:
    flt, params = _filter(query)
    params["org"] = org_id

    counts = (
        await session.execute(
            text(
                f"""with b as ({BASE})
                    select count(*) filter (where {flt})::int as total,
                           count(*)::int as total_all,
                           count(*) filter (where b.status = 'retired')::int as retired
                      from b"""
            ),
            params,
        )
    ).one()
    total = counts.total or 0
    total_pages = max(1, math.ceil(total / query.page_size))
    page = min(max(1, int(query.page or 1)), total_pages)

    rows = (
        await session.execute(
            text(
                f"""with b as ({BASE})
                    select b.id::text, b.name, b.description, b.archetype, b.status, b.published_ver,
                           b.next_run_at, b.owner_id::text, b.schedule_caveat, b.domain, b.industry,
                           b.process, b.process_name,
                           (select count(*)::int from runs r
                             where r.agent_id = b.id and r.eval_result_id is null) as run_count,
                           lr.started_at as last_run_at, lr.status as last_run_status,
                           (select count(*)::int from approvals ap join runs r on r.id = ap.run_id
                             where r.agent_id = b.id and ap.status = 'pending') as pending_approvals
                      from b
                      left join lateral (
                        select r.started_at, r.status from runs r
                         where r.agent_id = b.id and r.eval_result_id is null
                         order by r.started_at desc limit 1
                      ) lr on true
                     where {flt}
                     order by {ORDER[query.sort]}
                     limit :limit offset :offset"""
            ),
            {**params, "limit": query.page_size, "offset": (page - 1) * query.page_size},
        )
    ).mappings()

    result: dict[str, Any] = {
        "agents": [dict(r) for r in rows],
        "total": total,
        "totalAll": counts.total_all or 0,
        "retiredCount": counts.retired or 0,
        "page": page,
        "pageSize": query.page_size,
    }
    if query.meta:
        result["summary"] = await _summary(session, org_id)
        result["facets"] = await _facets(session, org_id)
    return result


async def _summary(session: AsyncSession, org_id: str) -> dict[str, int]:
    """The numbers in the summary bar, across the whole workspace."""
    s = (
        await session.execute(
            text(
                """select count(*) filter (where a.status = 'published')::int as live,
                          count(*) filter (where a.status = 'draft')::int as drafts,
                          count(*) filter (where a.status = 'published' and a.next_run_at is not null)::int
                            as scheduled,
                          count(*) filter (where a.status = 'retired')::int as retired,
                          count(*) filter (where exists (
                            select 1 from runs r where r.agent_id = a.id and r.eval_result_id is null
                               and r.started_at > now() - interval '7 days'))::int as ran_this_week,
                          count(*) filter (where exists (
                            select 1 from approvals ap join runs r on r.id = ap.run_id
                             where r.agent_id = a.id and ap.status = 'pending'))::int as awaiting
                     from agents a where a.org_id = cast(:org as uuid)"""
            ),
            {"org": org_id},
        )
    ).one()
    return {
        "live": s.live or 0,
        "drafts": s.drafts or 0,
        "scheduled": s.scheduled or 0,
        "ranThisWeek": s.ran_this_week or 0,
        "awaiting": s.awaiting or 0,
        "retired": s.retired or 0,
    }


async def _facets(session: AsyncSession, org_id: str) -> dict[str, Any]:
    """Counts for the type, industry and process filters, over every agent."""
    p = {"org": org_id}
    types = (
        await session.execute(
            text("select archetype, count(*)::int as n from agents where org_id = cast(:org as uuid) group by 1"), p
        )
    ).all()
    industries = (
        await session.execute(
            text(
                f"""with b as ({BASE}) select industry as name, count(*)::int as count
                      from b where industry is not null group by 1 order by 2 desc, 1"""
            ),
            p,
        )
    ).mappings()
    # Each process's most common functions and industries, not the first ones alphabetically.
    processes = (
        await session.execute(
            text(
                f"""with b as ({BASE}),
                         live as (select * from b where b.process is not null)
                    select p.process as code, count(*)::int as count,
                           count(*) filter (where p.status = 'published')::int as live,
                           (select array_agg(x.process_name order by x.n desc, x.process_name) from (
                              select process_name, count(*) as n from live l
                               where l.process = p.process and l.process_name is not null
                               group by 1 order by 2 desc, 1 limit 3) x) as functions,
                           (select array_agg(y.industry order by y.n desc, y.industry) from (
                              select industry, count(*) as n from live l
                               where l.process = p.process and l.industry is not null
                               group by 1 order by 2 desc, 1 limit 4) y) as industries
                      from live p group by p.process order by 2 desc, 1"""
            ),
            p,
        )
    ).mappings()
    other = (
        await session.execute(text(f"with b as ({BASE}) select count(*)::int from b where process is null"), p)
    ).scalar_one()
    return {
        "types": {t.archetype: t.n for t in types},
        "industries": [dict(i) for i in industries],
        "processes": [
            {**dict(x), "functions": x["functions"] or [], "industries": x["industries"] or []} for x in processes
        ],
        "otherProcess": other or 0,
    }
