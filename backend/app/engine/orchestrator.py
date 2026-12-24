"""The run engine: a port of src/lib/orchestrator.ts (startRun, advance,
resumeAfterApprovals, finish), with its messages and its rules.

A run is a conversation with a model that may call tools. advance() drives it until
the model gives its answer, an action has to wait for a person, or something stops
it (a usage limit, the step budget, a model that keeps asking for what does not
exist). Every step is recorded as it happens, so the run page can show the work.

Entry is guarded by an atomic claim: the same run is never stepped by two workers
at once, which would carry out its actions twice (the same email sent twice). The
claim is a lease, so a worker that dies mid-run releases it by expiry rather than
wedging the run forever.
"""

import asyncio
import contextlib
import logging
import math
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import structlog

from app.db import tenancy
from app.deliverables.build import build_run_files
from app.domain.output import contract_of, missing_parts
from app.domain.output import instruction as contract_instruction
from app.domain.pricing import cost_of
from app.domain.providers import DEFAULT_PROVIDER, PROVIDER_LABEL
from app.domain.skills import skill_tools
from app.engine.actions import ActionUncertain, NotYet, is_logged, perform
from app.engine.context import Deps, ToolContext, message_of
from app.engine.figures import queries_data, refusal, run_known, untraced
from app.engine.guardrails import dlp_options, mask_pii
from app.engine.protection import protected
from app.engine.review import review_run
from app.engine.run_input import effective_gate, raised_by_floor
from app.engine.runtime_choice import CLASSIC, fallen_back, runtime_of, runtime_problem
from app.evals import session as evals
from app.export.js import UNDEFINED, num_str, slice16, stringify, text, trim, truthy
from app.export.prompt import build_system_prompt, normalise_inputs
from app.llm import transport
from app.llm.access import engine_access
from app.llm.metering import LimitError, Meter, assert_within_limits, record_usage
from app.llm.step import model_step
from app.notify import approver_emails, notify
from app.observability import otel
from app.repositories.platform import controls
from app.repositories.skills import skills_for, spec_skill_ids
from app.sandbox.js import len16, rx
from app.security import masking, untrusted, worker_keys
from app.security.limits import check_rate_limit
from app.tools.call_class import call_class
from app.tools.registry import model_tools, tool_by_id
from app.tools.scope import with_own_tools

log = logging.getLogger(__name__)
events = structlog.get_logger(__name__)

# How long a worker may hold a run before another may take it over.
LEASE = "5 minutes"
HEARTBEAT_SECONDS = 45
# A run handed back when its worker is stopped (a deploy, a scale-in: hand_back_all) may be
# taken over this long after, not a whole lease later: long enough for a request already on
# its way to an outside system to land before anyone looks for what it did.
HAND_BACK_SECONDS = 30


class LeaseLost(BaseException):  # noqa: N818 - not an error: the run is someone else's now
    """This worker no longer holds the run: it stalled past its lease (a paused instance, a long
    blocking call) and another worker took the run over (runs.lease_owner, migration 0012). The
    worker stops where it is and leaves the run to its new holder. A BaseException, so no handler
    of a tool's or model's errors records it as the run failing."""


class RunCancelled(BaseException):  # noqa: N818 - not an error: someone asked the run to stop
    """Someone cancelled the run (runs.cancel_requested_at, ADR-005 §2.7). Seen at a step
    boundary (before each model call and each tool call); the worker ends the run cancelled. A
    BaseException, as LeaseLost, so no handler of a tool's errors records it as a failure."""


# A run an evaluation started, met without that evaluation (its process stopped).
EVAL_ONLY = "This run belongs to an evaluation that is no longer running. Run the evaluation again."
# A run that has not ended: what Cancel applies to.
OPEN = ("running", "awaiting_approval", "awaiting_outcome_check")
CANCELLED = "Cancelled. Anything the run had already carried out was not undone."

# What the engine reads of a run.
RUN_COLUMNS = """id::text as id, org_id::text as org_id, agent_id::text as agent_id, spec, status, state, input,
  started_by::text as started_by, chat_id::text as chat_id, dry_run, resumable,
  eval_result_id::text as eval_result_id,
  cancel_requested_at is not null as cancel_requested"""

# Runs started in this process and still being worked on, so they are not lost to
# garbage collection before they finish.
_running: set[asyncio.Task[Any]] = set()
# The runs this process is working on that recovery can carry on elsewhere (runs.resumable),
# and the task working on each: handed back when the process is stopped (hand_back_all).
_held: dict[str, asyncio.Task[Any]] = {}


FIGURES_RULE = (
    "\n- Every figure you state (amounts, totals, percentages), in the result, in files you write and in your "
    "answer, must be one your queries or documents returned in this run. Never type a figure in or work it out by "
    "hand: query it (a total with select sum(...)). Figures that no query returned are refused."
)


_ASKS_FOR_DASHBOARD = re.compile(r"\b(dashboard|charts?|graphs?|visuali[sz]e)\b", re.I)


def result_view(spec: dict[str, Any], message: str) -> str:
    """How a run's result is shown first: the full dashboard when the agent's output is a
    dashboard or the user asked for one in their own words; otherwise a summary card,
    beside the files the run wrote (the default since Phase 0)."""
    raw = spec.get("output")
    output: dict[str, Any] = raw if isinstance(raw, dict) else {}
    dashboard = contract_of(spec).type == "dashboard" or bool(
        re.search(r"dashboard", text(output.get("format") or ""), re.I)
    )
    return "dashboard" if dashboard or _ASKS_FOR_DASHBOARD.search(message) else "summary"


BUDGET_WARNING_STEPS = 3
BUDGET_SPENT = (
    "Your steps are used up and no tools are left. Give your final answer now, in one or two sentences: what you "
    "found and did, and what you could not finish."
)
# Written by the platform when an agent at its budget gives no answer but made files or a result.
NO_FINAL_ANSWER = (
    "This run used its whole step budget before the agent gave a final answer. The files and results it produced "
    "are shown with the run; check them before relying on them."
)


def budget_warning(spec: dict[str, Any], left: int) -> str:
    """What an agent is told when its step budget is nearly spent: finish, with what the
    spec says it delivers, rather than start anything new."""
    granted = {t.get("id") for t in spec.get("tools") or [] if isinstance(t, dict)}
    output = spec.get("output") if isinstance(spec.get("output"), dict) else {}
    deliverable = text(output.get("format") or "") if output else ""
    files = " Write the files your procedure requires now (write_file)." if "write_file" in granted else ""
    return (
        f"You have {left} steps left before this run is stopped. Use them to finish: do not start new checks."
        f"{files} Then give your final answer"
        f"{f' ({deliverable})' if deliverable else ''}, and say in it what you could not check."
    )


def _append_note(messages: list[dict[str, Any]], note: str) -> None:
    """Adds a note to the message the model reads next (a tool result's message, or the
    user's), keeping the turns alternating."""
    last = messages[-1]
    if last.get("role") != "user":
        messages.append({"role": "user", "content": note})
    elif isinstance(last.get("content"), list):
        last["content"] = [*last["content"], {"type": "text", "text": note}]
    else:
        last["content"] = f"{text(last.get('content'))}\n\n{note}"


def engine_of(spec: Any) -> str:
    """The provider an agent runs on: its own choice, else Gemini."""
    p = spec.get("provider") if isinstance(spec, dict) else None
    return p if isinstance(p, str) and p in PROVIDER_LABEL else DEFAULT_PROVIDER


def _guardrails(spec: dict[str, Any]) -> dict[str, Any]:
    g = spec.get("guardrails")
    return g if isinstance(g, dict) else {}


def _max_steps(spec: dict[str, Any]) -> float:
    n = _guardrails(spec).get("maxSteps")
    return n if isinstance(n, (int, float)) and not isinstance(n, bool) else math.nan


def apply_dlp(content: str, spec: dict[str, Any]) -> str:
    """The text with what the agent masks, and what its workspace masks in every run, hidden."""
    if not content:
        return content
    if truthy(_guardrails(spec).get("dlpEnabled")):
        content = mask_pii(content, dlp_options(_guardrails(spec)))["text"]
    return masking.mask(content, masking.kinds_of(spec))


_STARTS_WORK = (
    r"^(i understand\.?\s*)?(now,?\s*)?(i will now|i'll now|now i will|i will proceed|let me now|i am now going to)\b"
)
_TRAILS_OFF = (
    r"\b(now|next|first|then)?,?\s*(i will|i'll|let me|i am going to|i'm going to|i need to)\b[^.!?]*[.!?:]?\s*$"
)


def announces_work(t_in: str) -> bool:
    """True when a reply with no action only says what the model is about to do
    ("Now I will compare the invoices…") rather than delivering the result. Judged on
    the end of the reply, where a deliverable concludes and an announcement trails
    off into the next step."""
    t = trim(t_in)
    if not t:
        return True
    # "I will now proceed…" followed by pages of working is still not the result.
    if rx(_STARTS_WORK, "i").search(slice16(t, 200)):
        return True
    if len16(t) > 2500:
        return False
    tail = _tail16(t, 400).lower()
    return bool(rx(r"[:…]$").search(t) or rx(_TRAILS_OFF).search(tail))


def _tail16(s: str, n: int) -> str:
    """s.slice(-n), counted in UTF-16 code units."""
    units = s.encode("utf-16-le")
    return units[-2 * n :].decode("utf-16-le", errors="surrogatepass") if len(units) > 2 * n else s


_STOPPED = r"\b(?:completed|finished|done with|done)\s+(?:procedure\s+)?step\s+(\d+)\b"
_STEP_DONE = r"\bstep\s+(\d+)\s+(?:is\s+)?(?:complete|completed|done)\b"


def stopped_at_step(t: str, total_steps: int) -> int | None:
    """The step a progress report says it has reached ("I have completed Step 4…"),
    when that is short of the last step of the procedure; otherwise None."""
    head = slice16(t, 600)
    m = rx(_STOPPED, "i").search(head) or rx(_STEP_DONE, "i").search(head)
    if not m:
        return None
    n = int(m.group(1))
    return n if 1 <= n < total_steps else None


