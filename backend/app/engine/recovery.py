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
    awaiting_approval, all decided, resume_after_approvals()
      or every run it waited for has
      ended (delegation.py)
    awaiting_outcome_check,         resume_after_outcome_check(), or stop_at_outcome_check()
      the check answered              when the answer was "stop"

Only runs.resumable runs: started by this engine with the action log on, not a team run on
classic, on either runtime (an ADK run carries on from its stored session, app/adk/runtime.py; while
ADK_RUNTIME_ENABLED is off, one is failed with the reason rather than carried on). Runs the
legacy Next.js app starts on a shared database are never touched (Decision 6), nor runs from
before the log was on (their last turn may not be saved).
Recovery runs only while ACTION_LOG_ENABLED is on.

Parents and children (invoke_agent): a child whose parent is still running is left to its
parent, which carries it on through the action log (actions_agents.py); a parent waits while
one of its children is held under a live lease. Should the parent reach a child that is still
held, the parent is put down (actions.NotYet) and taken up again on a later pass. On ADK it
waits instead (awaiting_approval, state.waitingOn) and goes on when the child ends.

Every takeover is one atomic claim (FOR UPDATE SKIP LOCKED), so several app instances share a
backlog without two taking the same run, and each claim writes a new lease owner: a stopped
worker that comes back finds the run is no longer its own and stops (orchestrator.LeaseLost).
Each instance carries on at most RECOVERY_MAX_IN_FLIGHT runs at once. A run taken over
RECOVERY_MAX_ATTEMPTS times that keeps stopping is ended, failed, with the reason, rather than
retried for ever. When the app is stopped (a deploy, a scale-in) it hands its runs back
(orchestrator.hand_back_all), so they are taken over within a minute, not a lease later.
"""

import asyncio
import contextlib
import time
from typing import Any

import structlog

from app.engine.context import Deps, message_of
from app.engine.delegation import CHILD_OPEN, READY, WAITS
from app.engine.orchestrator import (
    LEASE,
    NO_USAGE,
    advance,
    dispatch,
    finish,
    hand_back_all,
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

# A parent waits while one of its children is being worked on.
_NO_CHILD_HELD = f"""not exists (select 1 from runs c where c.parent_run_id = r.id and c.status = 'running'
                                 and c.locked_at >= now() - interval '{LEASE}')"""

# What a suspended workspace has under way waits until it is opened again.
_NOT_SUSPENDED = """not exists (select 1 from org_controls oc
                                 where oc.org_id = r.org_id and oc.suspended_at is not null)"""

# Running runs whose lease ran out, claimed in one statement: rows another worker is claiming at
# the same moment are skipped, so instances share a backlog and never take the same run.
TAKE = f"""
with picked as (
    select r.id from runs r
     where r.resumable and r.status = 'running'
       and coalesce(r.locked_at, r.started_at) < now() - interval '{LEASE}'
       -- A child still inside its parent's call is carried on by the parent.
       and not exists (select 1 from runs p where p.id = r.parent_run_id and p.status = 'running')
       and {_NO_CHILD_HELD}
       and {_NOT_SUSPENDED}
     order by r.started_at
     limit :n
       for update of r skip locked
)
update runs r set locked_at = now(), recovery_attempts = r.recovery_attempts + 1, lease_owner = gen_random_uuid()
  from picked where r.id = picked.id
returning r.id::text as id, r.org_id::text as org_id, r.started_by::text as started_by,
          r.recovery_attempts, r.lease_owner::text as owner
"""

# Runs whose decisions (or outcome-check answer) were recorded but never acted on, and those that
# waited for the runs they had started, all of which have ended (delegation.carry_on_parent).
DECIDED = f"""
select r.id::text as id, r.status, r.org_id::text as org_id, r.started_by::text as started_by
  from runs r
 where r.resumable and r.status in ('awaiting_approval', 'awaiting_outcome_check')
   and not exists (select 1 from approvals a where a.run_id = r.id and a.status = 'pending')
   and {_NOT_SUSPENDED}
   and greatest((select max(a.decided_at) from approvals a where a.run_id = r.id),
                (select max(c.ended_at) from runs c where c.parent_run_id = r.id and {READY}))
       < now() - interval '{GRACE}'
   and not ({WAITS} and {CHILD_OPEN})
   and {_NO_CHILD_HELD}
 order by r.started_at
 limit :n
