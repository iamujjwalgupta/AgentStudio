"""How the platform itself is doing, for its administrators: whether work is moving in all the
workspaces together. Counts and times only, never which run, agent or person, nor what a run said:
that stays with the workspace."""

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.engine.orchestrator import LEASE
from app.repositories.runs import stuck_sql

# A schedule this late has been missed: the scheduler looks once a minute.
LATE = "5 minutes"


async def platform_health(session: AsyncSession, *, recovering: bool) -> dict[str, Any]:
    row = (
        (
            await session.execute(
                text(
                    f"""
with day as (select r.status, r.org_id from runs r
              where r.started_at > now() - interval '1 day' and r.eval_result_id is null)
select (select count(*)::int from day) as started,
       (select count(*)::int from day where status = 'completed') as completed,
       (select count(*)::int from day where status = 'failed') as failed,
       (select count(distinct org_id)::int from day where status = 'failed') as failed_in,
       (select count(distinct org_id)::int from day) as workspaces,
       (select count(*)::int from runs r where r.status = 'running') as running,
       (select count(*)::int from runs r where {stuck_sql(recovering)}) as stuck,
       (select count(*)::int from runs r where r.status = 'running' and r.resumable
           and coalesce(r.locked_at, r.started_at) < now() - interval '{LEASE}') as interrupted,
       (select count(*)::int from runs r where r.status = 'awaiting_approval') as awaiting_approval,
       (select count(*)::int from runs r where r.status = 'awaiting_outcome_check') as awaiting_check,
       (select count(*)::int from agents a left join org_controls c on c.org_id = a.org_id
         where a.status = 'published' and a.schedule is not null and c.suspended_at is null
           and a.next_run_at < now() - interval '{LATE}') as late,
       (select count(*)::int from notifications where status = 'failed'
           and created_at > now() - interval '1 day') as not_delivered,
       (select count(*)::int from health_alerts where resolved_at is null and acknowledged_at is null) as alerts"""
                )
            )
        )
        .mappings()
        .one()
    )
    r = dict(row)
    return {
        "lastDay": {
            "started": r["started"],
            "completed": r["completed"],
            "failed": r["failed"],
            "failedIn": r["failed_in"],
            "workspaces": r["workspaces"],
            "notDelivered": r["not_delivered"],
        },
        "now": {
            "running": r["running"],
            "stuck": r["stuck"],
            "interrupted": r["interrupted"],
            "awaitingApproval": r["awaiting_approval"],
            "awaitingCheck": r["awaiting_check"],
            "lateSchedules": r["late"],
            "openAlerts": r["alerts"],
        },
    }
