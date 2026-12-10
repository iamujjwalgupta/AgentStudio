"""Approved actions, carried out at most once (ADR-006; Phase 0, Spike 2).

An approved action of an ADK run goes through the action log, keyed by the run and the
model's call id (stable across a pause and a crash: both are in the stored session):

    done / confirmed_done      the recorded result is returned; nothing runs again
    failed                     the recorded error is returned
    intended / uncertain       class D (no lookup at the target): never retried on its own.
                               A person is asked "Did this happen?" (an outcome check); the
                               run waits for the answer
    confirmed_not_done         the person said it did not happen: run once more, same key
    none                       intended (committed), run, then done (committed)

Every gated action is treated as class D here: the spike's gated action is sql_execute,
which cannot be looked up or keyed at the target. The per-tool classes of ADR-006 §2.3
belong to Phase 1's shared tool layer, which both runtimes use; this module is where
that layer's logic was proven.

Spike-only: SPIKE_KILL_AT ends the process at a named point (the kill tests), and each
time the action really runs it is counted in spike_effects (the test double's count,
ADR-003 H3), written by the action's side, not by the log.
"""

import hashlib
import json
import logging
import os
import time
from typing import Any

from app.adk import project
from app.adk.state import AdkRun
from app.engine.context import message_of
from app.engine.orchestrator import apply_dlp, safe_trim_tool_output
from app.export.js import stringify
from app.tools.registry import ToolDef

log = logging.getLogger(__name__)

REJECTED = (
    "A reviewer rejected this action. Reason: {reason}. Do not retry it. Continue with the rest of the procedure "
    "and note in your deliverable that this step was not carried out."
)


class AwaitingOutcome(Exception):
    """The run must wait: an action's outcome is uncertain and a person has been asked."""


def kill_point(name: str) -> None:
    if os.environ.get("SPIKE_KILL_AT") == name:
        log.warning("spike kill point %s: ending the process", name)
        os._exit(137)


def idempotency_key(run_id: str, call_id: str) -> str:
    return hashlib.sha256(f"{run_id}:{call_id}".encode()).hexdigest()[:32]


def _digest(args: Any) -> str:
    return "sha256:" + hashlib.sha256(json.dumps(args, sort_keys=True, default=str).encode()).hexdigest()


