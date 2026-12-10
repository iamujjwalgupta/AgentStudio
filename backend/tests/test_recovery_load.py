# ruff: noqa: F811 - pytest fixtures imported from the action-log tests
"""Recovery under load (Phase 1b stage 7), on a real database.

A backlog of runs stopped at every kill point (before the call was logged, while it was under
way, after it ran, after its result was recorded) plus parent/child families stopped inside
the child, worked through by several recovery workers at once, as several Cloud Run instances
would after an outage. Each run must be carried on exactly once, by one worker, with its file
written once and nothing failing.

LOAD_RUNS sets the backlog (default 40 runs and a family for every 8); LOAD_WORKERS the workers
(default 4). Run with -s to see the timings, e.g.:

    LOAD_RUNS=300 LOAD_WORKERS=6 pytest tests/test_recovery_load.py -s
"""

import asyncio
import json
import os
import time
from collections import Counter

import httpx

from app.engine.actions import KILL_POINTS
from app.engine.recovery import PER_PASS, recover_once
from tests.conftest import needs_db
from tests.test_engine_action_log import NOTE, WRITER, crashed, ws  # noqa: F401 - fixtures
from tests.test_figures import call, say
from tests.test_held_actions import no_waiting  # noqa: F401 - fixtures
from tests.test_recovery import CHILD, PARENT, attempts, stale

pytestmark = needs_db

RUNS = int(os.environ.get("LOAD_RUNS", "40"))
WORKERS = int(os.environ.get("LOAD_WORKERS", "4"))
FAMILIES = max(1, RUNS // 8)


class Stateless:
    """A model that answers from what it is sent, so any number of runs can share it: a writer
    writes the note, then answers; a delegator delegates, then answers."""

    def __init__(self) -> None:
        self.sent = 0

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.sent += 1
        body = json.loads(req.content)
        offered = {f["name"] for t in body.get("tools") or [] for f in t.get("functionDeclarations") or []}
        answered = any("functionResponse" in p for c in body["contents"] for p in c.get("parts") or [])
        if "invoke_agent" in offered:
            if answered:
                return say("The child wrote the note.")
            return call(("invoke_agent", {"agent": "Child writer", "input": "Write the note."}))
        return say("Wrote the note.") if answered else call(("write_file", NOTE))


async def _backlog(ws: dict) -> tuple[list[str], list[tuple[str, str]]]:
    writers = [await crashed(ws, WRITER, Stateless(), KILL_POINTS[i % len(KILL_POINTS)]) for i in range(RUNS)]
    await ws["seed"].agent(ws["ann"]["org"], "Child writer", spec=CHILD)
    families = []
    for _ in range(FAMILIES):
        parent = await crashed(ws, PARENT, Stateless(), "after_execute")  # inside the child's write
        [(child,)] = await ws["seed"].sql("select id::text from runs where parent_run_id = cast(:r as uuid)", r=parent)
        families.append((parent, child))
    await stale(ws, *writers, *(r for f in families for r in f))
    return writers, families


async def _worker(ws: dict, model: Stateless) -> dict[str, str]:
    """One instance's worker: passes until there is nothing left to carry on."""
    done: dict[str, str] = {}
    while True:
        got = (await recover_once(ws["deps"](model), limit=PER_PASS))["runs"]
        if not got:
            return done
        done.update(got)


async def test_a_backlog_is_carried_on_once_by_several_workers_at_once(ws):
    writers, families = await _backlog(ws)
    model = Stateless()

    t0 = time.monotonic()
    results = await asyncio.gather(*(_worker(ws, model) for _ in range(WORKERS)))
    seconds = time.monotonic() - t0

    taken = Counter(run_id for r in results for run_id in r)
    outcomes = Counter(what for r in results for what in r.values())
    expected = set(writers) | {p for p, _ in families}
    assert set(taken) == expected, "every stopped run, and no child, was taken over"
    assert max(taken.values()) == 1, "no run was carried on by two workers"
    assert outcomes == {"resumed": len(expected)}, outcomes

    for run_id in writers:
        r = await ws["row"](run_id)
        assert (r["status"], r["output"]) == ("completed", "Wrote the note."), (run_id, r["error"])
        assert await ws["files"](run_id) == 1
        assert [s for t, c, k, s in await ws["log"](run_id)] == ["done"]
        assert await attempts(ws, run_id) == 1
    for parent, child in families:
        assert (await ws["row"](parent))["status"] == "completed"
        assert (await ws["row"](child))["status"] == "completed"
        [(n,)] = await ws["seed"].sql("select count(*) from runs where parent_run_id = cast(:r as uuid)", r=parent)
        assert n == 1, "no second child"
        assert await ws["files"](child) == 1
        assert (await attempts(ws, parent), await attempts(ws, child)) == (1, 0)

    per_worker = sorted(len(r) for r in results)
    print(
        f"\nrecovery load: {len(expected)} runs ({RUNS} writers at {len(KILL_POINTS)} kill points, "
        f"{FAMILIES} families) by {WORKERS} workers in {seconds:.2f}s = {len(expected) / seconds:.1f} runs/s; "
        f"per worker {per_worker}; model requests {model.sent}"
    )
    if os.environ.get("LOAD_REPORT"):
        with open(os.environ["LOAD_REPORT"], "a", encoding="utf-8") as f:  # noqa: ASYNC230 - a test's report
            f.write(
                json.dumps(
                    {
                        "runs": len(expected),
                        "writers": RUNS,
                        "families": FAMILIES,
                        "workers": WORKERS,
                        "seconds": round(seconds, 2),
                        "per_worker": per_worker,
                        "model_requests": model.sent,
                    }
                )
                + "\n"
            )


async def test_a_backlog_is_shared_between_workers_rather_than_fought_over(ws):
    """Each pass claims different runs (FOR UPDATE SKIP LOCKED): with work for all, no worker
    comes away empty-handed while others take everything."""
    writers = [await crashed(ws, WRITER, Stateless(), "before_intended") for _ in range(12)]
    await stale(ws, *writers)
    model = Stateless()
    passes = await asyncio.gather(*(recover_once(ws["deps"](model), limit=3) for _ in range(4)))
    got = [len(p["runs"]) for p in passes]
    assert sum(got) == 12 and all(n == 3 for n in got), got
    assert {w: (await ws["row"](w))["status"] for w in writers} == dict.fromkeys(writers, "completed")
