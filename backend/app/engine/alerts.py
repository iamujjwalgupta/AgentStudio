"""Tells a workspace when something needs attention (Workstream I): looks through every
workspace's records every ALERTS_INTERVAL_SECONDS, by each one's own rules, and sends its owner and
admins one message for what is new, through the workspace's own email and Slack.

Each thing is announced once while it lasts, and not again within a day of being announced should
it come and go. Off unless ALERTS_ENABLED: the Operations page shows the same things either way.
Safe on several instances: one brings a workspace's alerts up to date at a time.
"""

import asyncio
import contextlib
from typing import Any

import structlog

from app.db.tenancy import workspace
from app.domain.alert_rules import KINDS
from app.engine.context import Deps, message_of
from app.notify import admin_emails, notify
from app.repositories import alerts
from app.repositories.operations import findings
from app.repositories.runs import recovers

log = structlog.get_logger(__name__)

IN_ONE_MESSAGE = 10

# The workspaces where there can be something to find, or to close.
LOOK_AT = """
select o.id::text as id from orgs o
 where not exists (select 1 from org_controls c where c.org_id = o.id and c.suspended_at is not null)
   and (exists (select 1 from runs r where r.org_id = o.id
                   and (r.started_at > now() - interval '15 days'
                        or r.status in ('running', 'awaiting_approval', 'awaiting_outcome_check')))
        or exists (select 1 from audit_events e where e.org_id = o.id and e.at > now() - interval '1 day'
                      and e.action = 'Scheduled run could not start')
        or exists (select 1 from health_alerts h where h.org_id = o.id and h.resolved_at is null))
 order by o.id"""


def message(new: list[dict[str, Any]]) -> tuple[str, str]:
    """The subject and the text for what is new."""
    first = new[0]
    subject = (
        f"{first['agentName']}: {first['title'][0].lower()}{first['title'][1:]}"
        if len(new) == 1
        else f"{len(new)} things need attention in your workspace"
    )
    lines = [f"• {f['agentName']} — {KINDS[f['kind']]}. {f['detail']}" for f in new[:IN_ONE_MESSAGE]]
    if len(new) > IN_ONE_MESSAGE:
        lines.append(f"…and {len(new) - IN_ONE_MESSAGE} more.")
    return subject, "\n".join(lines) + "\n\nOpen Operations to see each one. Admins can change these alerts there."


async def look_at(deps: Deps, org_id: str) -> int:
    """One workspace: brings its alerts up to date and announces the new ones. How many."""
    async with deps.session() as s:
        if not await alerts.hold(s, org_id):
            return 0
        rules = await alerts.rules(s, org_id)
        new = await alerts.settle(s, org_id, await findings(s, org_id, rules, recovering=recovers(deps.settings)))
        if not rules["notify"]:
            new = []
        if new:  # recorded with the alerts themselves: a crash now loses a message, never repeats one
            await alerts.told(s, org_id, [f["alertId"] for f in new])
        await s.commit()
        if new:
            subject, body = message(new)
            await notify(
                s,
                deps.secret,
                org_id,
                event="needs_attention",
                http=deps.http,
                to=await admin_emails(s, org_id),
                entity_id=new[0]["runId"] or new[0]["agentId"],
                subject=subject,
                body=body,
            )
            await s.commit()
    return len(new)


async def look(deps: Deps) -> int:
    """One pass over every workspace. How many things were announced."""
    sent = 0
    for o in await deps.q(LOOK_AT):
        try:
            with workspace(o["id"]):
                sent += await look_at(deps, o["id"])
        except Exception as e:  # noqa: BLE001 - one workspace's trouble never keeps the others from hearing
            log.error("alerts.workspace_failed", org_id=o["id"], error=message_of(e))
    return sent


async def run_alerts(deps: Deps, every: float) -> None:
    while True:
        try:
            sent = await look(deps)
            if sent:
                log.info("alerts.sent", things=sent)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - the worker outlives a bad pass
            log.error("alerts.pass_failed", error=message_of(e))
        await asyncio.sleep(every)


@contextlib.asynccontextmanager
async def alerts_running(deps: Deps):  # type: ignore[no-untyped-def]
    """Runs the worker for the life of the app while ALERTS_ENABLED is on."""
    s = deps.settings
    task = asyncio.create_task(run_alerts(deps, s.alerts_interval_seconds)) if s.alerts_enabled else None
    try:
        yield
    finally:
        if task:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
