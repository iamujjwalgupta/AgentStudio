"""The Runs list: filtered and paged on the server, with the numbers above it. A
port of src/lib/run-list.ts (listRuns, runSummary, filtersFrom).

A run still "running" after STUCK_MINUTES is flagged as stuck: the orchestrator
works in short bursts, so a run that long without finishing has usually stopped
(a restart, a crash) rather than still working. Not so for a run the recovery worker
looks after (RECOVERY_ENABLED with ACTION_LOG_ENABLED, and the run resumable): it is
carried on, or ended after too many interruptions, so it is never left stuck.
"""

import math
import re
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.schedule import to_iso_string
from app.export.js import num_str, number

STUCK_MINUTES = 30


def recovers(settings: Any) -> bool:
    """Whether this app's recovery worker carries interrupted runs on (app/engine/recovery.py)."""
    return bool(settings.recovery_enabled and settings.action_log_enabled)


def stuck_sql(recovering: bool, r: str = "r.") -> str:
    """The SQL test for a stuck run (`r` is the runs alias with its dot, or "")."""
    old = f"{r}status = 'running' and {r}started_at < now() - interval '{STUCK_MINUTES} minutes'"
    return f"({old} and not coalesce({r}resumable, false))" if recovering else f"({old})"


# Which plain-language group a stored trigger belongs to.
TRIGGER_KIND = """case
  when r.dry_run or r.trigger = 'rehearsal' then 'rehearsal'
  when r.trigger like 'swarm%' or r.parent_run_id is not null then 'team'
  when r.trigger in ('manual','schedule','api','test') then r.trigger
  else 'other' end"""

_AGENT_ID = re.compile(r"^[0-9a-f-]{36}$", re.I)


@dataclass
class RunFilters:
    q: str = ""
    status: str = ""  # running | awaiting_approval | completed | failed | rejected | cancelled | stuck
    trigger: str = ""  # manual | schedule | api | team | rehearsal | test
    agent_id: str = ""
    days: float = 30  # 0 = all time
    page: int = 1
    page_size: int = 25

    @classmethod
    def from_params(cls, params: dict[str, str]) -> "RunFilters":
        """As filtersFrom: lenient, with the same defaults (30 days, page 1, 25 a page)."""
        raw_days = params.get("days")
        days = number(raw_days if raw_days is not None else "30")
        page = number(params.get("page", "1")) or 1
        page_size = number(params.get("pageSize", "25")) or 25
        return cls(
            q=params.get("q", "")[:200],
            status=params.get("status", ""),
            trigger=params.get("trigger", ""),
            agent_id=params.get("agent", ""),
            days=days if math.isfinite(days) and days >= 0 else 30,
            # Whole numbers only (a fraction would make an invalid OFFSET in the TypeScript).
            page=max(int(page) if math.isfinite(page) else 1, 1),
            page_size=min(max(int(page_size) if math.isfinite(page_size) else 25, 5), 100),
        )


def _where(
    org_id: str, f: RunFilters, with_status: bool = True, recovering: bool = False
) -> tuple[str, dict[str, Any]]:
    params: dict[str, Any] = {"org": org_id}
    # An evaluation's runs are shown with the evaluation (the agent's Evals tab), not here.
    cond = ["r.org_id = cast(:org as uuid)", "r.eval_result_id is null"]
    if f.days and f.days > 0:
        cond.append("r.started_at >= now() - cast(:days || ' days' as interval)")
        params["days"] = num_str(f.days)
    if f.agent_id and _AGENT_ID.match(f.agent_id):
        cond.append("r.agent_id = cast(:agent as uuid)")
        params["agent"] = f.agent_id
    if f.trigger:
        cond.append(f"({TRIGGER_KIND}) = :trigger")
        params["trigger"] = f.trigger
    if f.q.strip():
        cond.append("(a.name ilike :q or r.input ilike :q)")
        params["q"] = "%" + re.sub(r"[%_\\]", lambda m: "\\" + m.group(0), f.q.strip()) + "%"
    if with_status and f.status:
        if f.status == "stuck":
            cond.append(stuck_sql(recovering))
        elif f.status == "running":
            cond.append(f"r.status = 'running' and not {stuck_sql(recovering)}")
        elif f.status == "needs_review":
            cond.append("r.status = 'completed' and r.review->>'status' = 'needs_review'")
        elif f.status == "completed":
            # Succeeded: completed, and not marked for review.
            cond.append("r.status = 'completed' and coalesce(r.review->>'status', '') <> 'needs_review'")
        else:
            cond.append("r.status = :status")
            params["status"] = f.status
    return " and ".join(cond), params