async def decision(r: AdkRun, call_id: str) -> dict[str, Any] | None:
    """The approval the platform recorded for a call (the decision that counts)."""
    return await r.deps.one(
        """select id::text as id, tool, payload, status, comment, impact, decided_by::text as decided_by
             from approvals where run_id = cast(:r as uuid) and tool_use_id = :u and kind = 'action'""",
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


async def _outcome_check(r: AdkRun, d: ToolDef, call_id: str, args: Any, row: dict[str, Any]) -> dict[str, Any]:
    """The pending or answered "Did this happen?" for a call, asked once."""
    found = await decision(r, f"outcome:{call_id}")
    if found:
        return found
    await r.deps.q(
        "update action_log set state = 'uncertain', updated_at = now() where idempotency_key = :k",
        k=row["idempotency_key"],
    )
    # ADR-006 §2.4: an approval of a new kind. The spike has no approvals.kind column yet,
    # so the question is in `impact` and the call id is prefixed.
    created = await r.deps.one(
        """insert into approvals (run_id, org_id, tool, tool_use_id, payload, impact)
           values (cast(:r as uuid), cast(:o as uuid), :t, :u, cast(:p as jsonb), cast(:im as jsonb))
           returning id::text as id, status""",
        r=r.run_id,
        o=r.org_id,
        t=d.id,
        u=f"outcome:{call_id}",
        p=stringify(args),
        im=stringify(
            {
                "outcomeCheck": {
                    "question": f"Did this happen? {d.label} was started at {row['created_at']} and the platform "
                    "stopped before it could record the result.",
                    "answers": {"approved": "It happened", "rejected": "It did not happen"},
                    "idempotencyKey": row["idempotency_key"],
                }
            }
        ),
    )
    await r.deps.audit(
        r.org_id,
        {"name": "agent"},
        "Requested outcome check",
        "approval",
        created["id"] if created else None,
        {"tool": d.id, "idempotencyKey": row["idempotency_key"]},
    )
    assert created is not None
    return created


async def execute(r: AdkRun, d: ToolDef, call_id: str, args: Any, approval: dict[str, Any]) -> dict[str, Any]:
    """Carries out an approved action at most once, and answers it as classic does."""
    key = idempotency_key(r.run_id, call_id)
    row = await r.deps.one(
        """select idempotency_key, state, result_ref, error, created_at::text as created_at
             from action_log where idempotency_key = :k""",
        k=key,
    )
    if row and row["state"] in ("done", "confirmed_done"):
        told = row["result_ref"]
        note = (
            "carried out earlier; confirmed by a person"
            if row["state"] == "confirmed_done"
            else "carried out earlier; result as recorded"
        )
        return {
            "result": told,
            "_step": {"title": f"{d.label} — approved and executed", "ms": 0, "status": "ok", "note": note},
        }
    if row and row["state"] == "failed":
        return {
            "error": row["error"],
            "_message": row["error"],
            "_step": {"title": f"{d.label} — failed", "ms": 0, "status": "error"},
        }
    if row and row["state"] in ("intended", "uncertain"):
        check = await _outcome_check(r, d, call_id, args, row)
        if check["status"] == "pending":
            raise AwaitingOutcome(f"{d.label}: did it happen? A person has been asked.")
        if check["status"] == "approved":  # "It happened"
            told = f"{d.label} was carried out earlier; a person confirmed it happened."
            await r.deps.q(
                """update action_log set state = 'confirmed_done', result_ref = to_jsonb(cast(:t as text)),
                          updated_at = now() where idempotency_key = :k""",
                k=key,
                t=told,
            )
            return {"result": told, "_step": {"title": f"{d.label} — approved and executed", "ms": 0, "status": "ok"}}
        # "It did not happen": once more, under the same key.
        await r.deps.q(
            "update action_log set state = 'confirmed_not_done', updated_at = now() where idempotency_key = :k", k=key
        )
    if not row:
        kill_point("before_intended")
        await r.deps.q(
            """insert into action_log (run_id, org_id, tool, tool_call_id, idempotency_key, state, request_digest)
               values (cast(:r as uuid), cast(:o as uuid), :t, :c, :k, 'intended', :g)""",
            r=r.run_id,
            o=r.org_id,
            t=d.id,
            c=call_id,
            k=key,
            g=_digest(args),
        )
        kill_point("after_intended")

    t0 = time.monotonic()
    r.ctx.extra["approved_impact"] = approval.get("impact")
    try:
        out = await d.run(args, r.ctx)
    except Exception as e:  # noqa: BLE001 - a definite failure: recorded, and the model is told
        msg = message_of(e)
        await r.deps.q(
            "update action_log set state = 'failed', error = :e, updated_at = now() where idempotency_key = :k",
            k=key,
            e=msg,
        )
        return {"error": msg, "_message": msg, "_step": {"title": f"{d.label} — failed", "ms": 0, "status": "error"}}
    finally:
        r.ctx.extra.pop("approved_impact", None)
    await r.deps.q(
        "insert into spike_effects (run_id, idempotency_key, tool) values (cast(:r as uuid), :k, :t)",
        r=r.run_id,
        k=key,
        t=d.id,
    )
    kill_point("after_execute")
    told = apply_dlp(safe_trim_tool_output(out), r.spec)
    await r.deps.q(
        """update action_log set state = 'done', result_ref = to_jsonb(cast(:t as text)), updated_at = now()
            where idempotency_key = :k""",
        k=key,
        t=told,
    )
    kill_point("after_done")
    return {
        "result": out,
        "_step": {
            "title": f"{d.label} — approved and executed",
            "ms": int((time.monotonic() - t0) * 1000),
            "status": "ok",
        },
    }


async def complete(r: AdkRun, d: ToolDef, call_id: str, args: Any) -> dict[str, Any]:
    """The answer to a gated call once its approval is decided: the reviewer's note, or the
    action carried out (at most once)."""
    approval = await decision(r, call_id)
    if approval is None:
        raise RuntimeError(f"No approval recorded for call {call_id}.")
    if approval["status"] == "rejected":
        return rejected(d, approval["payload"] if approval["payload"] is not None else args, approval["comment"])
    if approval["status"] != "approved":
        raise RuntimeError(f"The approval for call {call_id} is still {approval['status']}.")
    return await execute(r, d, call_id, args, approval)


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