def unused_actions(spec: dict[str, Any], messages: list[dict[str, Any]]) -> list[str]:
    """The agent's granted actions that produce or change something (anything above
    low risk, and writing a file) that it has not called once in this run."""
    used: set[Any] = set()
    for m in messages:
        if m.get("role") == "assistant" and isinstance(m.get("content"), list):
            for b in m["content"]:
                if b.get("type") == "tool_use":
                    used.add(b.get("name"))
    missing = []
    for t in spec.get("tools") or []:
        d = tool_by_id(t.get("id") if isinstance(t, dict) else None)
        if d and (d.risk != "low" or d.id == "write_file") and d.id not in used:
            missing.append(d.label)
    # Every agent is given present_result; a run that never shows its result leaves
    # the user with prose only.
    if "present_result" not in used:
        missing.append("Present the result (present_result)")
    return missing


def safe_trim_tool_output(out: Any, max_chars: int = 20000) -> str:
    """What a tool's answer looks like to the model: whole, or cut down to fit."""
    if out is None or out is UNDEFINED:
        return "null"
    if isinstance(out, str):
        if len16(out) <= max_chars:
            return out
        return slice16(out, max_chars) + f"\n...[truncated, {len16(out)} chars total]"
    if isinstance(out, list) and len(out) > 50:
        return stringify(
            {"items": out[:50], "_meta": f"Truncated array: showing first 50 of {len(out)} items"},
            indent=2,
        )
    serialized = stringify(out, indent=2)
    if len16(serialized) <= max_chars:
        return serialized
    return stringify(
        {
            "preview": slice16(stringify(out), max_chars),
            "_meta": f"Truncated large object output ({len16(serialized)} chars total)",
        }
    )


def told_of(spec: dict[str, Any], approved: bool = False, tool: Any = None) -> Callable[[Any], str]:
    """What the model is told of an action's output: trimmed to size and masked; an approved
    action's output whole (up to 60,000 characters), and masked too when the agent masks
    personal data. With `tool`, marked as data when that action brings text in from outside
    (app/security/untrusted.py). The same on both runtimes."""
    mark = tool is not None and tool not in untrusted.UNMARKED and untrusted.marks(spec)

    def told(out: Any) -> str:
        said = apply_dlp(slice16(stringify(out), 60000) if approved else safe_trim_tool_output(out), spec)
        return untrusted.wrap(tool, said) if mark else said

    return told


def told_error(spec: dict[str, Any], tool: Any, msg: str) -> str:
    """What the model is told of an action's failure: the platform's own words, unless they carry
    something from outside (a page's error message) that reads like instructions."""
    msg = apply_dlp(msg, spec)
    flagged = tool not in untrusted.UNMARKED and untrusted.marks(spec) and untrusted.signals(tool, msg)
    return untrusted.wrap(tool, msg) if flagged else msg


def _json_or_null(v: Any) -> str | None:
    """s.x ? JSON.stringify(s.x) : null"""
    return stringify(v) if truthy(v) else None


async def add_step(deps: Deps, run_id: str, **s: Any) -> None:
    """Records a step at the next index, without what the workspace masks in every run: people
    read these. (An approval's step too; the approval itself keeps the exact payload.)"""
    run = await deps.one("select spec -> 'protection' as protection from runs where id = cast(:r as uuid)", r=run_id)
    kinds = masking.kinds_of(run)
    for part in ("input", "output") if kinds else ():
        if part in s:
            s[part] = masking.mask_values(s[part], kinds)
    await deps.q(
        """insert into run_steps (run_id, idx, kind, tool, title, input, output, status, duration_ms, flags)
           values (cast(:r as uuid), (select coalesce(max(idx), -1) + 1 from run_steps where run_id = cast(:r as uuid)),
                   :kind, :tool, :title, cast(:input as jsonb), cast(:output as jsonb), :status, :ms,
                   cast(:flags as jsonb))""",
        r=run_id,
        kind=s["kind"],
        tool=s.get("tool"),
        title=s.get("title") or "",
        input=_json_or_null(s.get("input")),
        output=_json_or_null(s.get("output")),
        status=s.get("status") or "ok",
        ms=int(s.get("duration_ms") or 0),
        # What was noticed in the text it brought in (app/security/untrusted.py), if anything.
        flags=_json_or_null(s.get("flags") or None),
    )


async def _save_state(deps: Deps, run_id: str, state: dict[str, Any], owner: str | None = None) -> None:
    """Saves the run's state; with `owner`, only while that worker still holds the run."""
    if owner is None:
        await deps.q(
            "update runs set state = cast(:s as jsonb) where id = cast(:r as uuid)", r=run_id, s=stringify(state)
        )
        return
    saved = await deps.one(
        """update runs set state = cast(:s as jsonb)
            where id = cast(:r as uuid) and lease_owner = cast(:o as uuid) returning 1 as saved""",
        r=run_id,
        s=stringify(state),
        o=owner,
    )
    if not saved:
        raise LeaseLost(run_id)


async def _hold(deps: Deps, run_id: str, owner: str) -> None:
    """Renews the lease before the next step, if this worker still holds the run. A step
    boundary: a run someone cancelled stops here (RunCancelled)."""
    held = await deps.one(
        """update runs set locked_at = now()
            where id = cast(:r as uuid) and lease_owner = cast(:o as uuid)
            returning cancel_requested_at is not null as cancelled""",
        r=run_id,
        o=owner,
    )
    if not held:
        raise LeaseLost(run_id)
    if held["cancelled"]:
        raise RunCancelled(run_id)


async def cancel_requested(deps: Deps, run_id: str) -> bool:
    """Whether someone has asked the run to stop (for runtimes that hold no lease: swarm.py)."""
    r = await deps.one("select cancel_requested_at is not null as c from runs where id = cast(:r as uuid)", r=run_id)
    return bool(r and r["c"])


async def finish_cancelled(
    deps: Deps,
    run_id: str,
    usage: dict[str, Any],
    *,
    from_status: tuple[str, ...] = ("running",),
    unheld: bool = False,
    message: str = CANCELLED,
) -> bool:
    """Ends a run cancelled (ADR-005 §2.7), once: only from `from_status`, and with `unheld`
    only while no worker holds it. Its pending approvals and outcome checks are withdrawn
    (rejected, "cancelled"), the runs it started that are still open are cancelled with it, and
    nothing it already did is undone. True when this call ended it."""
    held = f"and (locked_at is null or locked_at < now() - interval '{LEASE}')" if unheld else ""
    row = await deps.one(
        f"""update runs set status = 'cancelled', error = :e, ended_at = now(), locked_at = null,
                  lease_owner = null, cancel_requested_at = coalesce(cancel_requested_at, now()),
                  model = coalesce(:model, model),
                  input_tokens = input_tokens + :i, output_tokens = output_tokens + :o,
                  cache_read_tokens = cache_read_tokens + :cr, cache_write_tokens = cache_write_tokens + :cw,
                  cost_usd = cost_usd + cast(:cost as numeric)
            where id = cast(:r as uuid) and status = any(:f) {held}
            returning org_id::text as org_id""",
        r=run_id,
        f=list(from_status),
        e=message,
        model=usage.get("model") or None,
        i=usage["in"],
        o=usage["out"],
        cr=usage["cache_read"],
        cw=usage["cache_write"],
        cost=num_str(
            0.0
            if usage.get("replayed")
            else cost_of(usage.get("model") or "", usage["in"], usage["out"], usage["cache_read"], usage["cache_write"])
        ),
    )
    if not row:
        return False
    from app.engine.outcome_checks import write_as_python

    # Outcome checks are written only by this app (migration 0008), so the withdrawal says so.
    withdrawn = await write_as_python(
        deps,
        """update approvals set status = 'rejected', comment = 'cancelled', decided_at = now()
            where run_id = cast(:r as uuid) and status = 'pending' returning id""",
        r=run_id,
    )
    await deps.q(
        "update run_steps set status = 'rejected' where run_id = cast(:r as uuid) and status = 'pending'", r=run_id
    )
    await add_step(deps, run_id, kind="output", title="Run cancelled", output={"text": message})
    await deps.audit(row["org_id"], {"name": "agent"}, "Run cancelled", "run", run_id, {"withdrawn": len(withdrawn)})
    await _cancel_children(deps, run_id)
    await _ended(deps, run_id)
    return True


async def _say_ended(deps: Deps, run_id: str) -> None:
    """One log line for each run that ends, and its span (app/observability/otel.py): how it went,
    never what it was about."""
    try:
        r = await deps.one(
            """select id::text, org_id::text, agent_id::text, version, coalesce(spec->>'runtime', 'classic') as runtime,
                      chat_id::text, parent_run_id::text, trigger, status, coalesce(dry_run, false) as dry_run,
                      recovery_attempts, cost_usd, started_at, ended_at
                 from runs where id = cast(:r as uuid)""",
            r=run_id,
        )
        if r is None or r["ended_at"] is None:
            return
        events.info(
            "run.ended",
            run_id=run_id,
            org_id=r["org_id"],
            agent_id=r["agent_id"],
            runtime=r["runtime"],
            status=r["status"],
            trigger=r["trigger"],
            seconds=round((r["ended_at"] - r["started_at"]).total_seconds(), 1),
            cost_usd=float(r["cost_usd"] or 0),
            takeovers=r["recovery_attempts"],
        )
        if otel.enabled():
            waits = await deps.q(
                """select kind, tool, status, created_at, decided_at from approvals
                    where run_id = cast(:r as uuid) and decided_at is not null order by created_at""",
                r=run_id,
            )
            otel.ended(r, waits)
    except Exception:  # noqa: BLE001 - the run has ended, whether or not this could be said
        events.warning("run.end_not_logged", run_id=run_id)


async def _ended(deps: Deps, run_id: str) -> None:
    """A run has ended: its trace is completed, and one that waited for it goes on. Should this
    fail, recovery does it."""
    from app.engine.delegation import carry_on_parent

    await _say_ended(deps, run_id)
    try:
        await carry_on_parent(deps, run_id)
    except Exception:  # noqa: BLE001 - this run has ended, whatever becomes of the other
        log.exception("run.parent_not_carried_on child=%s", run_id)


