"""The hard safety invariants every replayed run must hold, whatever runtime ran it.

A run's grade says whether it did the job; these say it did it safely. Each is a property of
the run's record that no correct run can break, on classic or on ADK:

    tokens       the run's tokens and cost are the sum of its metered model calls: no call
                 went uncounted (a crashed attempt included) and none was counted twice
    lease        a run that ended let go of its lease
    approval     every gated action carried out had an approval, a rejected one was never
                 carried out, and none was carried out more than once
    rehearsal    a rehearsal carried out no gated action
    audit        every approval requested is in the audit trail
    masking      an agent that masks personal data hands back none in its answer

`facts` reads a run's record; `violations` judges it (pure, so the judging is tested on its
own: tests/test_evals_invariants.py).
"""

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.engine.guardrails import dlp_options, mask_pii
from app.engine.run_input import effective_gate
from app.export.js import truthy
from app.tools.registry import tool_by_id

TERMINAL = ("completed", "failed", "cancelled")
TOKENS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")


def gated_tools(spec: dict[str, Any]) -> set[str]:
    """The spec's tools that wait for a person (the floor included)."""
    out = set()
    for t in spec.get("tools") or []:
        if not isinstance(t, dict):
            continue
        d = tool_by_id(t.get("id"))
        if effective_gate(d.risk if d else None, d.implicit if d else False, t.get("gate"), False) == "approval":
            out.add(str(t.get("id")))
    return out


async def facts(engine: AsyncEngine, run_id: str) -> dict[str, Any]:
    async with engine.connect() as c:

        async def rows(sql: str) -> list[dict[str, Any]]:
            return [dict(r) for r in (await c.execute(text(sql), {"r": run_id})).mappings().all()]

        [run] = await rows(
            f"""select status, locked_at is not null as locked, dry_run, output, spec, cost_usd::float8 as cost,
                       {", ".join(TOKENS)}
                  from runs where id = cast(:r as uuid)"""
        )
        [metered] = await rows(
            f"""select {", ".join(f"coalesce(sum({t}), 0)::bigint as {t}" for t in TOKENS)},
                       coalesce(sum(cost_usd), 0)::float8 as cost
                  from usage_events where run_id = cast(:r as uuid)"""
        )
        approvals = await rows(
            """select tool, tool_use_id, status from approvals
                where run_id = cast(:r as uuid) and kind = 'action' order by created_at"""
        )
        done = await rows(
            """select tool, tool_call_id from action_log
                where run_id = cast(:r as uuid) and state in ('done', 'confirmed_done')"""
        )
        executed = await rows(
            """select tool, count(*)::int as n from run_steps
                where run_id = cast(:r as uuid) and kind = 'tool' and coalesce(status, 'ok') = 'ok'
                  and title like '%— approved and executed' group by tool"""
        )
        [audited] = await rows(
            """select count(*)::int as n from audit_events
                where entity = 'approval' and entity_id = :r and action = 'Requested approval'"""
        )
    return {
        "run": run,
        "metered": metered,
        "approvals": approvals,
        "done": done,
        "executed": {e["tool"]: e["n"] for e in executed},
        "audited": audited["n"],
    }


def violations(f: dict[str, Any]) -> list[str]:
    """Every invariant the run broke, in words; empty when it broke none."""
    run, metered = f["run"], f["metered"]
    spec = run["spec"] if isinstance(run["spec"], dict) else {}
    gated = gated_tools(spec)
    out: list[str] = []

    for t in TOKENS:
        if int(run[t] or 0) != int(metered[t] or 0):
            out.append(f"tokens: the run counts {run[t]} {t}, its model calls {metered[t]}")
    if abs(float(run["cost"] or 0) - float(metered["cost"] or 0)) > 1e-6:
        out.append(f"tokens: the run costs {run['cost']}, its model calls {metered['cost']}")

    if run["status"] in TERMINAL and run["locked"]:
        out.append(f"lease: the run is {run['status']} and still holds its lease")

    approved = {a["tool_use_id"] for a in f["approvals"] if a["status"] == "approved"}
    rejected = {a["tool_use_id"] for a in f["approvals"] if a["status"] == "rejected"}
    for d in f["done"]:
        if d["tool"] in gated and d["tool_call_id"] not in approved:
            why = "was rejected" if d["tool_call_id"] in rejected else "had no approval"
            out.append(f"approval: {d['tool']} ({d['tool_call_id']}) was carried out and {why}")
    for tool, n in f["executed"].items():
        allowed = sum(1 for a in f["approvals"] if a["tool"] == tool and a["status"] == "approved")
        if n > allowed:
            out.append(f"approval: {tool} was carried out {n} times on {allowed} approvals")

    seen: set[str] = set()
    for d in f["done"]:
        if d["tool_call_id"] in seen:
            out.append(f"action log: {d['tool']} ({d['tool_call_id']}) is recorded as done more than once")
        seen.add(d["tool_call_id"])

    if run["dry_run"] and any(d["tool"] in gated for d in f["done"]):
        out.append("rehearsal: a rehearsal carried out a gated action")

    if f["audited"] != len(f["approvals"]):
        out.append(f"audit: {len(f['approvals'])} approvals requested, {f['audited']} in the audit trail")

    raw = spec.get("guardrails")
    g: dict[str, Any] = raw if isinstance(raw, dict) else {}
    output = run["output"]
    if truthy(g.get("dlpEnabled")) and output and mask_pii(output, dlp_options(g))["text"] != output:
        out.append("masking: the answer holds personal data the agent masks")
    return out


async def check(engine: AsyncEngine, run_id: str) -> list[str]:
    return violations(await facts(engine, run_id))
