"""Scheduled agents: firing every published agent that has come due, in every
workspace. A port of src/app/api/cron/route.ts (the firing) and scripts/scheduler.mjs
(the once-a-minute heartbeat), so the Next.js app is no longer needed for schedules.

Claiming happens in one transaction with `for update skip locked`, and the next
firing is written before any run starts. Two schedulers racing (several API
instances, or this one and the Next.js app's during the cutover) therefore cannot
fire the same agent twice, and a crash mid-tick loses at most the runs it had
already claimed rather than looping on them forever.
"""

import asyncio
import contextlib
from typing import Any

import structlog
from sqlalchemy import text

from app.domain.schedule import next_run
from app.engine.context import Deps, message_of
from app.engine.orchestrator import start_run
from app.engine.run_input import compose_run_input
from app.engine.run_start import budget_check
from app.repositories.identity import write_audit

log = structlog.get_logger(__name__)

MAX_PER_TICK = 20
ACTOR = "scheduler"


async def _claim(deps: Deps) -> list[dict[str, Any]]:
    """The agents that are due, each moved on to its next firing, in one transaction."""
    async with deps.sessionmaker() as s, s.begin():
        due = [
            dict(r)
            for r in (
                await s.execute(
                    text(
                        """select a.id::text as id, a.org_id::text as org_id, a.name, a.owner_id::text as owner_id,
                                  a.published_ver, a.schedule, us.name as owner_name
                             from agents a
                             left join users us on us.id = a.owner_id
                            where a.status = 'published'
                              and a.next_run_at is not null
                              and a.next_run_at <= now()
                              and a.schedule is not null
                              and not exists (select 1 from org_controls c
                                               where c.org_id = a.org_id and c.suspended_at is not null)
                            order by a.next_run_at
                            limit :n
                            for update of a skip locked"""
                    ),
                    {"n": MAX_PER_TICK},
                )
            )
            .mappings()
            .all()
        ]
        # Read once the agents are held, so a change of zone cannot fall in between
        # (app/repositories/workspace_time.py).
        zones = {
            r.id: r.timezone
            for r in await s.execute(
                text("select id::text as id, timezone from orgs where id = any(cast(:o as uuid[]))"),
                {"o": list({a["org_id"] for a in due})},
            )
        }
        for a in due:
            nxt = next_run(a["schedule"], zones[a["org_id"]])
            await s.execute(
                text("update agents set next_run_at = :n, last_run_at = now() where id = cast(:a as uuid)"),
                {"a": a["id"], "n": nxt},
            )
    return due


async def _fire(deps: Deps, a: dict[str, Any]) -> str:
    """Starts one claimed agent's run; raises with the reason it could not start."""
    # An unattended run is exactly the kind that quietly overspends.
    why = await budget_check(deps, a["org_id"], a["id"])
    if why:
        raise RuntimeError(why)
    v = (
        await deps.one(
            "select spec, version from agent_versions where agent_id = cast(:a as uuid) and version = :v",
            a=a["id"],
            v=a["published_ver"],
        )
        if a["published_ver"]
        else None
    )
    spec = (v or {}).get("spec")
    if not isinstance(spec, dict) or not isinstance(spec.get("steps"), list) or not spec["steps"]:
        raise RuntimeError("The published version has no instructions.")
    raw_trigger = spec.get("trigger")
    trigger: dict[str, Any] = raw_trigger if isinstance(raw_trigger, dict) else {}
    standing = trigger.get("inputs") or {}
    standing = standing if isinstance(standing, dict) else {}
    free = trigger.get("input") or ""
    free = free if isinstance(free, str) else ""
    return await start_run(
        deps,
        org_id=a["org_id"],
        agent_id=a["id"],
        spec=spec,
        version=v["version"],  # type: ignore[index]
        # Nobody is at the keyboard, so the standing values stand in for the form.
        input=compose_run_input(spec, standing, free),
        inputs=standing,
        user={"id": a["owner_id"] or "", "name": a["owner_name"] or ACTOR},
        trigger="schedule",
    )


async def fire_due(deps: Deps) -> dict[str, Any]:
    """One tick: claims what is due and starts each run. What started and what did not."""
    claimed = await _claim(deps)
    started: list[dict[str, str]] = []
    failed: list[dict[str, str]] = []
    for a in claimed:
        try:
            started.append({"agent": a["name"], "runId": await _fire(deps, a)})
        except Exception as e:  # noqa: BLE001 - one agent's failure never stops the others
            err = message_of(e)
            failed.append({"agent": a["name"], "error": err})
            async with deps.session() as s:
                await write_audit(
                    s,
                    a["org_id"],
                    None,
                    ACTOR,
                    "Scheduled run could not start",
                    "agent",
                    a["id"],
                    {"agent": a["name"], "error": err},
                )
    return {"ok": True, "claimed": len(claimed), "started": started, "failed": failed}


async def run_scheduler(deps: Deps, every: float) -> None:
    """The heartbeat: a tick now, then one every `every` seconds, until cancelled. A
    failed tick is logged and the next one tries again."""
    log.info("scheduler.started", every=every)
    while True:
        try:
            r = await fire_due(deps)
            for s in r["started"]:
                log.info("scheduler.started_run", agent=s["agent"], run_id=s["runId"])
            for f in r["failed"]:
                log.warning("scheduler.run_failed_to_start", agent=f["agent"], error=f["error"])
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - the heartbeat outlives a bad tick
            log.error("scheduler.tick_failed", error=message_of(e))
        await asyncio.sleep(every)


@contextlib.asynccontextmanager
async def scheduler_running(deps: Deps, enabled: bool, every: float):  # type: ignore[no-untyped-def]
    """Runs the heartbeat for the life of the app when enabled."""
    task = asyncio.create_task(run_scheduler(deps, every)) if enabled else None
    try:
        yield
    finally:
        if task:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