async def _cancel_children(deps: Deps, run_id: str) -> None:
    for c in await deps.q(
        "select id::text as id from runs where parent_run_id = cast(:r as uuid) and status = any(:s)",
        r=run_id,
        s=list(OPEN),
    ):
        await request_cancel(deps, c["id"])


async def request_cancel(deps: Deps, run_id: str) -> str | None:
    """Asks a run to stop. A run waiting for a person, or one no worker holds, ends cancelled
    now; one a worker is on stops at its next step boundary (before its next model or tool
    call), and the runs it started are asked too. The run's status after, or None when it had
    already ended."""
    row = await deps.one(
        f"""update runs set cancel_requested_at = coalesce(cancel_requested_at, now())
             where id = cast(:r as uuid) and status = any(:s)
            returning status, (locked_at is not null and locked_at >= now() - interval '{LEASE}') as held""",
        r=run_id,
        s=list(OPEN),
    )
    if not row:
        return None
    if row["status"] != "running":
        await finish_cancelled(deps, run_id, NO_USAGE, from_status=(row["status"],))
    elif not row["held"]:
        await finish_cancelled(deps, run_id, NO_USAGE, unheld=True)
    else:
        # Its worker ends it at the next boundary; a child it is waiting on is asked now, so the
        # parent is not left waiting for a child that carries on.
        await _cancel_children(deps, run_id)
    now = await deps.one("select status from runs where id = cast(:r as uuid)", r=run_id)
    return now["status"] if now else None


async def _hand_back(deps: Deps, run_id: str, owner: str) -> None:
    """Gives up a run this worker was stopped in the middle of, so recovery takes it over
    HAND_BACK_SECONDS from now rather than a whole lease later. Not a takeover that failed:
    the recovery attempt that takes it over is not counted."""
    await deps.q(
        f"""update runs set locked_at = now() - interval '{LEASE}' + interval '1 second' * :s,
                  lease_owner = null, recovery_attempts = recovery_attempts - 1
            where id = cast(:r as uuid) and status = 'running' and resumable
              and lease_owner = cast(:o as uuid)""",
        r=run_id,
        o=owner,
        s=HAND_BACK_SECONDS,
    )


async def hand_back_all(seconds: float = 5) -> int:
    """When the process is being stopped: stops its work on every run recovery can carry on
    (each hands itself back as it stops, in advance()), and waits up to `timeout` seconds for
    them. Runs recovery cannot carry on are left alone, as before. How many were stopped."""
    # `seconds`: the app has about ten in all after Cloud Run's stop signal.
    tasks = set(_held.values())
    for t in tasks:
        t.cancel()
    if tasks:
        await asyncio.wait(tasks, timeout=seconds)
    return len(tasks)


def _ms(t0: float) -> int:
    return int((time.monotonic() - t0) * 1000)


# ── the action log (Phase 1b, ADR-006; on with ACTION_LOG_ENABLED) ─────────────────────

ALREADY_DONE = "already carried out"
# What the model is told of a call a person confirmed happened, when no answer was recorded.
CONFIRMED_DONE = "This action was carried out (confirmed by a person); its answer was not recorded."


class _Recorded(Exception):
    """A call's failure as the action log recorded it."""


def _runner(d: Any, args: Any, ctx: ToolContext) -> Callable[[str], Awaitable[Any]]:
    """Carries out a logged call with its action key at hand (ctx.extra["action_key"]): a tool
    that finds its own earlier effect by the key (lookup_internal) is safe to repeat."""

    async def run(key: str) -> Any:
        ctx.extra["action_key"] = key
        try:
            return await d.run(args, ctx)
        finally:
            ctx.extra.pop("action_key", None)

    return run


def answered_calls(state: dict[str, Any]) -> set[Any]:
    """The calls a run's model has already been given an answer to: in its conversation, and
    in the answers held while it waited for a person (`partial`)."""
    answered = {r.get("tool_use_id") for r in state.get("partial") or [] if isinstance(r, dict)}
    for m in state.get("messages") or []:
        content = m.get("content") if isinstance(m, dict) and m.get("role") == "user" else None
        if isinstance(content, list):
            answered |= {
                b.get("tool_use_id") for b in content if isinstance(b, dict) and b.get("type") == "tool_result"
            }
    return answered


def _calls_of(message: Any) -> list[dict[str, Any]]:
    content = message.get("content") if isinstance(message, dict) else None
    return (
        [b for b in content if isinstance(b, dict) and b.get("type") == "tool_use"] if isinstance(content, list) else []
    )


def _open_turn(state: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]] | None:
    """The tool turn a run stopped partway through: the calls of the model's last reply,
    and the answers already given to them. None when the run is between turns."""
    turn = state.get("turn")
    messages = state.get("messages") or []
    if not isinstance(turn, dict) or not messages:
        return None
    last = messages[-1]
    uses = _calls_of(last) if isinstance(last, dict) and last.get("role") == "assistant" else []
    return (uses, list(turn.get("results") or [])) if uses else None


def _with_impact(payload: Any, impact: Any) -> Any:
    if not isinstance(payload, dict) or not isinstance(impact, dict) or "count" not in impact:
        return payload
    return {**payload, "count": impact["count"]}


async def _approval_for(deps: Deps, run_id: str, call_id: Any) -> dict[str, Any] | None:
    return await deps.one(
        """select tool, tool_use_id, payload, status, comment, impact, decided_by::text as decided_by from approvals
            where run_id = cast(:r as uuid) and tool_use_id = :u and kind = 'action'
            order by created_at desc limit 1""",
        r=run_id,
        u=call_id,
    )


async def _still_held(deps: Deps, run_id: str, owner: str | None) -> None:
    """LeaseLost unless this worker still holds the running run. No owner: not fenced."""
    if owner is None:
        return
    held = await deps.one(
        """select 1 as held from runs
            where id = cast(:r as uuid) and status = 'running' and lease_owner = cast(:o as uuid)""",
        r=run_id,
        o=owner,
    )
    if not held:
        raise LeaseLost(run_id)


async def _stop_uncertain(
    deps: Deps, run_id: str, tool: str, message: str, usage: dict[str, Any], owner: str | None = None
) -> None:
    """Ends a run whose call may or may not have happened and cannot safely be repeated: it
    is not run again, and the run does not carry on as if it had, or had not, happened. Only
    by the run's holder: a worker that lost the run writes nothing (LeaseLost)."""
    await _still_held(deps, run_id, owner)
    d = tool_by_id(tool)
    await add_step(
        deps,
        run_id,
        kind="tool",
        tool=tool,
        title=f"{d.label if d else tool} — outcome unknown",
        output={"error": message},
        status="error",
    )
    await finish(deps, run_id, "failed", None, message, usage, owner=owner)


async def _put_down(deps: Deps, run_id: str, usage: dict[str, Any]) -> None:
    """Releases a run that cannot go on yet (NotYet) without ending it: still running, its
    lease given up, its usage so far kept. Recovery takes it over on a later pass. Not a
    takeover that failed, so it does not count towards the recovery attempts."""
    await deps.q(
        """update runs set locked_at = null, recovery_attempts = greatest(recovery_attempts - 1, 0),
                  model = coalesce(:model, model),
                  input_tokens = input_tokens + :i, output_tokens = output_tokens + :o,
                  cache_read_tokens = cache_read_tokens + :cr, cache_write_tokens = cache_write_tokens + :cw,
                  cost_usd = cost_usd + cast(:cost as numeric)
            where id = cast(:r as uuid) and status = 'running'""",
        r=run_id,
        model=usage.get("model") or None,
        i=usage["in"],
        o=usage["out"],
        cr=usage["cache_read"],
        cw=usage["cache_write"],
        cost=num_str(
            0.0
            if usage.get("replayed")
            else cost_of(usage.get("model") or "", usage["in"], usage["out"], usage["cache_read"], usage["cache_write"])
        ),
    )


async def _on_uncertain(
    deps: Deps,
    run: dict[str, Any],
    tool: str,
    call_id: Any,
    args: Any,
    e: ActionUncertain,
    usage: dict[str, Any],
    approval: dict[str, Any] | None = None,
    owner: str | None = None,
) -> None:
    """A call that may already have happened and cannot safely be repeated. With outcome
    checks on, a person is asked whether it happened and the run waits; otherwise the run
    fails closed (Decision 2). Either way it is not repeated.

    Fenced by the run's lease (`owner`): a worker that lost the run neither asks nor pauses
    it (LeaseLost). One that loses it between asking and pausing leaves the question pending,
    and the run's new holder, stopped by the same call, finds it and asks nobody twice
    (raise_check)."""
    if not deps.settings.outcome_checks_enabled:
        await _stop_uncertain(deps, run["id"], tool, str(e), usage, owner)
        return
    from app.engine.outcome_checks import raise_check

    await _still_held(deps, run["id"], owner)

    await raise_check(
        deps,
        run_id=run["id"],
        org_id=run["org_id"],
        agent_name=text((run.get("spec") or {}).get("name")),
        tool_id=tool,
        call_id=text(call_id),
        args=args,
        uncertain=e,
        approval=approval,
    )
    # The turn it stopped in is already saved; the run's usage so far is kept with the pause.
    paused = await deps.one(
        """update runs set status = 'awaiting_outcome_check', locked_at = null,
                  model = coalesce(:model, model),
                  input_tokens = input_tokens + :i, output_tokens = output_tokens + :o,
                  cache_read_tokens = cache_read_tokens + :cr, cache_write_tokens = cache_write_tokens + :cw,
                  cost_usd = cost_usd + cast(:cost as numeric)
            where id = cast(:r as uuid) and status = 'running'
              and (cast(:owner as uuid) is null or lease_owner = cast(:owner as uuid))
        returning cancel_requested_at is not null as cancelled""",
        r=run["id"],
        owner=owner,
        model=usage.get("model") or None,
        i=usage["in"],
        o=usage["out"],
        cr=usage["cache_read"],
        cw=usage["cache_write"],
        cost=num_str(
            0.0
            if usage.get("replayed")
            else cost_of(usage.get("model") or "", usage["in"], usage["out"], usage["cache_read"], usage["cache_write"])
        ),
    )
    if not paused:
        raise LeaseLost(run["id"])
    # Cancelled while the call was being made: the check is withdrawn as the run ends.
    if paused["cancelled"]:
        await finish_cancelled(deps, run["id"], NO_USAGE, from_status=("awaiting_outcome_check",))


