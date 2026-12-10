"""Automatic recovery (Phase 1b stage 6): carries on runs that stopped because their worker
did, without repeating anything they already did.

A worker holds a run by a lease (orchestrator.LEASE, refreshed by its heartbeat). If the
process dies, the lease runs out and the run sits on 'running' with nobody working on it.
A run can also stop between a person's decision (or outcome-check answer) being recorded
and the request that recorded it carrying the run on. Recovery looks for both every
RECOVERY_INTERVAL_SECONDS and carries each on:

    running, lease run out          advance() under a fresh claim. The saved turn is carried
                                    on with the same call ids, and every call goes through the
                                    action log (actions.perform): done calls are answered from
                                    the log, safe ones are repeated under the same key, and one
                                    that cannot be repeated asks "Did this happen?" (or fails
                                    closed with outcome checks off). Nothing runs twice.
    awaiting_approval, all decided  resume_after_approvals()
    awaiting_outcome_check,         resume_after_outcome_check(), or stop_at_outcome_check()
      the check answered              when the answer was "stop"

Only runs.resumable runs: started by this engine with the action log on, classic runtime,
not a team run. Runs the legacy Next.js app starts on a shared database are never touched
(Decision 6), nor runs from before the log was on (their last turn may not be saved).
Recovery runs only while ACTION_LOG_ENABLED is on.

Parents and children (invoke_agent): a child whose parent is still running is left to its
parent, which carries it on through the action log (actions_agents.py); a parent waits while
one of its children is held under a live lease. Should the parent reach a child that is still
held, the parent is put down (actions.NotYet) and taken up again on a later pass.

Every takeover is one atomic claim, so several app instances (or a stopped worker coming back)
never work on the same run at once. A run taken over RECOVERY_MAX_ATTEMPTS times that keeps
stopping is ended, failed, with the reason, rather than retried for ever.
"""

import asyncio
import contextlib
from typing import Any

import structlog

from app.engine.context import Deps, message_of
from app.engine.orchestrator import (
    LEASE,
    NO_USAGE,
    advance,
    dispatch,
    finish,
    resume_after_approvals,
    resume_after_outcome_check,
    stop_at_outcome_check,
)
from app.engine.outcome_checks import check_of
from app.export.js import text

log = structlog.get_logger(__name__)

ACTOR = {"name": "Automatic recovery"}
# A decision's own request carries its run on; recovery steps in only once it plainly has not.
GRACE = "1 minute"
PER_PASS = 20

CANDIDATES = f"""
select r.id::text as id, r.status, r.org_id::text as org_id, r.started_by::text as started_by
  from runs r
 where r.resumable
   and (
         (r.status = 'running' and coalesce(r.locked_at, r.started_at) < now() - interval '{LEASE}')
      or (r.status in ('awaiting_approval', 'awaiting_outcome_check')
          and not exists (select 1 from approvals a where a.run_id = r.id and a.status = 'pending')
          and (select max(a.decided_at) from approvals a where a.run_id = r.id) < now() - interval '{GRACE}')
   )
   -- A child still inside its parent's call is carried on by the parent.
   and not (r.status = 'running'
            and exists (select 1 from runs p where p.id = r.parent_run_id and p.status = 'running'))
   -- A parent waits while one of its children is being worked on.
   and not exists (select 1 from runs c where c.parent_run_id = r.id and c.status = 'running'
                     and c.locked_at >= now() - interval '{LEASE}')
 order by r.started_at
 limit :n
"""

CLAIM = f"""
update runs set locked_at = now(), recovery_attempts = recovery_attempts + 1
 where id = cast(:r as uuid) and resumable and status = 'running'
   and coalesce(locked_at, started_at) < now() - interval '{LEASE}'
returning recovery_attempts
"""


def gave_up(attempts: int) -> str:
    return (
        f"This run stopped {attempts} times while it was being worked on, so it was not carried on again. "
        "Nothing it had already done was repeated. Start it again once the cause is fixed."
    )


async def _as(deps: Deps, user_id: str | None) -> dict[str, Any]:
    """Whom the carried-on run acts for: the person who started it, as when it started."""
    who = await deps.one("select name from users where id = cast(:u as uuid)", u=user_id) if user_id else None
    return {"id": user_id or "", "name": (who or {}).get("name") or ACTOR["name"]}


