"""The action log (ADR-006): a side-effecting tool call is carried out at most once, on
either runtime, however often the run is resumed.

Each call is keyed by its run and its call id, both stored before the call runs, so a
resumed run finds its key again. The log row is written *intended* (committed) before the
call runs, and *done* or *failed* (committed) when it ends. A resume that finds a row:

    done / confirmed_done   answers from the log; nothing runs again
    failed                  answers with the recorded error
    confirmed_not_done      a person said it did not happen: runs once more, same key
    intended / uncertain    the call may or may not have happened. What happens next depends
                            on the tool's idempotency class (app/tools/classes.py):
        natural, keyed, lookup, lookup_internal (A, B, C, C-int)
                            run again under the same key: the end state is the same, the
                            target deduplicates on the key, or the tool finds its own marker
        none (D)            never run again. Until outcome checks are on (Phase 1b Decision 2),
                            the run fails closed: ActionUncertain names the action and where
                            to check it.

A tool's *current* class decides, never its planned one: until write_file stores its key on
the documents row it is D, and a crash after it fails the run instead of writing twice. The
class can depend on the call (app/tools/call_class.py): an HTTP GET is repeatable, a POST is
not unless its connection sends an Idempotency-Key.

An external lookup tool (C: jira_create_issue, github_create_issue, sql_execute with marked
changes) is told when it is being repeated (retry_since()): it looks for its own marker first,
and makes the change only if it finds none. One that cannot tell (CannotTell) is treated as D:
asked about, never repeated blind.

A call whose request may have reached its target but whose answer never came back (a read
timeout, a connection dropped mid-response, a gateway timeout, a database connection lost while
committing: the tool raises OutcomeUnknown) is not a failure the model may simply retry, under a
new call id, into a duplicate. A class that is safe to repeat is carried out once more at once,
under the same key, looking for the first attempt first; a class-D call is never repeated: it is
marked uncertain and raised as ActionUncertain, as after a crash.

Runtime-neutral: the caller (classic's tool loop, the ADK tool) passes the call and how to
carry it out, and decides what the model is told. Nothing here imports an engine.
"""

import hashlib
import json
import logging
import string
from collections.abc import Awaitable, Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

import httpx

from app.engine.context import Deps, message_of
from app.export.js import stringify
from app.tools.classes import ToolClass, class_of

log = logging.getLogger(__name__)

# Where a test may stand in for the process dying (Deps.fault), in order (ADR-006 amendment 3).
KILL_POINTS = ("before_intended", "after_intended", "after_execute", "after_done")

# Classes whose call is repeated under the same key when its outcome is unknown.
RETRYABLE = frozenset({"natural", "keyed", "lookup", "lookup_internal"})


class ActionUncertain(Exception):
    """A call that cannot safely be repeated was started, and its outcome is unknown. The run
    must not carry on as if it had, or had not, happened."""

    def __init__(self, tool_id: str, key: str, message: str, *, hint: str = "", attempted_at: str = "") -> None:
        super().__init__(message)
        self.tool_id = tool_id
        self.key = key
        # Where a person looks to tell whether it happened, and when it was started: what an
        # outcome check shows (app/engine/outcome_checks.py).
        self.hint = hint
        self.attempted_at = attempted_at


class NotYet(Exception):
    """A call that cannot finish yet: what it depends on is held by another worker (a child
    run whose lease has not run out). Nothing is recorded: the log row stays intended, the
    run is put down where it is, and recovery picks it up again later (app/engine/recovery.py).
    Only raised for a call that is safe to repeat (lookup_internal: invoke_agent)."""


class OutcomeUnknown(RuntimeError):
    """Raised by a tool when its request may have reached the target but no answer came back:
    the change may or may not have been made. Its message is the one the tool gave before, so
    a run without the action log tells the model exactly what it did; under the log the call is
    resolved (repeated under the same key) or asked about, never recorded as a plain failure."""


# Request errors after which the request may already have reached its target. A connection
# that was never made (or a request httpx refused to send) is a definite failure; anything
# raised once the request was on its way, or of a kind not listed, may not be.
_NOT_SENT: tuple[type[BaseException], ...] = (
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.PoolTimeout,
    httpx.ProxyError,
    httpx.UnsupportedProtocol,
    httpx.LocalProtocolError,
    httpx.TooManyRedirects,
)
# A gateway answering for a target that did not: the request may have reached it.
GATEWAY_UNKNOWN = frozenset({502, 504})


def may_have_landed(e: BaseException) -> bool:
    """Whether a failed HTTP request may still have been received and acted on."""
    return isinstance(e, httpx.HTTPError) and not isinstance(e, _NOT_SENT)


class CannotTell(Exception):
    """Raised by a lookup tool being repeated that cannot tell whether its first attempt made
    the change (too many candidates to search, the search itself failed): the call is then
    treated as one that cannot be repeated, and a person is asked."""


