"""Outcome checks: "Did this happen?" (ADR-006 §2.4; Phase 1b stage 5).

A class-D call (one that cannot safely be repeated) reached the action log as started, and
the run stopped before its result was recorded. Nobody can tell from here whether it took
effect. With OUTCOME_CHECKS_ENABLED (and the action log) on, the run asks a person instead
of failing: an approvals row of kind 'outcome_check' for the call, and the run waits in
'awaiting_outcome_check'. The answer is a statement of fact, not an authorisation:

    happened         the log reads confirmed_done; the model is told it was carried out, and
                     it is not repeated
    did_not_happen   the log reads confirmed_not_done; the call runs once more under the same
                     key (if that attempt is cut short too, a second check is raised)
    stop             nothing is repeated or assumed; the run ends, cancelled, with the reason

Stored on the existing approval statuses (approved for happened, rejected otherwise) with the
answer in impact.outcomeCheck.answer, so the approvals status check is unchanged. Four-eyes
does not apply: anyone who may decide approvals may answer, including whoever started the run.

The legacy Next.js app shares the database: the trigger of migration 0008 refuses every write
to these rows unless the transaction says it is this app (WRITER), and the Next.js app leaves
them out of what it reads (src/lib/approval-kind.ts).
"""

import asyncio
import contextlib
from typing import Any, Literal

import structlog
from sqlalchemy import text as sql

from app.engine.actions import ActionUncertain
from app.engine.context import Deps
from app.export.js import stringify, text
from app.notify import approver_emails, notify
from app.tools.registry import tool_by_id

Answer = Literal["happened", "did_not_happen", "stop"]
ANSWERS: tuple[Answer, ...] = ("happened", "did_not_happen", "stop")

# Said by this app's transactions on outcome-check rows (migration 0008's trigger).
WRITER = "select set_config('agent_studio.writer', 'python', true)"

NO_HINT = "Check the target system for this action before answering."


async def write_as_python(deps: Deps, statement: str, **params: Any) -> list[dict[str, Any]]:
    """Runs one statement that creates or answers an outcome check, in a transaction that
    names this app: the database refuses it from anywhere else."""
    async with deps.sessionmaker() as s:
        await s.execute(sql(WRITER))
        r = await s.execute(sql(statement), params)
        rows = [dict(m) for m in r.mappings().all()] if getattr(r, "returns_rows", False) else []
        await s.commit()
        return rows


async def raise_check(
    deps: Deps,
    *,
    run_id: str,
    org_id: str,
    agent_name: str,
    tool_id: str,
    call_id: str,
    args: Any,
    uncertain: ActionUncertain,
    approval: dict[str, Any] | None = None,
) -> str:
    """Asks whether the call happened, unless that is already being asked: returns the check's
    id. The caller then holds the run in 'awaiting_outcome_check'. `approval`: the decided
    approval the call was carried out under, when it was held for a person."""
    waiting = await deps.one(
        """select id::text as id from approvals
            where run_id = cast(:r as uuid) and tool_use_id = :c and kind = 'outcome_check' and status = 'pending'""",
        r=run_id,
        c=call_id,
    )
    if waiting:
        return str(waiting["id"])
    asked = await deps.one(
        """select count(*)::int as n from approvals
            where run_id = cast(:r as uuid) and tool_use_id = :c and kind = 'outcome_check'""",
        r=run_id,
        c=call_id,
    )
    d = tool_by_id(tool_id)
    label = d.label if d else tool_id
    approved_by = None
    if approval and approval.get("decided_by"):
        who = await deps.one("select name from users where id = cast(:u as uuid)", u=approval["decided_by"])
        approved_by = who["name"] if who else None
    check = {
        "key": uncertain.key,
        "label": label,
        "attemptedAt": uncertain.attempted_at,
        "verifyHint": uncertain.hint or NO_HINT,
        # The second check for the same call: the re-run after "did not happen" was cut short.
        "attempt": (asked["n"] if asked else 0) + 1,
        **({"approvedBy": approved_by} if approved_by else {}),
    }
    # The card leads with what was approved, when the call was held: the same preview.
    before = approval.get("impact") if approval else None
    impact = {**(before if isinstance(before, dict) else {}), "outcomeCheck": check}
    [row] = await write_as_python(
        deps,
        """insert into approvals (run_id, org_id, tool, tool_use_id, payload, impact, kind)
           values (cast(:r as uuid), cast(:o as uuid), :t, :c, cast(:p as jsonb), cast(:i as jsonb), 'outcome_check')
           returning id::text as id""",
        r=run_id,
        o=org_id,
        t=tool_id,
        c=call_id,
        p=stringify(args if args is not None else {}),  # approvals.payload is not null
        i=stringify(impact),
    )
    from app.engine.orchestrator import add_step

    await add_step(
        deps,
        run_id,
        kind="approval",
        tool=tool_id,
        title=f"{label} — interrupted; did it happen?",
        input=args,
        output={"outcomeCheck": row["id"], "verifyHint": check["verifyHint"]},
        status="pending",
    )
    await deps.audit(
        org_id,
        {"name": "agent"},
        "Requested outcome check",
        "approval",
        row["id"],
        {"tool": tool_id, "runId": run_id, "key": uncertain.key, "attempt": check["attempt"]},
    )
    async with deps.session() as s:
        to = await approver_emails(s, org_id)
        await notify(
            s,
            deps.secret,
            org_id,
            event="approval_waiting",
            http=deps.http,
            entity_id=run_id,
            to=to,
            subject=f"{agent_name} stopped mid-action",
            body=(
                f'Please confirm whether "{label}" happened. The run stopped after starting it and before recording '
                "its result, and waits until someone answers.\n\nAnswer it under Approvals."
            ),
        )
    return str(row["id"])


