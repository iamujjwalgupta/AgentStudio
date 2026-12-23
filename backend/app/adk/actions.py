"""An ADK run's actions, carried out through the platform's shared action layer.

Every side-effecting call goes through the action log (app/engine/actions.perform), keyed by
the run and the model's call id: both are in the stored session, so a call ADK runs again
after a pause, a crash or a takeover finds its key. What happens then is decided by the
tool's idempotency class for this call (app/tools/call_class.py), exactly as on classic:

    done / confirmed_done   answered from the log; nothing runs again
    failed                  answered with the recorded error
    intended / uncertain    repeated under the same key when the class is safe to repeat;
                            otherwise (class D) raised as Uncertain: a person is asked "Did
                            this happen?" (outcome checks on) or the run fails closed
    confirmed_not_done      a person said it did not happen: run once more, same key

A gated call is held for a person first (request); once decided it is answered (complete):
the reviewer's note, or the approved action carried out under the log, changing exactly
what was approved (approved_impact).
"""

import time
from typing import Any

from app.adk import project
from app.adk.state import AdkRun, Held, PutDown, Uncertain
from app.engine.actions import ActionUncertain, NotYet, is_logged, perform
from app.engine.context import message_of
from app.engine.delegation import WaitingOnChild
from app.engine.orchestrator import (
    ALREADY_DONE,
    CONFIRMED_DONE,
    _runner,
    _with_impact,
    apply_dlp,
    told_error,
)
from app.engine.orchestrator import told_of as orchestrator_told_of
from app.export.js import stringify
from app.security import untrusted
from app.tools.call_class import call_class
from app.tools.registry import ToolDef

REJECTED = (
    "A reviewer rejected this action. Reason: {reason}. Do not retry it. Continue with the rest of the procedure "
    "and note in your deliverable that this step was not carried out."
)


async def decision(r: AdkRun, call_id: str) -> dict[str, Any] | None:
    """The approval the platform recorded for a call (the decision that counts)."""
    return await r.deps.one(
        """select id::text as id, tool, payload, status, comment, impact, decided_by::text as decided_by
             from approvals where run_id = cast(:r as uuid) and tool_use_id = :u and kind = 'action'
            order by created_at desc limit 1""",
        r=r.run_id,
        u=call_id,
    )


def rejected(d: ToolDef, args: Any, comment: str | None) -> dict[str, Any]:
    return {
        "error": REJECTED.format(reason=comment or "not given"),
        "_step": {
            "kind": "approval",
            "title": f"{d.label} — rejected",
            "status": "rejected",
            "input": args,
            "output": {"comment": comment},
        },
    }