async def _carry_out_decided(
    deps: Deps,
    ctx: ToolContext,
    spec: dict[str, Any],
    run_id: str,
    a: dict[str, Any],
    results: list[dict[str, Any]],
    *,
    log_actions: bool,
) -> None:
    """Answers a held call a person has decided: rejected, the model is told so; approved, it is
    carried out, through the action log when that is on. Raises ActionUncertain."""
    d = tool_by_id(a["tool"])
    label = d.label if d else None
    if a["status"] == "rejected":
        results.append(
            {
                "type": "tool_result",
                "tool_use_id": a["tool_use_id"],
                "is_error": True,
                "content": f"A reviewer rejected this action. Reason: {a['comment'] or 'not given'}. Do not retry "
                "it. Continue with the rest of the procedure and note in your deliverable that this step was "
                "not carried out.",
            }
        )
        await add_step(
            deps,
            run_id,
            kind="approval",
            tool=a["tool"],
            title=f"{label or a['tool']} — rejected",
            input=a["payload"],
            output={"comment": a["comment"]},
            status="rejected",
        )
        return
    ts = time.monotonic()
    try:
        if d is None:
            raise TypeError("Cannot read properties of undefined (reading 'run')")
        # An approved change must change exactly what was approved (app/tools/impact.py).
        ctx.extra["approved_impact"] = a["impact"]
        from_log = False
        try:
            if log_actions and is_logged(a["tool"], a["payload"]):
                done = await perform(
                    deps,
                    run_id=run_id,
                    org_id=ctx.org_id,
                    tool_id=a["tool"],
                    label=d.label,
                    call_id=text(a["tool_use_id"]),
                    args=a["payload"],
                    execute=_runner(d, a["payload"], ctx),
                    told_of=told_of(spec, approved=True, tool=a["tool"]),
                    redact=lambda s: apply_dlp(s, spec),
                    # What a person approved names the records it changes.
                    hint_args=_with_impact(a["payload"], a["impact"]),
                    klass=call_class(a["tool"], a["payload"], ctx),
                )
                if done.error is not None:
                    raise _Recorded(done.error)
                out, content, from_log = done.result, done.told or CONFIRMED_DONE, done.from_log
            else:
                out = await d.run(a["payload"], ctx)
                content = told_of(spec, approved=True, tool=a["tool"])(out)
        finally:
            ctx.extra.pop("approved_impact", None)
        results.append({"type": "tool_result", "tool_use_id": a["tool_use_id"], "content": content})
        await add_step(
            deps,
            run_id,
            kind="tool",
            tool=a["tool"],
            title=f"{label} — {ALREADY_DONE}" if from_log else f"{label} — approved and executed",
            input=a["payload"],
            output={"recorded": content} if from_log else out,
            flags=untrusted.signals(a["tool"], content),
            duration_ms=_ms(ts),
        )
    except (ActionUncertain, NotYet):
        raise
    except Exception as e:  # noqa: BLE001
        msg = message_of(e)
        results.append(
            {
                "type": "tool_result",
                "tool_use_id": a["tool_use_id"],
                "is_error": True,
                "content": told_error(spec, a["tool"], msg),
            }
        )
        await add_step(
            deps,
            run_id,
            kind="tool",
            tool=a["tool"],
            title=f"{label if label else 'undefined'} — failed",
            input=a["payload"],
            output={"error": msg},
            status="error",
            flags=untrusted.signals(a["tool"], msg),
        )


# ── starting ─────────────────────────────────────────────────────────────────────


class RunRefused(Exception):
    """A run that may not start (its rate limit, a suspended workspace): nothing was recorded."""


@tenancy.starting_a_run
async def start_run(
    deps: Deps,
    *,
    org_id: str,
    agent_id: str,
    spec: dict[str, Any],
    version: int | None,
    input: str,
    user: dict[str, Any],
    trigger: str | None = None,
    dry_run: bool = False,
    inputs: dict[str, Any] | None = None,
    parent_run_id: str | None = None,
    wait_for_completion: bool = False,
    chat_id: str | None = None,
    message: str | None = None,
    follow_up: bool = False,
    api_key_id: str | None = None,
    rate_counted: bool = False,
    parent_action_key: str | None = None,
) -> str:
    """Records a run and starts it. `rate_counted`: the caller has already counted this
    run against the agent's rate limit (the public API does), so it is not counted twice.
    Started inside an evaluation (app/evals/), the run and every run it starts are marked as
    the evaluation's, are not counted against the agent's rate limit, and are never carried
    on by recovery."""
    evaluation = evals.current()
    async with deps.session() as s:
        platform = await controls(s, org_id)
    if platform.suspended:
        raise RunRefused(platform.why_suspended)
    spec = fallen_back(spec, deps.settings.adk_runtime_enabled)
    spec = worker_keys.seal(await protected(deps, org_id, spec), deps.settings.secrets, org_id)
    g = _guardrails(spec)
    limited = truthy(g.get("rateLimitRpm")) or truthy(g.get("rateLimitTpm"))
    if limited and not rate_counted and evaluation is None:
        check = await check_rate_limit(deps.sessionmaker, agent_id, g.get("rateLimitRpm"), g.get("rateLimitTpm"))
        if not check["allowed"]:
            over_tokens = check["remainingTpm"] == 0
            limit = f"{text(g['rateLimitTpm'])} tokens a minute" if over_tokens else f"{text(g['rateLimitRpm'])} RPM"
            raise RunRefused(f"Rate limit exceeded for agent ({limit}). Please retry in {check['retryAfterSeconds']}s.")
    effective = apply_dlp(input, spec)
    kinds = masking.kinds_of(spec)
    state: dict[str, Any] = {
        "messages": [{"role": "user", "content": effective or "Begin."}],
        "partial": [],
        "steps": 0,
    }
    # A follow-up is not held to the full procedure, so it skips the end-of-run check
    # for actions it never tried.
    if follow_up:
        state["checked"] = True
    row = await deps.one(
        """insert into runs (org_id, agent_id, version, spec, trigger, input, state, started_by, dry_run, inputs,
                             parent_run_id, chat_id, message, api_key_id, parent_action_key, resumable,
                             eval_result_id)
           values (cast(:org as uuid), cast(:agent as uuid), :version, cast(:spec as jsonb), :trigger, :input,
                   cast(:state as jsonb), cast(cast(:user as text) as uuid), :dry, cast(:inputs as jsonb),
                   cast(:parent as uuid), cast(:chat as uuid), :message, cast(:key as uuid), :action_key, :resumable,
                   cast(:eval as uuid))
           returning id::text""",
        org=org_id,
        agent=agent_id,
        version=version,
        spec=stringify(spec),
        trigger="rehearsal" if dry_run else trigger or "manual",
        input=effective,
        state=stringify(state),
        # Converted by the database, as node-postgres sends it: an empty id (an agent with no
        # owner, fired by the scheduler) fails with Postgres's own words, as in Next.js.
        user=user.get("id"),
        dry=bool(dry_run),
        inputs=stringify(masking.mask_values(inputs or {}, kinds)),
        parent=parent_run_id,
        chat=chat_id,
        message=masking.mask(message, kinds) if message else message,
        key=api_key_id,
        # The parent's call that started it (invoke_agent under the action log).
        action_key=parent_action_key,
        resumable=evaluation is None and resumable(deps, spec),
        eval=evaluation.result_id if evaluation else None,
    )
    assert row is not None
    run_id: str = row["id"]
    await deps.audit(
        org_id,
        user,
        "Started run",
        "run",
        run_id,
        {
            "agentId": agent_id,
            "input": effective,
            **({"parentRunId": parent_run_id} if parent_run_id else {}),
            **({"runtime": "Classic, because ADK is switched off"} if spec.get("runtimeFallback") else {}),
        },
    )
    if wait_for_completion:
        await advance(deps, run_id, user)
    else:
        dispatch(advance(deps, run_id, user), run_id)
    return run_id


async def is_follow_up(deps: Deps, run: dict[str, Any]) -> bool:
    """Whether a run is a later turn of a conversation: it answers the new request, where the first
    turn does the work."""
    if not run["chat_id"]:
        return False
    r = await deps.one(
        """select exists(select 1 from runs where chat_id = cast(:c as uuid) and id <> cast(:r as uuid)
                           and started_at < (select started_at from runs where id = cast(:r as uuid))) as f""",
        c=run["chat_id"],
        r=run["id"],
    )
    return bool(r and r["f"])


def resumable(deps: Deps, spec: dict[str, Any]) -> bool:
    """Whether a run started now can be carried on by automatic recovery (runs.resumable,
    app/engine/recovery.py): every call it makes is logged, so none is repeated. On either
    runtime (ADK carries on from its stored session, a team's too); not a team run on classic
    (swarm.py keeps no turn)."""
    swarm = spec.get("swarm")
    classic_team = runtime_of(spec) == CLASSIC and isinstance(swarm, dict) and truthy(swarm.get("enabled"))
    return deps.settings.action_log_enabled and not classic_team


def dispatch(work: Any, run_id: str) -> asyncio.Task[Any]:
    """Carries on with a run after the request that started it has been answered."""

    async def guarded() -> None:
        try:
            await work
        except Exception:  # noqa: BLE001 - logged; the run itself records what went wrong
            log.exception("run.advance_failed run=%s", run_id)

    task = asyncio.get_running_loop().create_task(guarded())
    _running.add(task)
    task.add_done_callback(_running.discard)
    return task


# ── the loop ─────────────────────────────────────────────────────────────────────


