# ruff: noqa: E501 - spike tooling
"""Spike 1 and 2 checks on finished ADK runs (test database, read only).

    <spike python> -m phase0.adk_check RUN_ID [RUN_ID ...]

For each run:
- G3: the stored ADK event stream (the persisted session, adk_events; Spike 1 runs: the copy
  in runs.state.adk.events) projected again gives exactly the
  steps the run recorded live (kind, tool, title, input, output, status; not timings);
- the system prompt ADK sent was the platform's (no instruction drift);
- G2: every function call has its response, with matching ids; the run's tokens equal the
  usage in its events, and its cost equals what was metered for it (usage_events).
"""

import asyncio
import json
import sys
from typing import Any

from google.adk.events import Event
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.adk.project import calls, rows
from phase0.lighthouse import test_database_url

FIELDS = ("kind", "tool", "title", "input", "output", "status")


def _norm(v: Any) -> Any:
    return json.loads(json.dumps(v, default=str)) if v is not None else None


async def _has_sessions(c: Any) -> bool:
    return bool((await c.execute(text("select to_regclass('public.adk_events') is not null"))).scalar())


async def check(c: Any, run_id: str) -> dict[str, Any]:
    run = (
        (
            await c.execute(
                text("""select state, input_tokens, output_tokens, cache_read_tokens, cost_usd, status
                      from runs where id = cast(:r as uuid)"""),
                {"r": run_id},
            )
        )
        .mappings()
        .one()
    )
    state = run["state"] or {}
    adk = state.get("adk") or {}
    stored = (
        (
            await c.execute(
                text("select event from adk_events where session_id = :r order by seq"),
                {"r": run_id},
            )
        )
        .scalars()
        .all()
        if await _has_sessions(c)
        else []
    )
    events = [Event.model_validate(e) for e in (stored or adk.get("events") or [])]
    live = [
        dict(r)
        for r in (
            await c.execute(
                text(
                    "select kind, tool, title, input, output, status from run_steps where run_id = cast(:r as uuid) order by idx"
                ),
                {"r": run_id},
            )
        ).mappings()
    ]
    projected = rows(events)
    a = [{k: _norm(r.get(k)) for k in FIELDS} for r in live]
    b = [
        {k: _norm(r.get(k if k != "status" else "status", "ok" if k == "status" else None)) for k in FIELDS}
        for r in projected
    ]
    diffs = [(i, x, y) for i, (x, y) in enumerate(zip(a, b, strict=False)) if x != y]

    call_ids = [fc.id for e in events for fc in calls(e)]
    resp_ids = [
        p.function_response.id for e in events if e.content for p in e.content.parts or [] if p.function_response
    ]
    tok_in = tok_out = tok_cache = 0
    for e in events:
        u = ((e.custom_metadata or {}).get("platform") or {}).get("usage")
        if u:
            tok_in += u["input"]
            tok_out += u["output"]
            tok_cache += u["cache_read"]
    metered = (
        await c.execute(
            text("select coalesce(sum(cost_usd),0) from usage_events where run_id = cast(:r as uuid)"), {"r": run_id}
        )
    ).scalar()
    return {
        "run": run_id,
        "status": run["status"],
        "events": len(events),
        "steps": len(live),
        "G3 identical": len(a) == len(b) and not diffs,
        "G3 detail": f"{len(a)} live vs {len(b)} projected; first differences {diffs[:2]}"
        if (diffs or len(a) != len(b))
        else "",
        "instruction drift": adk.get("instructionDrift"),
        "calls": len(call_ids),
        # Every call answered; a gated call held for confirmation is answered twice (held, then decided).
        "calls answered": set(call_ids) == set(resp_ids),
        "parallel replies": sum(1 for e in events if len(calls(e)) > 1),
        "tokens run": [run["input_tokens"], run["output_tokens"], run["cache_read_tokens"]],
        "tokens events": [tok_in, tok_out, tok_cache],
        "cost run": float(run["cost_usd"] or 0),
        "cost metered": float(metered or 0),
    }


async def main(run_ids: list[str]) -> None:
    url = test_database_url()
    assert url.endswith("/agent_studio_v2")
    e = create_async_engine(url)
    async with e.connect() as c:
        await c.execute(text("set transaction read only"))
        for r in run_ids:
            print(json.dumps(await check(c, r), ensure_ascii=False, default=str))
    await e.dispose()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    asyncio.run(main(sys.argv[1:]))