"""

# What this process's worker is carrying on (background passes): at most RECOVERY_MAX_IN_FLIGHT.
_in_flight: set[asyncio.Task[Any]] = set()


def gave_up(attempts: int) -> str:
    return (
        f"This run stopped {attempts} times while it was being worked on, so it was not carried on again. "
        "Nothing it had already done was repeated. Start it again once the cause is fixed."
    )


async def _as(deps: Deps, user_id: str | None) -> dict[str, Any]:
    """Whom the carried-on run acts for: the person who started it, as when it started."""
    who = await deps.one("select name from users where id = cast(:u as uuid)", u=user_id) if user_id else None
    return {"id": user_id or "", "name": (who or {}).get("name") or ACTOR["name"]}


def _start(work: Any, run_id: str) -> None:
    task = dispatch(work, run_id)
    _in_flight.add(task)
    task.add_done_callback(_in_flight.discard)


async def _carry_on_running(deps: Deps, c: dict[str, Any], background: bool) -> str:
    """A run this worker has just claimed (TAKE)."""
    attempts = int(c["recovery_attempts"])
    if attempts > deps.settings.recovery_max_attempts:
        why = gave_up(attempts - 1)
        await finish(deps, c["id"], "failed", None, why, NO_USAGE)
        await deps.audit(
            c["org_id"], ACTOR, "Run ended after repeated interruptions", "run", c["id"], {"attempts": attempts - 1}
        )
        return "ended"
    await deps.audit(c["org_id"], ACTOR, "Run carried on after an interruption", "run", c["id"], {"attempt": attempts})
    work = advance(deps, c["id"], await _as(deps, c["started_by"]), c["owner"])
    if background:
        _start(work, c["id"])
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
        _start(work, c["id"])
    else:
        await work
    return "resumed"


async def recover_once(deps: Deps, *, background: bool = False, limit: int = PER_PASS) -> dict[str, Any]:
    """One pass: claims the runs to carry on and carries each on (in the background when
    `background`, as the worker does, at most RECOVERY_MAX_IN_FLIGHT at once; awaited
    otherwise). What became of each."""
    if not deps.settings.action_log_enabled:
        return {"skipped": "The action log is off: a resumed run could repeat what it had done.", "runs": {}}
    room = max(0, min(limit, deps.settings.recovery_max_in_flight - len(_in_flight))) if background else limit
    out: dict[str, str] = {}
    if room == 0:
        return {"runs": out, "busy": len(_in_flight)}
    taken = await deps.q(TAKE, n=room)
    decided = await deps.q(DECIDED, n=room - len(taken)) if len(taken) < room else []
    for c in taken:
        try:
            out[c["id"]] = await _carry_on_running(deps, c, background)
        except Exception as e:  # noqa: BLE001 - one run's failure never stops the others
            out[c["id"]] = f"error: {message_of(e)}"
            log.error("recovery.run_failed", run_id=c["id"], error=message_of(e))
    for c in decided:
        try:
            out[c["id"]] = await _carry_on_decided(deps, c, background)
        except Exception as e:  # noqa: BLE001
            out[c["id"]] = f"error: {message_of(e)}"
            log.error("recovery.run_failed", run_id=c["id"], error=message_of(e))
    return {"runs": out, "busy": len(_in_flight)}


async def run_recovery(deps: Deps, every: float) -> None:
    """The worker: a pass now, then one every `every` seconds, until cancelled."""
    log.info("recovery.started", every=every, max_in_flight=deps.settings.recovery_max_in_flight)
    while True:
        try:
            t0 = time.monotonic()
            r = await recover_once(deps, background=True)
            for run_id, what in r["runs"].items():
                log.info("recovery.run", run_id=run_id, outcome=what)
            # One line a pass: a log-based metric of it shows the worker is alive on an instance.
            log.info(
                "recovery.pass",
                carried_on=len(r["runs"]),
                in_flight=r.get("busy", 0),
                ms=int((time.monotonic() - t0) * 1000),
            )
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
            # Stopped (a deploy, a scale-in): the runs this instance was working on are handed
            # back, so another instance takes them over within a minute, not a lease later.
            handed = await hand_back_all()
            if handed:
                log.info("recovery.handed_back", runs=handed)