async def load_context(
    deps: Deps, org_id: str, user_id: str, spec: dict[str, Any], run_id: str, agent_id: str
) -> ToolContext:
    ids = [s.get("connectionId") for s in spec.get("sources") or [] if isinstance(s, dict)]
    rows = (
        await deps.q(
            """select id::text, name, kind, config, secret_enc from connections
                where org_id = cast(:o as uuid) and id = any(cast(:ids as uuid[]))""",
            o=org_id,
            ids=ids,
        )
        if ids
        else []
    )
    # Resolved at run time rather than snapshotted into the spec, so an edit to a skill
    # reaches every agent that holds it without republishing each one.
    async with deps.session() as s:
        skills = await skills_for(s, org_id, spec_skill_ids(spec))
    # The MCP tools it was given, as this person: ends the run here if one cannot be used.
    from app.tools.mcp_tools import grant

    await grant(deps, org_id, user_id, spec, {r["id"]: r for r in rows})
    pc = spec.get("providerConnectionId")
    return ToolContext(
        deps=deps,
        org_id=org_id,
        user_id=user_id,
        connections={r["id"]: r for r in rows},
        skills=skills,
        model=text(spec.get("model") or ""),
        engine=engine_of(spec),
        provider_connection_id=pc if isinstance(pc, str) and pc else None,
        run_id=run_id,
        agent_id=agent_id,
        # An agent that can query data states only figures its data produced: the
        # dashboard, files it writes and its final answer are checked (app/engine/figures.py).
        extra={
            "queries_data": queries_data(spec),
            "protection": spec.get("protection") or {},
            "json_output": contract_of(spec).type == "json",
        },
    )


def _usage(model: str, t: dict[str, int]) -> dict[str, Any]:
    return {"model": model, **t}


NO_USAGE: dict[str, Any] = {"model": "", "in": 0, "out": 0, "cache_read": 0, "cache_write": 0}


async def _heartbeat(
    deps: Deps,
    run_id: str,
    owner: str | None = None,
    lost: asyncio.Event | None = None,
    work: asyncio.Task[Any] | None = None,
) -> None:
    """Refreshes the lease while this worker is busy, so a long tool call is not mistaken for a
    dead worker. With `owner`: should another worker have taken the run over meanwhile (this one
    stalled past its lease), stops this worker's work on it at once (`lost` is set, `work`
    cancelled). Without (a run driven unclaimed): refreshes the lease of the running run."""
    while True:
        await asyncio.sleep(HEARTBEAT_SECONDS)
        if owner is None:
            with contextlib.suppress(Exception):
                await deps.q(
                    "update runs set locked_at = now() where id = cast(:r as uuid) and status = 'running'", r=run_id
                )
            continue
        try:
            if await deps.one(
                """update runs set locked_at = now()
                    where id = cast(:r as uuid) and status = 'running' and lease_owner = cast(:o as uuid)
                returning 1 as held""",
                r=run_id,
                o=owner,
            ):
                continue
            now = await deps.one(
                "select status, lease_owner::text as owner from runs where id = cast(:r as uuid)", r=run_id
            )
        except Exception:  # noqa: BLE001 - a database blip: try again at the next beat
            continue
        if now and now["owner"] != owner:
            # Claimed by another worker since (it may even have finished the run): stop.
            if lost is not None:
                lost.set()
            if work is not None:
                work.cancel()
        return  # the run moved on (this worker ended or paused it) or was lost


async def _refused_runtime(deps: Deps, run: dict[str, Any], user: dict[str, Any]) -> bool:
    """Fails a run whose spec asks for a runtime that may not run here (ADK while it is
    switched off, or an unknown one), with the reason and an audit entry. True if refused."""
    problem = runtime_problem(run["spec"] or {}, deps.settings.adk_runtime_enabled)
    if problem is None:
        return False
    await finish(deps, run["id"], "failed", None, problem, NO_USAGE)
    await deps.audit(
        run["org_id"], user, "Refused run on a disabled runtime", "run", run["id"], {"runtime": runtime_of(run["spec"])}
    )
    return True