# Set while a logged call is carried out again after an attempt whose outcome is unknown: when
# that attempt started (the log row's created_at). None on a first attempt, and when a person
# said the earlier attempt did not happen.
_RETRY_SINCE: ContextVar[str | None] = ContextVar("action_retry_since", default=None)


def retry_since() -> str | None:
    """For a lookup tool: when the earlier attempt of this call started, if this is a repeat of
    an attempt whose outcome is unknown; None otherwise (nothing to look for)."""
    return _RETRY_SINCE.get()


@dataclass(frozen=True)
class Performed:
    key: str
    # What the model is told: the tool's answer as recorded, or the recorded error.
    told: str | None
    error: str | None = None
    # The tool's own answer, when it ran in this call (None when answered from the log).
    result: Any = None
    # True when nothing ran: the answer came from the log.
    from_log: bool = False


def idempotency_key(run_id: str, call_id: str) -> str:
    """sha256(run:call), 32 hex characters (ADR-006 §2.1)."""
    return hashlib.sha256(f"{run_id}:{call_id}".encode()).hexdigest()[:32]


def request_digest(args: Any) -> str:
    """A hash of the arguments: the log never stores the arguments themselves."""
    return "sha256:" + hashlib.sha256(json.dumps(args, sort_keys=True, default=str).encode()).hexdigest()


def is_logged(tool_id: str, args: Any) -> bool:
    """Whether this call goes through the log: every side-effecting tool, and query_files
    only when it saves a view (without save_as it changes nothing)."""
    if not class_of(tool_id).logged:
        return False
    if tool_id == "query_files":
        return bool(isinstance(args, Mapping) and args.get("save_as"))
    return True


class _Blank(dict[str, str]):
    def __missing__(self, key: str) -> str:
        return "(not recorded)"


def verify_hint(tool_id: str, args: Any, at: str, klass: ToolClass | None = None) -> str:
    """Where a person looks to tell whether the call happened, filled from its arguments."""
    hint = (klass or class_of(tool_id)).verify_hint
    if not hint:
        return ""
    given = args if isinstance(args, Mapping) else {}
    values = _Blank({k: str(v) for k, v in given.items() if _scalar(v)})
    values["time"] = at
    text = next((str(given[k]) for k in ("text", "message", "body") if given.get(k)), "")
    values.setdefault("start", text[:80])
    filled = string.Formatter().vformat(hint, (), values)
    # A value ending in a full stop, at the end of the hint, would end it twice.
    return filled[:-1] if filled.endswith("..") else filled


def _scalar(v: Any) -> bool:
    return isinstance(v, str | int | float | bool)


def _default_told(out: Any) -> str:
    return out if isinstance(out, str) else stringify(out)


_AT: ContextVar[tuple[str, str, Any] | None] = ContextVar("action_at", default=None)


def faulting_action() -> tuple[str, str, Any] | None:
    """For a Deps.fault: the call at the kill point, as (run id, idempotency key, args). Staging drills
    (app/staging/drills.py) read it to stop the process at the call a drill named."""
    return _AT.get()


async def _fault(deps: Deps, point: str, run_id: str, key: str, args: Any) -> None:
    if deps.fault is not None:
        token = _AT.set((run_id, key, args))
        try:
            deps.fault(point)
        finally:
            _AT.reset(token)


async def _started(deps: Deps, key: str) -> str:
    """When this call's first attempt was logged as started."""
    row = await _row(deps, key)
    return str(row["created_at"]) if row else ""


async def _row(deps: Deps, key: str) -> dict[str, Any] | None:
    return await deps.one(
        """select state, result_ref #>> '{}' as told, error, created_at::text as created_at, attempted_as
             from action_log where idempotency_key = :k""",
        k=key,
    )


async def _set(deps: Deps, key: str, state: str, *, told: str | None = None, error: str | None = None) -> None:
    await deps.q(
        """update action_log set state = :s, result_ref = coalesce(to_jsonb(cast(:t as text)), result_ref),
                  error = :e, updated_at = now()
            where idempotency_key = :k""",
        k=key,
        s=state,
        t=told,
        e=error,
    )