async def carry_out(
    r: AdkRun, d: ToolDef, call_id: str, args: Any, *, approval: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Runs one call, through the action log when it changes anything, and gives the response
    ADK keeps: {"result": ...} or {"error": ...}, plus the step ("_step"). A failure is
    returned, not raised. Raises Uncertain (the run waits or fails closed), Held (it waits for a
    run it started) and PutDown (it is put down until what it waits on is free)."""
    t0 = time.monotonic()
    title = f"{d.label} — approved and executed" if approval else d.label
    if r.log_actions and is_logged(d.id, args):
        response = await _logged(r, d, call_id, args, approval, title, t0)
    else:
        try:
            out = await d.run(args, r.ctx)
            told = told_of(r, approval, d.id)(out)
            response = {
                "result": out,
                "_told": told,
                "_step": {"title": title, "ms": _ms(t0), "status": "ok", **flagged(d.id, told)},
            }
        except Exception as e:  # noqa: BLE001 - the model is told
            response = _failed(r, d, approval, message_of(e), t0)
    return response


async def _logged(
    r: AdkRun, d: ToolDef, call_id: str, args: Any, approval: dict[str, Any] | None, title: str, t0: float
) -> dict[str, Any]:
    try:
        done = await perform(
            r.deps,
            run_id=r.run_id,
            org_id=r.org_id,
            tool_id=d.id,
            label=d.label,
            call_id=call_id,
            args=args,
            execute=_runner(d, args, r.ctx),
            told_of=told_of(r, approval, d.id),
            redact=lambda s: apply_dlp(s, r.spec),
            # What a person approved names the records it changes.
            hint_args=_with_impact(args, approval.get("impact")) if approval else None,
            klass=call_class(d.id, args, r.ctx),
        )
    except ActionUncertain as e:
        raise Uncertain(e, d.id, call_id, args, approval) from None
    except WaitingOnChild as w:
        r.waiting_on.append(w.child_id)
        raise Held from None
    except NotYet:
        raise PutDown from None
    if done.error is not None:
        return _failed(r, d, approval, done.error, t0)
    if done.from_log:
        told = done.told or CONFIRMED_DONE
        return {
            "result": told,
            "_told": told,
            "_step": {
                "title": f"{d.label} — {ALREADY_DONE}",
                "ms": 0,
                "status": "ok",
                "input": args,
                "output": {"recorded": told},
                **flagged(d.id, told),
            },
        }
    told = done.told or CONFIRMED_DONE
    return {
        "result": done.result,
        "_told": told,
        "_step": {"title": title, "ms": _ms(t0), "status": "ok", **flagged(d.id, told)},
    }


def flagged(tool: str, body: str) -> dict[str, Any]:
    """What was noticed in the text an action brought in, for its step (as classic records it)."""
    found = untrusted.signals(tool, body)
    return {"flags": found} if found else {}


def told_of(r: AdkRun, approval: dict[str, Any] | None, tool: str) -> Any:
    """What the model is told of an action's output, as classic tells it (orchestrator.told_of).
    Fixed when the call is answered and kept with the response ("_told"): the session store
    (jsonb) does not keep a result's key order, so the text is never made again from it."""
    return orchestrator_told_of(r.spec, approved=approval is not None, tool=tool)


def _failed(r: AdkRun, d: ToolDef, approval: dict[str, Any] | None, msg: str, t0: float) -> dict[str, Any]:
    return {
        "error": told_error(r.spec, d.id, msg),
        "_message": msg,
        "_step": {
            "title": f"{d.label} — failed" if approval else d.label,
            "ms": _ms(t0),
            "status": "error",
            **flagged(d.id, msg),
        },
    }


def _ms(t0: float) -> int:
    return int((time.monotonic() - t0) * 1000)


async def complete(
    r: AdkRun, d: ToolDef, call_id: str, args: Any, approval: dict[str, Any] | None = None
) -> dict[str, Any]:
    """The answer to a gated call once its approval is decided: the reviewer's note, or the
    action carried out (at most once)."""
    approval = approval or await decision(r, call_id)
    if approval is None:
        raise RuntimeError(f"No approval recorded for call {call_id}.")
    if approval["status"] == "rejected":
        return rejected(d, approval["payload"] if approval["payload"] is not None else args, approval["comment"])
    if approval["status"] != "approved":
        raise RuntimeError(f"The approval for call {call_id} is still {approval['status']}.")
    # An approved change must change exactly what was approved (app/tools/impact.py).
    r.ctx.extra["approved_impact"] = approval.get("impact")
    try:
        return await carry_out(r, d, call_id, args, approval=approval)
    finally:
        r.ctx.extra.pop("approved_impact", None)


async def request(r: AdkRun, d: ToolDef, call_id: str, args: Any, found: Any, floor: bool) -> str:
    """Holds a gated call for a person, as classic does: the approvals row, the step, the audit entry."""
    row = await r.deps.one(
        """insert into approvals (run_id, org_id, tool, tool_use_id, payload, impact)
           values (cast(:r as uuid), cast(:o as uuid), :t, :u, cast(:p as jsonb), cast(:im as jsonb))
           returning id::text as id""",
        r=r.run_id,
        o=r.org_id,
        t=d.id,
        u=call_id,
        p=stringify(args),
        im=stringify(found) if isinstance(found, dict) else None,
    )
    assert row is not None
    await project.write(r.deps, r.run_id, project.pending_row(d.id, d.label, args))
    await r.deps.audit(
        r.org_id,
        {"name": "agent"},
        "Requested approval",
        "approval",
        r.run_id,
        {"tool": d.id, **({"enforcedByFloor": True} if floor else {})},
    )
    return row["id"]