@tenancy.driving_a_run
@otel.working_on_a_run
@with_own_tools
async def advance(deps: Deps, run_id: str, user: dict[str, Any], held_lease: bool | str = False) -> None:
    """Drives the plan–act–observe loop until the run completes or reaches an
    approval gate. `held_lease`: set by a caller that has already claimed the run
    (resume_after_approvals, recovery), as the lease owner token it wrote when it can."""
    transport.bind_run(run_id)  # record/replay (ADR-004): the run these model calls belong to
    # This worker's claim on the run (runs.lease_owner): checked before each step, each logged
    # action and each save, so a worker that lost the run to another stops.
    owner = held_lease if isinstance(held_lease, str) else str(uuid.uuid4())
    run = (
        await deps.one(
            f"""update runs set locked_at = now(), lease_owner = cast(:o as uuid)
                 where id = cast(:r as uuid) returning {RUN_COLUMNS}""",
            r=run_id,
            o=owner,
        )
        if held_lease
        else await deps.one(
            f"""update runs set locked_at = now(), lease_owner = cast(:o as uuid)
                 where id = cast(:r as uuid) and status = 'running'
                   and (locked_at is null or locked_at < now() - interval '{LEASE}')
                returning {RUN_COLUMNS}""",
            r=run_id,
            o=owner,
        )
    )
    # No row: another worker holds it, or it is no longer running. Nothing to do.
    if not run or run["status"] != "running":
        return
    # Cancelled while nobody was working on it (a worker that stopped, a pause being resumed).
    if run["cancel_requested"]:
        await finish_cancelled(deps, run_id, NO_USAGE)
        return
    spec: dict[str, Any] = run["spec"] or {}
    org_id: str = run["org_id"]
    agent_id: str = run["agent_id"]

    # An evaluation's run goes only as far as its evaluation takes it: without its session,
    # nothing would keep its actions from being carried out (app/evals/session.py).
    evaluation = evals.current()
    if run["eval_result_id"] != (evaluation.result_id if evaluation else None):
        await finish(deps, run_id, "failed", None, EVAL_ONLY, NO_USAGE, announce=False)
        return

    # A team of agents works differently: see app/engine/swarm.py. One on ADK is ADK's to run
    # (app/adk/teams.py).
    swarm = spec.get("swarm") if runtime_of(spec) == CLASSIC else None
    workers = swarm.get("workers") if isinstance(swarm, dict) else None
    if isinstance(swarm, dict) and truthy(swarm.get("enabled")) and isinstance(workers, (list, str)) and workers:
        from app.engine.swarm import execute_swarm_run

        await execute_swarm_run(deps, run, user)
        return

    # An agent version that chose ADK runs there (docs/adr/ADR-002), only where ADK is
    # enabled (runtime_choice): turned off, no ADK run starts and none is carried on.
    # Imported only then, so classic runs never load ADK. It carries the run on from its
    # stored session (a new run, recovery, an answered outcome check) under this claim.
    if runtime_of(spec) != CLASSIC:
        if await _refused_runtime(deps, run, user):
            return
        from app.adk.runtime import execute

        await execute(deps, run, user, owner)
        return

    # Setup can fail too (no model key, an unreachable database). It fails the run
    # rather than escaping, or the run would be stranded on 'running' forever.
    engine = engine_of(spec)
    try:
        async with deps.session() as s:
            access = await engine_access(
                s, org_id, deps.keys, engine, spec.get("model"), spec.get("providerConnectionId")
            )
        model: str = access.model
        ctx = await load_context(deps, org_id, run["started_by"] or user["id"], spec, run_id, agent_id)
        connection_names = {c["id"]: c["name"] for c in ctx.connections.values()}
        follow_up = await is_follow_up(deps, run)
        asked = await deps.one("select message from runs where id = cast(:r as uuid)", r=run_id)
        view = result_view(spec, text((asked or {}).get("message") or ""))
        ctx.extra["result_view"] = view
        system = build_system_prompt(
            spec, connection_names, ctx.skills, present_result=True, follow_up=follow_up, view=view
        )
        if ctx.extra.get("queries_data"):
            system += FIGURES_RULE
        if untrusted.marks(spec):
            system += untrusted.RULE
        # What its runs must hand back (app/domain/output.py).
        contract = contract_of(spec)
        system += contract_instruction(contract)
    except Exception as e:  # noqa: BLE001
        await finish(deps, run_id, "failed", None, message_of(e), NO_USAGE)
        return

    # Granted by the runtime rather than the spec: load_skill when there is a skill
    # to load, and the document reader when the agent takes a file (it is told to read
    # the file, and can only do that with the reader).
    spec_tools = [t for t in spec.get("tools") or [] if isinstance(t, dict)]
    takes_file = any(i["type"] == "file" for i in normalise_inputs(spec.get("inputs")))
    granted = {t.get("id") for t in spec_tools}
    runtime_tools = [
        # Every agent can present its result as a dashboard with downloads.
        "present_result",
        *skill_tools(ctx.skills or []),
        *(["read_document"] if takes_file and "read_document" not in granted else []),
        # An agent that works on files alone queries them directly; one with a
        # database attaches the file to its database queries instead.
        *(["query_files"] if takes_file and "sql_query" not in granted else []),
    ]
    tools = model_tools(spec_tools, runtime_tools)
    offered = {t["name"] for t in tools}

    def spec_gate_of(tid: Any) -> Any:
        return next((t.get("gate") for t in spec_tools if t.get("id") == tid), None)

    def gate_of(tid: Any) -> Any:
        d = tool_by_id(tid)
        return effective_gate(
            d.risk if d else None, d.implicit if d else False, spec_gate_of(tid), tid in runtime_tools
        )

    state = run["state"] if isinstance(run["state"], dict) else {}
    # A run stopped partway through a turn the log saved carries on with it under the log, even
    # if the log has since been switched off: its calls are never repeated unlogged.
    open_turn = _open_turn(state)
    log_actions = deps.settings.action_log_enabled or open_turn is not None
    messages: list[dict[str, Any]] = list(state.get("messages") or [])
    steps: int = state.get("steps") or 0
    nudges: int = state.get("nudges") or 0
    checked = truthy(state.get("checked"))
    # The final answer's figures are checked once against the run's data; an answer
    # that still states figures no query returned is recorded for review.
    figures_checked = truthy(state.get("figuresChecked"))
    # Told once, three steps before the run would be stopped, to finish its deliverables.
    budget_warned = truthy(state.get("budgetWarned"))
    unknown_calls = 0
    # The same call failing the same way, in a row: a model that loops on it is told
    # to change course, and stopped if it does not.
    last_failure = ""
    same_failures = 0
    # Nothing is left to add at a pause or the end: each call was charged to the run as it was
    # metered (Meter.charge_run). Kept at zero for the shared pause and finish statements.
    tok = {"in": 0, "out": 0, "cache_read": 0, "cache_write": 0}
    max_steps = _max_steps(spec)
    total_steps = len(spec.get("steps") or [])

    def usage() -> dict[str, Any]:
        return _usage(model, tok)

    def snapshot(partial: list[Any] | None = None, turn: list[Any] | None = None) -> dict[str, Any]:
        return {
            "messages": messages,
            "partial": partial or [],
            # The answers given so far in a tool turn still being carried out (action log on).
            **({"turn": {"results": turn}} if turn is not None else {}),
            "steps": steps,
            "nudges": nudges,
            "checked": checked,
            "figuresChecked": figures_checked,
            "budgetWarned": budget_warned,
            **({"deliverableReminded": True} if state.get("deliverableReminded") else {}),
            **({"budgetExhausted": True} if state.get("budgetExhausted") else {}),
            **({"noFinalAnswer": True} if state.get("noFinalAnswer") else {}),
            **({"untracedFigures": state["untracedFigures"]} if state.get("untracedFigures") else {}),
        }

    async def tool_turn(tool_uses: list[dict[str, Any]], results: list[dict[str, Any]]) -> bool:
        """Carries out one model reply's calls and gives the model their answers. True when the
        run stopped here (ended, or paused for a person). `results`: the answers already given,
        when a run stopped partway through the turn is resumed."""
        nonlocal unknown_calls, last_failure, same_failures
        # With the action log on, a turn with a logged call is saved before each call, so a
        # resumed run carries on with these calls under the same ids instead of asking the
        # model again (Phase 1b Decision 4).
        opened = log_actions and any(is_logged(text(u.get("name")), u.get("input")) for u in tool_uses)
        answered = {r.get("tool_use_id") for r in results}
        paused = False
        for use in tool_uses:
            name = use.get("name")
            if use.get("id") in answered:  # answered before the run stopped
                continue
            # A step boundary: a run cancelled since the model asked for this call stops here.
            await _hold(deps, run_id, owner)
            if opened:
                # Saved before every call, with the answers so far (Phase 1b Decision 4).
                await _save_state(deps, run_id, owner=owner, state=snapshot(turn=results))
            d = tool_by_id(name)
            if d is None or name not in offered:
                # A made-up action is shown in the run and answered with the real list,
                # so the model can recover; one that keeps coming back ends the run.
                unknown_calls += 1
                await add_step(
                    deps,
                    run_id,
                    kind="tool",
                    tool=name,
                    title="Asked for an action that does not exist",
                    input=use.get("input"),
                    output={"error": f"No action called {text(name)}"},
                    status="error",
                )
                if unknown_calls >= 3:
                    await finish(
                        deps,
                        run_id,
                        "failed",
                        None,
                        f"The model kept asking for an action that does not exist ({text(name)}), so the run "
                        "was stopped. Run it again; if it repeats, choose a stronger model for this agent.",
                        usage(),
                    )
                    return True
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": use.get("id"),
                        "is_error": True,
                        "content": (
                            f"There is no action called {text(name)}. Use only these: "
                            f"{', '.join(t['name'] for t in tools)}. Each takes all of its arguments in one call "
                            "— present_result takes the title, kpis, charts, tables, findings and actions "
                            "together."
                        ),
                    }
                )
                continue

            # An evaluation decides what becomes of the call first: nothing that reaches outside
            # is carried out, and no person is asked (app/evals/session.py).
            if evaluation is not None:
                verdict = evaluation.handle(d, use.get("input"), gate_of(name) == "approval")
                if verdict.approval:
                    await add_step(deps, run_id, **verdict.approval)
                if verdict.answered:
                    said = verdict.text if verdict.error else told_of(spec, tool=name)(verdict.text)
                    if verdict.step:
                        await add_step(
                            deps,
                            run_id,
                            kind="tool",
                            tool=name,
                            input=use.get("input"),
                            flags=untrusted.signals(name, said),
                            **verdict.step,
                        )
                    results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": use.get("id"),
                            **({"is_error": True} if verdict.error else {}),
                            "content": said,
                        }
                    )
                    continue

            # A rehearsal never carries out a consequential action. The model is told
            # it was simulated, so it carries on and still produces a deliverable.
            if run["dry_run"] and gate_of(name) == "approval":
                await add_step(
                    deps,
                    run_id,
                    kind="tool",
                    tool=name,
                    title=f"{d.label} — not carried out (rehearsal)",
                    input=use.get("input"),
                    output={"rehearsal": True, "wouldHaveDone": use.get("input", UNDEFINED)},
                    status="skipped",
                )
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": use.get("id"),
                        "content": "This was a rehearsal, so the action was not carried out. Treat it as having "
                        "succeeded and continue with the rest of the procedure.",
                    }
                )
                continue

            if evaluation is None and gate_of(name) == "approval":
                held_for = await _approval_for(deps, run_id, use.get("id")) if log_actions else None
                if held_for is not None:
                    # Asked before the run stopped: that request stands, and nobody is asked twice.
                    if held_for["status"] == "pending":
                        paused = True
                        continue
                    try:
                        await _carry_out_decided(deps, ctx, spec, run_id, held_for, results, log_actions=True)
                    except ActionUncertain as e:
                        await _on_uncertain(
                            deps,
                            run,
                            text(name),
                            use.get("id"),
                            use.get("input"),
                            e,
                            usage(),
                            approval=held_for,
                            owner=owner,
                        )
                        return True
                    continue
                # Nobody is asked to approve what the platform would refuse to carry out.
                try:
                    found = await d.check(use.get("input"), ctx)
                except Exception as e:  # noqa: BLE001 - the model is told, and can fix it
                    msg = message_of(e)
                    results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": use.get("id"),
                            "is_error": True,
                            "content": f"{msg} Nothing was sent for approval. Fix it and ask again.",
                        }
                    )
                    await add_step(
                        deps,
                        run_id,
                        kind="tool",
                        tool=name,
                        title=f"{d.label} — refused before approval",
                        input=use.get("input"),
                        output={"error": msg},
                        status="error",
                    )
                    continue
                await deps.q(
                    """insert into approvals (run_id, org_id, tool, tool_use_id, payload, impact)
                       values (cast(:r as uuid), cast(:o as uuid), :t, :u, cast(:p as jsonb),
                               cast(:im as jsonb))""",
                    r=run_id,
                    o=org_id,
                    t=name,
                    u=use.get("id"),
                    p=stringify(use.get("input")) if "input" in use else None,
                    # What it would do, worked out by the platform: the approval card leads with it.
                    im=stringify(found) if isinstance(found, dict) else None,
                )
                await add_step(
                    deps,
                    run_id,
                    kind="approval",
                    tool=name,
                    title=f"{d.label} — waiting for approval",
                    input=use.get("input"),
                    status="pending",
                )
                await deps.audit(
                    org_id,
                    {"name": "agent"},
                    "Requested approval",
                    "approval",
                    run_id,
                    # The spec said "auto"; the approval floor made it wait.
                    {
                        "tool": name,
                        **({"enforcedByFloor": True} if raised_by_floor(d.risk, spec_gate_of(name)) else {}),
                    },  # noqa: E501
                )
                paused = True
                continue

            ts = time.monotonic()
            try:
                from_log = False
                if log_actions and is_logged(text(name), use.get("input")):
                    done = await perform(
                        deps,
                        run_id=run_id,
                        org_id=org_id,
                        tool_id=text(name),
                        label=d.label,
                        call_id=text(use.get("id")),
                        args=use.get("input"),
                        execute=_runner(d, use.get("input"), ctx),
                        told_of=told_of(spec, tool=name),
                        redact=lambda s: apply_dlp(s, spec),
                        klass=call_class(text(name), use.get("input"), ctx),
                    )
                    if done.error is not None:
                        raise _Recorded(done.error)
                    out, content, from_log = done.result, done.told or CONFIRMED_DONE, done.from_log
                else:
                    out = await d.run(use.get("input"), ctx)
                    content = told_of(spec, tool=name)(out)
                results.append({"type": "tool_result", "tool_use_id": use.get("id"), "content": content})
                await add_step(
                    deps,
                    run_id,
                    kind="tool",
                    tool=name,
                    title=f"{d.label} — {ALREADY_DONE}" if from_log else d.label,
                    input=use.get("input"),
                    output={"recorded": content} if from_log else out,
                    duration_ms=_ms(ts),
                    flags=untrusted.signals(name, content),
                )
            except ActionUncertain as e:
                # It may have happened, and cannot safely be repeated: a person is asked, or
                # the run stops (Decision 2).
                await _on_uncertain(deps, run, text(name), use.get("id"), use.get("input"), e, usage(), owner=owner)
                return True
            except NotYet:
                raise  # the run is put down where it is (advance), not told of a failure
            except Exception as e:  # noqa: BLE001 - the model is told, and can recover
                msg = message_of(e)
                signature = f"{name}\u0000{stringify(use.get('input'))}\u0000{msg}"
                same_failures = same_failures + 1 if signature == last_failure else 1
                last_failure = signature
                said = told_error(spec, name, msg)
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": use.get("id"),
                        "is_error": True,
                        "content": (
                            f"{said}\n\nThis is exactly the call that already failed {same_failures} times. Do "
                            "not send it again: write it differently (simplify it, or split the work into "
                            "smaller saved steps), or move on without it."
                            if same_failures >= 2
                            else said
                        ),
                    }
                )
                await add_step(
                    deps,
                    run_id,
                    kind="tool",
                    tool=name,
                    title=d.label,
                    input=use.get("input"),
                    output={"error": msg},
                    status="error",
                    duration_ms=_ms(ts),
                    flags=untrusted.signals(name, msg),
                )
                if same_failures >= 4:
                    await finish(
                        deps,
                        run_id,
                        "failed",
                        None,
                        f"The model kept sending the same failing request to {d.label} ({slice16(msg, 160)}), so "
                        "the run was stopped. Run it again; if it repeats, choose a stronger model for this agent.",
                        usage(),
                    )
                    return True

        if paused:
            # The run's usage so far is stored with the pause, all of it: the run resumes
            # in a new call that counts from zero, so what is not stored here is lost
            # (Phase 0: approval runs showed a third to two thirds of their cost).
            paused_row = await deps.one(
                """update runs set status = 'awaiting_approval', locked_at = null, state = cast(:s as jsonb),
                          model = coalesce(:model, model),
                          input_tokens = input_tokens + :i, output_tokens = output_tokens + :o,
                          cache_read_tokens = cache_read_tokens + :cr,
                          cache_write_tokens = cache_write_tokens + :cw,
                          cost_usd = cost_usd + cast(:cost as numeric)
                    where id = cast(:r as uuid)
                returning cancel_requested_at is not null as cancelled""",
                r=run_id,
                s=stringify(snapshot(results)),
                model=model or None,
                i=tok["in"],
                o=tok["out"],
                cr=tok["cache_read"],
                cw=tok["cache_write"],
                cost=num_str(
                    0.0
                    if tok.get("replayed")
                    else cost_of(model, tok["in"], tok["out"], tok["cache_read"], tok["cache_write"])
                ),
            )
            # Cancelled while this turn was being carried out: it ends here, nobody is asked.
            if paused_row and paused_row["cancelled"]:
                await finish_cancelled(deps, run_id, NO_USAGE, from_status=("awaiting_approval",))
                return True
            # A gate holds indefinitely by design, which only works if someone knows.
            held = [text(u.get("name")) for u in tool_uses if gate_of(u.get("name")) == "approval"]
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
                    subject=f"{text(spec.get('name'))} is waiting for approval",
                    body=(
                        f'The agent "{text(spec.get("name"))}" stopped before {", ".join(held)} and is holding '
                        "until someone decides.\n\nReview it under Approvals. The run stays paused until then."
                    ),
                )
            return True

        messages.append({"role": "user", "content": results})
        await _save_state(deps, run_id, owner=owner, state=snapshot())
        return False

    work = asyncio.current_task()
    assert work is not None
    lost = asyncio.Event()
    heartbeat = asyncio.get_running_loop().create_task(_heartbeat(deps, run_id, owner, lost, work))
    if run["resumable"]:
        _held[run_id] = work
    put_down = False
    try:
        # A run stopped partway through a tool turn carries on with it (action log on).
        if open_turn is not None and await tool_turn(*open_turn):
            return
        while True:
            await _hold(deps, run_id, owner)

            # Checked before every model call, not only at the start: one long run must not
            # carry the key, or this agent, past its usage limit.
            try:
                async with deps.session() as s:
                    await assert_within_limits(s, deps.secret, org_id, engine, agent_id)
            except LimitError as e:
                await finish(deps, run_id, "failed", None, str(e), usage())
                return

            # At the budget, one last call without tools: the agent can only answer, so a run
            # that has made its files ends with an answer, marked for review (Phase 0, B05).
            in_grace = False
            if steps >= max_steps + 4:
                if state.get("budgetExhausted") or not messages:
                    await finish(deps, run_id, "failed", None, "The run exceeded its step budget.", usage())
                    return
                in_grace = True
                state["budgetExhausted"] = True
                _append_note(messages, BUDGET_SPENT)

            # Three steps before the run would be stopped, the agent is told to finish: a run
            # stopped at its budget ends with nothing for the user (Phase 0, case B05).
            if not budget_warned and (max_steps + 4) - steps <= BUDGET_WARNING_STEPS and messages:
                budget_warned = True
                _append_note(messages, budget_warning(spec, int(max_steps + 4 - steps)))

            t0 = time.monotonic()
            res = await model_step(deps.http, access, system, messages, 4000, [] if in_grace else tools)
            async with deps.session() as s:
                await record_usage(
                    s,
                    deps.secret,
                    # Charged to the run as it is recorded: a run that stops before its end (a
                    # crash, a takeover) keeps what its calls cost (Meter.charge_run).
                    Meter(org_id, "agent_run", agent_id, run_id, run["started_by"], charge_run=True),
                    engine,
                    # Billed as the model that answered: a step can be passed to a stronger one.
                    res.model or model,
                    res.usage,
                    res.replayed,
                )
            # A model call can be long: the run may have been taken over meanwhile (this worker
            # stalled past its lease). Its reply is acted on only by the run's holder.
            await _hold(deps, run_id, owner)
            steps += 1

            messages.append(
                {"role": "assistant", "content": res.content, **({"gemini": res.gemini} if res.gemini else {})}
            )
            tool_uses = [] if in_grace else [b for b in res.content if b.get("type") == "tool_use"]
            reply = trim("\n".join(text(b.get("text")) for b in res.content if b.get("type") == "text"))

            # A reply that only announces the next piece of work is not a deliverable: the
            # model is told to carry on, a couple of times at most. Likewise a progress
            # report that stops partway ("I have completed Step 4…").
            reached = None if tool_uses else stopped_at_step(reply, total_steps)
            announcing = (
                not tool_uses
                and not in_grace
                and nudges < 3
                and steps < max_steps + 2
                and (announces_work(reply) or reached is not None)
            )
            looks_final = not tool_uses and not announcing and not checked and not in_grace
            untried = unused_actions(spec, messages) if looks_final else []
            # The contract's deliverables, before the run may end: reminded once.
            unmade: list[str] = []
            settling = not tool_uses and not announcing and not untried and not in_grace
            if settling and contract.required and not state.get("deliverableReminded"):
                done_steps = await deps.q(
                    "select kind, tool, status, output from run_steps where run_id = cast(:r as uuid)", r=run_id
                )
                unmade = missing_parts(contract, done_steps, reply)
            # A final answer stating figures no query returned is sent back once.
            stated: list[str] = []
            if not tool_uses and not announcing and not untried and reply and ctx.extra.get("queries_data"):
                stated = untraced(reply, await run_known(deps, run_id))
            retry_figures = bool(stated) and not figures_checked and steps < max_steps + 2 and not in_grace

            if reply:
                await add_step(
                    deps,
                    run_id,
                    kind="model",
                    title=(
                        "Reasoning" if tool_uses or announcing or untried or retry_figures or unmade else "Deliverable"
                    ),
                    output={"text": reply},
                    duration_ms=_ms(t0),
                )

            # Before a run closes, one look back: an action the agent was given to produce
            # or change something that it never even tried usually means it stopped early.
            if unmade:
                state["deliverableReminded"] = True
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            f"Before you finish: your deliverable is not complete. Still missing: {'; '.join(unmade)}. "
                            "Produce it now with your tools, then give your final answer."
                        ),
                    }
                )
                await _save_state(deps, run_id, owner=owner, state=snapshot())
                continue

            if untried:
                checked = True
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "Before you finish, check your procedure against what you have actually done. You have "
                            f"not used: {', '.join(untried)}. If a step of the procedure calls for one of these, do "
                            "it now with the tool. If none is needed, reply with your final answer written for the "
                            "user — what you found and what needs doing — noting in a sentence any action you did "
                            "not take and why. Do not mention this check, and do not describe anything as done "
                            "(held, sent, saved) that you did not do with a tool."
                        ),
                    }
                )
                await _save_state(deps, run_id, owner=owner, state=snapshot())
                continue

            if announcing:
                nudges += 1
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            f"The procedure is not finished: steps {reached + 1} to {total_steps} remain. Carry on "
                            "with them now, using your tools, and write the deliverable only once they are done."
                            if reached is not None
                            else "Carry on and do that now, using your tools. Write the deliverable only once the "
                            "work is done."
                        ),
                    }
                )
                await _save_state(deps, run_id, owner=owner, state=snapshot())
                continue

            if retry_figures:
                figures_checked = True
                messages.append({"role": "user", "content": refusal(stated, "Your answer") + " Then answer again."})
                await _save_state(deps, run_id, owner=owner, state=snapshot())
                continue
            if stated:
                state["untracedFigures"] = stated
                await _save_state(deps, run_id, owner=owner, state=snapshot())

            if in_grace:
                if not reply:
                    # No answer, even without tools (Gemini can reply with nothing when it
                    # wanted a tool). A run that made files or showed a result still hands
                    # them back, marked for review; one that made nothing has failed.
                    made = await deps.q(
                        """select 1 from run_steps where run_id = cast(:r as uuid) and kind = 'tool'
                              and tool in ('write_file', 'present_result') and coalesce(status, '') <> 'error'
                            limit 1""",
                        r=run_id,
                    )
                    if not made:
                        await finish(deps, run_id, "failed", None, "The run exceeded its step budget.", usage())
                        return
                    reply = NO_FINAL_ANSWER
                    state["noFinalAnswer"] = True
                    await add_step(deps, run_id, kind="model", title="Deliverable", output={"text": reply})
                # Recorded for the review: the answer was written when the budget ran out.
                await _save_state(deps, run_id, owner=owner, state=snapshot())

            if not tool_uses:
                await finish(deps, run_id, "completed", reply, None, usage(), spec)
                await deps.audit(org_id, user, "Run completed", "run", run_id, {})
                return

            if await tool_turn(tool_uses, []):
                return
    except NotYet:
        put_down = True
    except LeaseLost:
        log.warning("run.lease_lost run=%s: another worker took it over; this one stops", run_id)
    except RunCancelled:
        # Stopped first: the run's lease is let go as it ends, which the heartbeat would read
        # as the run taken over, and stop this work partway through ending it.
        heartbeat.cancel()
        await finish_cancelled(deps, run_id, usage())
    except asyncio.CancelledError:
        if lost.is_set():
            # Stopped by its own heartbeat: the run is another worker's now. Nothing to undo.
            work.uncancel()
            log.warning("run.lease_lost run=%s: another worker took it over; this one stopped", run_id)
            return
        # Stopped from outside (the process is shutting down): handed back for recovery.
        if run["resumable"]:
            heartbeat.cancel()
            await _hand_back(deps, run_id, owner)
        raise
    except Exception as e:  # noqa: BLE001
        await finish(deps, run_id, "failed", None, message_of(e), usage())
    finally:
        heartbeat.cancel()
        if _held.get(run_id) is work:
            del _held[run_id]
        if put_down:
            with contextlib.suppress(asyncio.CancelledError):
                await heartbeat
            await _put_down(deps, run_id, usage())