def check_of(impact: Any) -> dict[str, Any]:
    c = impact.get("outcomeCheck") if isinstance(impact, dict) else None
    return c if isinstance(c, dict) else {}


async def answer_check(
    deps: Deps, *, check_id: str, org_id: str, answer: Answer, comment: str | None, user: dict[str, Any]
) -> dict[str, Any] | None:
    """Records the answer, once: None when it was already answered. The action log and the
    run's "did it happen?" step follow it in the same transaction, so they never disagree."""
    async with deps.sessionmaker() as s:
        await s.execute(sql(WRITER))
        row = (
            (
                await s.execute(
                    sql(
                        """update approvals set status = :st, comment = :cm, decided_by = cast(:u as uuid),
                                  decided_at = now(),
                                  impact = jsonb_set(coalesce(impact, '{}'::jsonb), '{outcomeCheck,answer}',
                                                     to_jsonb(cast(:a as text)))
                            where id = cast(:i as uuid) and org_id = cast(:o as uuid) and kind = 'outcome_check'
                              and status = 'pending'
                            returning tool, tool_use_id, run_id::text as run_id, impact"""
                    ),
                    {
                        "st": "approved" if answer == "happened" else "rejected",
                        "cm": comment or None,
                        "u": user["id"],
                        "a": answer,
                        "i": check_id,
                        "o": org_id,
                    },
                )
            )
            .mappings()
            .first()
        )
        if not row:
            await s.rollback()
            return None
        key = check_of(row["impact"]).get("key")
        if answer == "happened":
            # What the model is told when the run carries on: it happened, and who said so.
            await s.execute(
                sql(
                    """update action_log set state = 'confirmed_done', updated_at = now(),
                              result_ref = to_jsonb(cast(:t as text))
                        where idempotency_key = :k and state in ('intended', 'uncertain')"""
                ),
                {
                    "k": key,
                    "t": f"This action was carried out earlier (confirmed by {text(user.get('name'))}); "
                    "it was not repeated.",
                },
            )
        elif answer == "did_not_happen":
            await s.execute(
                sql(
                    """update action_log set state = 'confirmed_not_done', updated_at = now()
                        where idempotency_key = :k and state in ('intended', 'uncertain')"""
                ),
                {"k": key},
            )
        await s.execute(
            sql(
                """update run_steps set status = :st
                    where run_id = cast(:r as uuid) and status = 'pending' and output->>'outcomeCheck' = :i"""
            ),
            {"st": "ok" if answer != "stop" else "rejected", "r": row["run_id"], "i": check_id},
        )
        await s.commit()
        return dict(row)


# --- reminders (UX D3) --------------------------------------------------------------------------