async def list_runs(session: AsyncSession, org_id: str, f: RunFilters, recovering: bool = False) -> dict[str, Any]:
    cond, params = _where(org_id, f, recovering=recovering)
    base = f"from runs r join agents a on a.id = r.agent_id where {cond}"
    rows = (
        (
            await session.execute(
                text(
                    f"""select r.id::text, r.status, r.trigger, ({TRIGGER_KIND}) as trigger_kind, r.started_at,
                               r.ended_at, left(coalesce(r.input, ''), 240) as input, r.version, r.agent_id::text,
                               a.name as agent_name,
                               (select name from users where id = r.started_by) as started_by_name,
                               coalesce(r.cost_usd, 0)::float8 as cost_usd,
                               (coalesce(r.input_tokens,0) + coalesce(r.output_tokens,0)
                                + coalesce(r.cache_read_tokens,0) + coalesce(r.cache_write_tokens,0))::int as tokens,
                               coalesce(r.dry_run, false) as dry_run, r.parent_run_id::text,
                               r.review->>'status' as review_status,
                               (select count(*)::int from run_steps s where s.run_id = r.id) as steps,
                               (select count(*)::int from approvals ap
                                 where ap.run_id = r.id and ap.status = 'pending') as waiting,
                               {stuck_sql(recovering)} as stuck
                          {base}
                         order by r.started_at desc
                         limit {f.page_size} offset {(f.page - 1) * f.page_size}"""
                ),
                params,
            )
        )
        .mappings()
        .all()
    )
    total = (await session.execute(text(f"select count(*)::int {base}"), params)).scalar_one()
    runs = []
    for r in rows:
        row = dict(r)
        # As the TypeScript sends them: Date.toISOString().
        row["started_at"] = to_iso_string(row["started_at"])
        row["ended_at"] = to_iso_string(row["ended_at"]) if row["ended_at"] else None
        runs.append(row)
    return {"runs": runs, "total": total, "page": f.page, "pageSize": f.page_size}


async def run_summary(session: AsyncSession, org_id: str, f: RunFilters, recovering: bool = False) -> dict[str, Any]:
    """Counts for the period (and agent, trigger, search), whatever the status filter;
    and every agent that has run, for the agent filter."""
    cond, params = _where(org_id, f, with_status=False, recovering=recovering)
    s = (
        (
            await session.execute(
                text(
                    f"""select count(*)::int as total,
                          count(*) filter (where r.status = 'running'
                            and not {stuck_sql(recovering)})::int as running,
                          count(*) filter (where {stuck_sql(recovering)})::int as stuck,
                          count(*) filter (where r.status = 'awaiting_approval')::int as waiting,
                          count(*) filter (where r.status = 'failed')::int as failed,
                          count(*) filter (where r.status = 'rejected')::int as rejected,
                          count(*) filter (where r.status = 'cancelled')::int as cancelled,
                          count(*) filter (where r.status = 'completed'
                            and coalesce(r.review->>'status', '') <> 'needs_review')::int as completed,
                          count(*) filter (where r.status = 'completed'
                            and r.review->>'status' = 'needs_review')::int as needs_review,
                          coalesce(sum(r.cost_usd), 0)::float8 as cost,
                          coalesce(avg(extract(epoch from (r.ended_at - r.started_at)))
                            filter (where r.ended_at is not null), 0)::float8 as avg_seconds
                         from runs r join agents a on a.id = r.agent_id where {cond}"""
                ),
                params,
            )
        )
        .mappings()
        .one()
    )
    agents = (
        (
            await session.execute(
                text(
                    """select a.id::text, a.name, count(*)::int as n from runs r join agents a on a.id = r.agent_id
                        where r.org_id = cast(:org as uuid) and r.eval_result_id is null
                        group by a.id, a.name order by a.name"""
                ),
                {"org": org_id},
            )
        )
        .mappings()
        .all()
    )
    return {**dict(s), "agents": [dict(a) for a in agents]}