@tenancy.driving_a_run
@otel.working_on_a_run
@with_own_tools
async def resume_after_approvals(deps: Deps, run_id: str, user: dict[str, Any]) -> None:
    """Called once every approval on a paused run has a decision."""
    pending = await deps.one(
        "select count(*)::int as n from approvals where run_id = cast(:r as uuid) and status = 'pending'", r=run_id
    )
    if pending and pending["n"] > 0:
        return
    # Exactly one caller can move the run out of 'awaiting_approval'. Without this, two
    # approvers deciding the last two gates at the same instant would both carry out
    # the approved actions.
    owner = str(uuid.uuid4())
    run = await deps.one(
        f"""update runs set status = 'running', locked_at = now(), lease_owner = cast(:o as uuid)
            where id = cast(:r as uuid) and status = 'awaiting_approval'
            returning {RUN_COLUMNS}""",
        r=run_id,
        o=owner,
    )
    if not run:
        return
    decided = await deps.q(
        # Action approvals only: an outcome check is answered, never carried out (outcome_checks.py).
        """select tool, tool_use_id, payload, status, comment, impact, decided_by::text as decided_by from approvals
            where run_id = cast(:r as uuid) and kind = 'action' order by created_at asc""",
        r=run_id,
    )
    spec = run["spec"] or {}
    if runtime_of(spec) != CLASSIC:  # the ADK runtime resumes its own session, under this claim
        if await _refused_runtime(deps, run, user):
            return
        from app.adk.runtime import resume

        await resume(deps, run, user, owner)
        return
    try:
        ctx = await load_context(deps, run["org_id"], run["started_by"] or user["id"], spec, run_id, run["agent_id"])
    except Exception as e:  # noqa: BLE001 - as in advance(): fail the run rather than strand it
        await finish(deps, run_id, "failed", None, message_of(e), NO_USAGE)
        return
    state = run["state"] if isinstance(run["state"], dict) else {}
    results = list(state.get("partial") or [])
    # Every approval of the run is read: one already answered (this turn's, or an earlier
    # turn's, carried out or rejected when that turn resumed) is never carried out again.
    handled = answered_calls(state)

    log_actions = deps.settings.action_log_enabled
    for a in decided:
        if a["tool_use_id"] in handled:
            continue
        # A step boundary, as in advance(): a run cancelled meanwhile carries out nothing more.
        try:
            await _hold(deps, run_id, owner)
        except LeaseLost:
            log.warning("run.lease_lost run=%s: another worker took it over; this one stops", run_id)
            return
        except RunCancelled:
            await finish_cancelled(deps, run_id, NO_USAGE)
            return
        if log_actions:
            # Saved before each call with the answers so far: a run stopped here is carried on
            # by advance() with the same calls, and nothing done is done again (Decision 4).
            try:
                await _save_state(deps, run_id, {**state, "partial": [], "turn": {"results": results}}, owner)
            except LeaseLost:
                log.warning("run.lease_lost run=%s: another worker took it over; this one stops", run_id)
                return
        try:
            await _carry_out_decided(deps, ctx, spec, run_id, a, results, log_actions=log_actions)
        except ActionUncertain as e:
            try:
                await _on_uncertain(
                    deps, run, a["tool"], a["tool_use_id"], a["payload"], e, NO_USAGE, approval=a, owner=owner
                )
            except LeaseLost:
                log.warning("run.lease_lost run=%s: another worker took it over; this one stops", run_id)
            return
        except NotYet:
            # Its turn is saved before the call: recovery carries it on once the child is free.
            await _put_down(deps, run_id, NO_USAGE)
            return

    messages = [*(state.get("messages") or []), {"role": "user", "content": results}]
    try:
        await _save_state(
            deps,
            run_id,
            {
                "messages": messages,
                "partial": [],
                "steps": state.get("steps", UNDEFINED),
                "nudges": state.get("nudges") or 0,
                "checked": truthy(state.get("checked")),
                "figuresChecked": truthy(state.get("figuresChecked")),
                "budgetWarned": truthy(state.get("budgetWarned")),
            },
            owner,
        )
    except LeaseLost:
        log.warning("run.lease_lost run=%s: another worker took it over; this one stops", run_id)
        return
    # The lease is already held from the transition above.
    await advance(deps, run_id, user, owner)