async def perform(
    deps: Deps,
    *,
    run_id: str,
    org_id: str,
    tool_id: str,
    label: str,
    call_id: str,
    args: Any,
    execute: Callable[[str], Awaitable[Any]],
    told_of: Callable[[Any], str] = _default_told,
    redact: Callable[[str], str] = lambda s: s,
    klass: ToolClass | None = None,
    hint_args: Any = None,
) -> Performed:
    """Carries out one logged call at most once and returns what the model is told.

    `execute(key)` runs the tool. The key is given so a keyed or lookup tool can send it to
    its target or store it on its row. `told_of` turns its answer into what the model sees
    (the caller applies DLP and trimming). `redact` is applied to the outcome hint, which is
    filled from `hint_args` when given (what the call was approved to do), else `args`. A tool's
    exception is a definite failure: recorded, and returned as `error`. Raises
    ActionUncertain when a class-D call's outcome is unknown.
    """
    klass = klass or class_of(tool_id)
    key = idempotency_key(run_id, call_id)
    row = await _row(deps, key)

    if row is None:
        await _fault(deps, "before_intended", run_id, key, args)
        inserted = await deps.one(
            """insert into action_log (run_id, org_id, tool, tool_call_id, idempotency_key, state, request_digest,
                                      attempted_as)
               values (cast(:r as uuid), cast(:o as uuid), :t, :c, :k, 'intended', :g, :a)
               on conflict (idempotency_key) do nothing
               returning idempotency_key""",
            r=run_id,
            o=org_id,
            t=tool_id,
            c=call_id,
            k=key,
            g=request_digest(args),
            a=klass.idempotency or "read",
        )
        if inserted is None:
            # Another process logged it between our read and our write: treat it as found.
            row = await _row(deps, key)
        else:
            await _fault(deps, "after_intended", run_id, key, args)

    if row is not None and row.get("attempted_as") == "none" and klass.idempotency in RETRYABLE:
        # Its first attempt could not be repeated (made before its connection was set to allow
        # it): it left no key or marker to find, so it is still treated as it was then.
        klass = klass._replace(idempotency="none")
    if row is not None:
        state = row["state"]
        if state in ("done", "confirmed_done"):
            return Performed(key, told=row["told"], from_log=True)
        if state == "failed":
            return Performed(key, told=None, error=row["error"], from_log=True)
        if state in ("intended", "uncertain") and klass.idempotency not in RETRYABLE:
            if state == "intended":
                await _set(deps, key, "uncertain")
            hint = redact(verify_hint(tool_id, args if hint_args is None else hint_args, row["created_at"], klass))
            raise ActionUncertain(
                tool_id,
                key,
                f"{label} may already have been carried out: the run stopped after starting it and before "
                "recording its result, so it was not run again."
                + (f" To find out whether it happened: {hint}" if hint else ""),
                hint=hint,
                attempted_at=row["created_at"],
            )
        # intended or uncertain for a class that is safe to repeat, or confirmed_not_done (a
        # person said it did not happen). Marked started again first: if this attempt is cut
        # short too, a class-D call is asked about again rather than repeated unasked.
        if state != "intended":
            await _set(deps, key, "intended")

    # A repeat of an attempt that may have happened: a lookup tool looks for it first.
    since = row["created_at"] if row is not None and row["state"] in ("intended", "uncertain") else None
    resolving = False
    while True:
        token = _RETRY_SINCE.set(since)
        try:
            out = await execute(key)
        except NotYet:
            raise  # not a failure: left intended, carried on later under the same key
        except OutcomeUnknown as e:
            if klass.idempotency in RETRYABLE and not resolving:
                # Safe to repeat under the same key (the end state is the same, the target drops
                # the duplicate, or the tool looks for its first attempt): once, at once.
                resolving = True
                since = since or await _started(deps, key)
                log.info("action.outcome_unknown_resolving tool=%s key=%s: %s", tool_id, key, message_of(e))
                continue
            await _set(deps, key, "uncertain")
            at = since or await _started(deps, key)
            hint = redact(verify_hint(tool_id, args if hint_args is None else hint_args, at, klass))
            raise ActionUncertain(
                tool_id,
                key,
                f"{label} may have been carried out: its request was sent but no answer came back "
                f"({message_of(e)}), so it was not run again."
                + (f" To find out whether it happened: {hint}" if hint else ""),
                hint=hint,
                attempted_at=at,
            ) from None
        except CannotTell as e:
            await _set(deps, key, "uncertain")
            hint = redact(verify_hint(tool_id, args if hint_args is None else hint_args, since or "", klass))
            raise ActionUncertain(
                tool_id,
                key,
                f"{label} may already have been carried out, and its system could not tell ({message_of(e)}), so "
                "it was not run again." + (f" To find out whether it happened: {hint}" if hint else ""),
                hint=hint,
                attempted_at=since or "",
            ) from None
        except Exception as e:  # noqa: BLE001 - a definite failure: recorded, and the model is told
            msg = message_of(e)
            await _set(deps, key, "failed", error=msg)
            return Performed(key, told=None, error=msg)
        finally:
            _RETRY_SINCE.reset(token)
        break
    await _fault(deps, "after_execute", run_id, key, args)
    told = told_of(out)
    await _set(deps, key, "done", told=told)
    await _fault(deps, "after_done", run_id, key, args)
    return Performed(key, told=told, result=out)