async def _carry_on_running(deps: Deps, c: dict[str, Any], background: bool) -> str:
    claimed = await deps.one(CLAIM, r=c["id"])
    if not claimed:
        return "taken"  # another worker claimed it first, or it moved on
    attempts = int(claimed["recovery_attempts"])
    if attempts > deps.settings.recovery_max_attempts:
        why = gave_up(attempts - 1)
        await finish(deps, c["id"], "failed", None, why, NO_USAGE)
        await deps.audit(
            c["org_id"], ACTOR, "Run ended after repeated interruptions", "run", c["id"], {"attempts": attempts - 1}
        )
        return "ended"
    await deps.audit(c["org_id"], ACTOR, "Run carried on after an interruption", "run", c["id"], {"attempt": attempts})
    work = advance(deps, c["id"], await _as(deps, c["started_by"]), True)
    if background:
        dispatch(work, c["id"])
    else:
        await work
    return "resumed"


async def _carry_on_decided(deps: Deps, c: dict[str, Any], background: bool) -> str:
    if c["status"] == "awaiting_approval":
        work = resume_after_approvals(deps, c["id"], await _as(deps, c["started_by"]))
    else:
        last = await deps.one(
            """select a.impact, a.decided_by::text as decided_by, u.name from approvals a
                 left join users u on u.id = a.decided_by
                where a.run_id = cast(:r as uuid) and a.kind = 'outcome_check' and a.status <> 'pending'
                order by a.decided_at desc limit 1""",
            r=c["id"],
        )
        if not last:
            return "taken"
        who = {"id": last["decided_by"] or "", "name": last["name"] or ACTOR["name"]}
        check = check_of(last["impact"])
        if check.get("answer") == "stop":
            work = stop_at_outcome_check(deps, c["id"], who, text(check.get("label")) or "the action")
        else:
            work = resume_after_outcome_check(deps, c["id"], who)
    await deps.audit(c["org_id"], ACTOR, "Run carried on after its decision", "run", c["id"], {"waited": c["status"]})
    if background:
        dispatch(work, c["id"])
    else:
        await work
    return "resumed"


async def recover_once(deps: Deps, *, background: bool = False, limit: int = PER_PASS) -> dict[str, Any]:
    """One pass: finds the runs to carry on and carries each on (in the background when
    `background`, as the worker does; awaited otherwise). What became of each."""
    if not deps.settings.action_log_enabled:
        return {"skipped": "The action log is off: a resumed run could repeat what it had done.", "runs": {}}
    found = await deps.q(CANDIDATES, n=limit)
    out: dict[str, str] = {}
    for c in found:
        try:
            if c["status"] == "running":
                out[c["id"]] = await _carry_on_running(deps, c, background)
            else:
                out[c["id"]] = await _carry_on_decided(deps, c, background)
        except Exception as e:  # noqa: BLE001 - one run's failure never stops the others
            out[c["id"]] = f"error: {message_of(e)}"
            log.error("recovery.run_failed", run_id=c["id"], error=message_of(e))
    return {"runs": out}


async def run_recovery(deps: Deps, every: float) -> None:
    """The worker: a pass now, then one every `every` seconds, until cancelled."""
    log.info("recovery.started", every=every)
    while True:
        try:
            r = await recover_once(deps, background=True)
            for run_id, what in r["runs"].items():
                log.info("recovery.run", run_id=run_id, outcome=what)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - the worker outlives a bad pass
            log.error("recovery.pass_failed", error=message_of(e))
        await asyncio.sleep(every)


@contextlib.asynccontextmanager
async def recovery_running(deps: Deps):  # type: ignore[no-untyped-def]
    """Runs the worker for the life of the app when RECOVERY_ENABLED and ACTION_LOG_ENABLED
    are both on."""
    s = deps.settings
    if s.recovery_enabled and not s.action_log_enabled:
        log.warning("recovery.not_started", reason="RECOVERY_ENABLED needs ACTION_LOG_ENABLED")
    task = (
        asyncio.create_task(run_recovery(deps, s.recovery_interval_seconds))
        if s.recovery_enabled and s.action_log_enabled
        else None
    )
    try:
        yield
    finally:
        if task:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