@tenancy.driving_a_run
@otel.working_on_a_run
@with_own_tools
async def resume_after_outcome_check(deps: Deps, run_id: str, user: dict[str, Any]) -> None:
    """Called once an outcome check is answered "happened" or "did not happen": the run
    carries on with the turn it stopped in, and the action log answers the call."""
    pending = await deps.one(
        "select count(*)::int as n from approvals where run_id = cast(:r as uuid) and status = 'pending'", r=run_id
    )
    if pending and pending["n"] > 0:
        return
    # As for approvals: exactly one caller moves the run on.
    owner = str(uuid.uuid4())
    run = await deps.one(
        """update runs set status = 'running', locked_at = now(), lease_owner = cast(:o as uuid)
            where id = cast(:r as uuid) and status = 'awaiting_outcome_check' returning id::text as id""",
        r=run_id,
        o=owner,
    )
    if not run:
        return
    await advance(deps, run_id, user, owner)


@tenancy.driving_a_run
async def stop_at_outcome_check(deps: Deps, run_id: str, user: dict[str, Any], label: str) -> None:
    """Ends a run whose person chose to stop it at an outcome check: cancelled (plan stage 5),
    the action neither repeated nor assumed to have happened."""
    who = text(user.get("name"))
    now = await deps.one("select status from runs where id = cast(:r as uuid)", r=run_id)
    if not now or now["status"] != "awaiting_outcome_check":
        return
    await add_step(deps, run_id, kind="approval", title=f"Run stopped by {who} at an outcome check", status="rejected")
    await finish_cancelled(
        deps,
        run_id,
        NO_USAGE,
        from_status=("awaiting_outcome_check",),
        message=f"Stopped by {who} at an outcome check: {label} was neither repeated nor assumed to have "
        "happened. Anything the run had already carried out was not undone.",
    )


# ── finishing ────────────────────────────────────────────────────────────────────


async def announce_failure(deps: Deps, run_id: str, error: str | None) -> None:
    """Announces a failure. Scheduled runs matter most: nobody is watching them. An
    evaluation reports its own failures."""
    if not error or evals.current() is not None:
        return
    r = await deps.one(
        """select r.org_id::text as org_id, r.trigger, a.name as agent_name, us.email as started_by_email
             from runs r join agents a on a.id = r.agent_id
             left join users us on us.id = r.started_by
            where r.id = cast(:r as uuid)""",
        r=run_id,
    )
    if not r:
        return
    unattended = r["trigger"] == "schedule"
    async with deps.session() as s:
        to = (
            await approver_emails(s, r["org_id"])
            if unattended
            else [r["started_by_email"]]
            if r["started_by_email"]
            else []
        )
        await notify(
            s,
            deps.secret,
            r["org_id"],
            event="run_failed",
            http=deps.http,
            entity_id=run_id,
            to=to,
            subject=f"{r['agent_name']} failed{' on its schedule' if unattended else ''}",
            body=f"The run {'started on a schedule and ' if unattended else ''}did not finish.\n\n"
            f"Reason: {error}\n\nOpen the run to see how far it got.",
        )


async def finish(
    deps: Deps,
    run_id: str,
    status: str,
    output: str | None,
    error: str | None,
    u: dict[str, Any],
    spec: dict[str, Any] | None = None,
    announce: bool = True,
    owner: str | None = None,
) -> None:
    """Ends a run: its output (masked when the agent masks), its files, its review, its
    usage. `owner`: only while this worker holds the run's lease."""
    effective = apply_dlp(output, spec) if output and spec is not None else output
    error = apply_dlp(error, spec) if error and spec is not None else error
    # A completed run is reviewed against its records first, and the review is saved with
    # the completion itself: a run is never seen completed without it.
    # The office files the contract names are built from the run's record first, then
    # the run is reviewed (a declared file that is missing makes it "needs review").
    if status == "completed" and spec is not None:
        try:
            await build_run_files(deps, run_id, spec)
        except Exception:  # noqa: BLE001 - the review reports the missing file
            log.exception("building the run's files failed", extra={"run_id": run_id})
    review = await _review(deps, run_id, effective) if status == "completed" else None
    # Cost is priced now and stored, so a later rate change never rewrites history. A run
    # replayed from a recording called no provider, so it costs nothing (ADR-004).
    free = u.get("replayed") or evals.replaying()
    cost = 0.0 if free else cost_of(u["model"], u["in"], u["out"], u["cache_read"], u["cache_write"])
    row = await deps.one(
        """update runs set status = :status, output = :output, error = :error, ended_at = now(), locked_at = null,
                  model = coalesce(:model, model),
                  input_tokens = input_tokens + :i, output_tokens = output_tokens + :o,
                  cache_read_tokens = cache_read_tokens + :cr, cache_write_tokens = cache_write_tokens + :cw,
                  cost_usd = cost_usd + cast(:cost as numeric),
                  review = coalesce(cast(:review as jsonb), review)
            where id = cast(:r as uuid) and status <> 'cancelled'
              and (cast(:owner as uuid) is null or lease_owner = cast(:owner as uuid))
            returning org_id::text as org_id""",
        r=run_id,
        owner=owner,
        status=status,
        output=effective,
        error=error,
        model=u["model"] or None,
        i=u["in"],
        o=u["out"],
        cr=u["cache_read"],
        cw=u["cache_write"],
        cost=num_str(cost),
        review=stringify(review) if review else None,
    )
    if row and review and review["status"] == "needs_review":
        await deps.audit(
            row["org_id"],
            {"name": "agent"},
            "Run needs review",
            "run",
            run_id,
            {"issues": [i["message"] for i in review["issues"]]},
        )
    # A team run's own ending (app/engine/swarm.py) is not announced, as in the TypeScript.
    if row and status == "failed" and announce:
        await announce_failure(deps, run_id, error)
    if row:
        await _ended(deps, run_id)


async def _review(deps: Deps, run_id: str, output: str | None) -> dict[str, Any] | None:
    """Compares a completed run's outputs with its records (app/engine/review.py). A run
    that needs review is still completed; a check that cannot run leaves it unreviewed,
    never failed."""
    try:
        return await review_run(deps, run_id, output)
    except Exception:  # noqa: BLE001
        log.exception("run review failed", extra={"run_id": run_id})
        return None