# A check nobody has answered is raised again: first this long after it was asked, then every
# REMIND_EVERY after the last reminder, for as long as the run waits on it.
FIRST_REMINDER = "4 hours"
REMIND_EVERY = "24 hours"
PER_PASS = 50

log = structlog.get_logger(__name__)

# Due checks, claimed in one statement: each reminder is recorded on the check (remindedAt,
# reminders) as it is claimed, so instances running the same pass never send it twice.
CLAIM_DUE = f"""
with due as (
    select a.id from approvals a join runs r on r.id = a.run_id
     where a.kind = 'outcome_check' and a.status = 'pending' and r.status = 'awaiting_outcome_check'
       and case when a.impact->'outcomeCheck'->>'remindedAt' is null
                then a.created_at <= now() - interval '{FIRST_REMINDER}'
                else cast(a.impact->'outcomeCheck'->>'remindedAt' as timestamptz) <= now() - interval '{REMIND_EVERY}'
           end
     order by a.created_at
     limit :n
       for update of a skip locked
)
update approvals a
   set impact = jsonb_set(
         jsonb_set(coalesce(a.impact, '{{}}'::jsonb), '{{outcomeCheck,remindedAt}}', to_jsonb(now())),
         '{{outcomeCheck,reminders}}',
         to_jsonb(coalesce(cast(a.impact->'outcomeCheck'->>'reminders' as int), 0) + 1))
  from due, runs r, agents g
 where a.id = due.id and r.id = a.run_id and g.id = r.agent_id
returning a.id::text as id, a.run_id::text as run_id, a.org_id::text as org_id, a.impact,
          extract(epoch from now() - a.created_at)::float8 as waited_s, g.name as agent_name
"""


def _waited(seconds: float) -> str:
    hours = int(seconds // 3600)
    if hours < 48:
        return f"{hours} hour{'s' if hours != 1 else ''}"
    return f"{hours // 24} days"


async def remind_due(deps: Deps, limit: int = PER_PASS) -> list[str]:
    """One pass: reminds the approvers of every check due a reminder, through the workspace's
    approval-waiting notifications (its own choice of channels, or none). The checks reminded."""
    reminded: list[str] = []
    for c in await write_as_python(deps, CLAIM_DUE, n=limit):
        check = check_of(c["impact"])
        label = text(check.get("label")) or "the action"
        n = int(check.get("reminders") or 1)
        try:
            async with deps.session() as s:
                await notify(
                    s,
                    deps.secret,
                    c["org_id"],
                    event="approval_waiting",
                    http=deps.http,
                    entity_id=c["run_id"],
                    to=await approver_emails(s, c["org_id"]),
                    subject=f'Reminder: {c["agent_name"]} is still waiting — did "{label}" happen?',
                    body=(
                        f"{c['agent_name']} stopped mid-action {_waited(c['waited_s'])} ago and is still waiting "
                        f'for someone to confirm whether "{label}" happened. Nothing more happens until it is '
                        "answered.\n\nAnswer it under Approvals, or cancel the run from its page."
                    ),
                )
            await deps.audit(
                c["org_id"],
                {"name": "agent"},
                "Outcome check reminder sent",
                "approval",
                c["id"],
                {"runId": c["run_id"], "reminder": n},
            )
        except Exception as e:  # noqa: BLE001 - one check's reminder never stops the others
            log.error("outcome_check.remind_failed", check=c["id"], error=str(e) or type(e).__name__)
            continue
        reminded.append(c["id"])
    return reminded


async def run_reminders(deps: Deps, every: float) -> None:
    """The worker: a pass now, then one every `every` seconds, until cancelled."""
    while True:
        try:
            sent = await remind_due(deps)
            if sent:
                log.info("outcome_check.reminders", sent=len(sent))
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - the worker outlives a bad pass
            log.error("outcome_check.reminders_failed", error=str(e) or type(e).__name__)
        await asyncio.sleep(every)


@contextlib.asynccontextmanager
async def reminders_running(deps: Deps):  # type: ignore[no-untyped-def]
    """Runs the reminder worker for the life of the app while OUTCOME_CHECKS_ENABLED is on."""
    s = deps.settings
    task = (
        asyncio.create_task(run_reminders(deps, s.outcome_check_reminder_interval_seconds))
        if s.outcome_checks_enabled
        else None
    )
    try:
        yield
    finally:
        if task:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
