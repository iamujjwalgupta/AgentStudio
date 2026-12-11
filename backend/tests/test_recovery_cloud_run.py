# ruff: noqa: F811 - pytest fixtures imported from the action-log tests
"""Recovery as Cloud Run runs it (Phase 1b stage 7), on a real database.

Cloud Run stops instances (a deploy, a scale-in) with a signal and ten seconds' grace, and an
instance can stall (CPU throttled outside requests, a long blocking call) past its lease. So:

- a worker that stalled past its lease and lost its run to another stops at its next step,
  and never acts on a reply it was waiting for (runs.lease_owner, migration 0012);
- its heartbeat notices the loss and stops it even while it is still waiting;
- an instance being stopped hands its runs back: another takes them over HAND_BACK_SECONDS
  later, not a whole lease later, and the hand-back is not counted as a failed attempt;
- runs recovery cannot carry on (started without the action log) are left alone at shutdown;
- one instance carries on at most RECOVERY_MAX_IN_FLIGHT runs at once;
- the timings keep a live worker's lease from running out.

Each test checks what the run did in the world happened exactly once."""

import asyncio
import json
from typing import Any

import httpx
import pytest

from app.engine import orchestrator, recovery
from app.engine.orchestrator import HAND_BACK_SECONDS, HEARTBEAT_SECONDS, LEASE, hand_back_all
from app.engine.recovery import recover_once, recovery_running
from tests.conftest import make_settings, needs_db
from tests.test_engine_action_log import NOTE, WRITER, Model, crashed, ws  # noqa: F401 - fixtures
from tests.test_figures import call, say
from tests.test_held_actions import no_waiting  # noqa: F401 - fixtures
from tests.test_recovery import attempts, recover, stale

pytestmark = needs_db


class Stalled:
    """A model answering from a script that stalls at request `at` until `go` is set: a worker
    held up in a long call (or on an instance that gets no CPU)."""

    def __init__(self, *replies: httpx.Response, at: int) -> None:
        self.replies = list(replies)
        self.sent: list[dict] = []
        self.at = at
        self.reached = asyncio.Event()
        self.go = asyncio.Event()

    async def __call__(self, req: httpx.Request) -> httpx.Response:
        self.sent.append(json.loads(req.content))
        if len(self.sent) == self.at:
            self.reached.set()
            await self.go.wait()
        return self.replies.pop(0) if self.replies else httpx.Response(500, json={"error": {"message": "unscripted"}})


async def latest_run(ws: dict) -> str:
    [(rid,)] = await ws["seed"].sql(
        "select id::text from runs where org_id = cast(:o as uuid) order by started_at desc limit 1",
        o=ws["ann"]["org"],
    )
    return rid


async def stalled_after_writing(ws: dict, late: str = "A late answer", **opts: Any) -> tuple[Stalled, Any, str]:
    """A run whose worker wrote the note, then stalled waiting for the model."""
    model = Stalled(call(("write_file", NOTE)), say(late), say(late), at=2)
    task = asyncio.create_task(ws["start"](WRITER, model, **opts))
    await asyncio.wait_for(model.reached.wait(), 10)
    return model, task, await latest_run(ws)


async def lease_row(ws: dict, run_id: str) -> dict:
    [(owner, fresh, due_in)] = await ws["seed"].sql(
        f"""select lease_owner::text, locked_at > now() - interval '{LEASE}',
                   extract(epoch from (locked_at + interval '{LEASE}') - now())
              from runs where id = cast(:r as uuid)""",
        r=run_id,
    )
    return {"owner": owner, "fresh": fresh, "due_in": float(due_in) if due_in is not None else None}


# --- a worker that stalled past its lease ----------------------------------------------------------


async def test_a_worker_that_lost_its_run_while_stalled_never_acts_on_the_reply(ws):
    a, task, run_id = await stalled_after_writing(ws)
    await stale(ws, run_id)

    # Another worker takes the run over and finishes it.
    assert await recover(ws, Model(say("Wrote the note."), say("Wrote the note."))) == {run_id: "resumed"}
    r = await ws["row"](run_id)
    assert (r["status"], r["output"]) == ("completed", "Wrote the note."), r["error"]

    # The stalled worker's reply arrives: it is not acted on.
    a.go.set()
    assert await asyncio.wait_for(task, 10) == run_id
    r = await ws["row"](run_id)
    assert (r["status"], r["output"]) == ("completed", "Wrote the note."), "not overwritten"
    assert not [s for s in await ws["steps"](run_id) if "late answer" in str(s)]
    assert await ws["files"](run_id) == 1
    assert [s for t, c, k, s in await ws["log"](run_id)] == ["done"]


async def test_a_stalled_worker_is_stopped_by_its_heartbeat_as_soon_as_its_run_is_taken(ws, monkeypatch):
    monkeypatch.setattr(orchestrator, "HEARTBEAT_SECONDS", 0.05)
    a, task, run_id = await stalled_after_writing(ws)
    # Its heartbeat renews the lease every 50 ms, rightly: a renewal can land between making the
    # lease stale and the takeover, and then recovery rightly leaves the run to it. Try again
    # until the takeover lands between two beats.
    for _ in range(50):
        await stale(ws, run_id)
        taken = await recover(ws, Model(say("Wrote the note."), say("Wrote the note.")))
        if taken:
            break
    assert taken == {run_id: "resumed"}

    # Still waiting for its model (never answered): its heartbeat finds the run is not its own.
    assert await asyncio.wait_for(task, 5) == run_id
    assert not a.go.is_set()
    assert (await ws["row"](run_id))["status"] == "completed"
    assert await ws["files"](run_id) == 1


async def test_a_live_worker_keeps_its_run_with_its_heartbeat(ws, monkeypatch):
    monkeypatch.setattr(orchestrator, "HEARTBEAT_SECONDS", 0.05)
    a, task, run_id = await stalled_after_writing(ws, late="Wrote the note.")
    owner = (await lease_row(ws, run_id))["owner"]
    # The lease is renewed while it waits, so no other worker may take it.
    await ws["seed"].sql("update runs set locked_at = now() - interval '1 hour' where id = cast(:r as uuid)", r=run_id)
    await asyncio.sleep(0.3)
    row = await lease_row(ws, run_id)
    assert (row["owner"], row["fresh"]) == (owner, True)
    assert await recover(ws, Model()) == {}

    a.go.set()
    await asyncio.wait_for(task, 10)
    assert (await ws["row"](run_id))["status"] == "completed"


def test_the_timings_keep_a_live_lease_from_running_out():
    lease = 5 * 60
    assert LEASE == "5 minutes"
    # Three heartbeats can be missed (a slow database, a paused instance) before the lease runs out.
    assert lease > HEARTBEAT_SECONDS * 3
    # A handed-back run is taken over within one recovery pass of the hand-back delay.
    s = make_settings()
    assert HAND_BACK_SECONDS + s.recovery_interval_seconds <= 2 * 60
    # Worst case after a crash: the lease, from the last heartbeat, plus one pass.
    assert HEARTBEAT_SECONDS + lease + s.recovery_interval_seconds <= 7 * 60


# --- an instance being stopped ---------------------------------------------------------------------


async def test_an_instance_being_stopped_hands_its_runs_back_for_recovery(ws):
    a, task, run_id = await stalled_after_writing(ws, late="Never sent")

    assert await hand_back_all() == 1
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)
    row = await lease_row(ws, run_id)
    assert row["owner"] is None and row["fresh"]
    assert 0 < row["due_in"] <= HAND_BACK_SECONDS, "taken over after the hand-back delay, not a lease later"
    assert await attempts(ws, run_id) == -1
    assert await recover(ws, Model()) == {}, "not before the delay"

    await ws["seed"].sql(
        "update runs set locked_at = locked_at - interval '1 second' * :s where id = cast(:r as uuid)",
        s=HAND_BACK_SECONDS + 1,
        r=run_id,
    )
    assert await recover(ws, Model(say("Wrote the note."), say("Wrote the note."))) == {run_id: "resumed"}
    r = await ws["row"](run_id)
    assert (r["status"], r["output"]) == ("completed", "Wrote the note.")
    assert await ws["files"](run_id) == 1
    assert await attempts(ws, run_id) == 0, "a hand-back is not a failed attempt"


async def test_runs_recovery_cannot_carry_on_are_left_alone_when_the_instance_stops(ws):
    a, task, run_id = await stalled_after_writing(ws, late="Wrote the note.", on=False)
    assert await hand_back_all() == 0
    assert not task.done()
    a.go.set()
    await asyncio.wait_for(task, 10)
    assert (await ws["row"](run_id))["status"] == "completed"


@pytest.mark.parametrize(("recovery_on", "handed"), [(True, True), (False, False)])
async def test_the_app_hands_runs_back_when_it_stops_only_with_recovery_on(monkeypatch, recovery_on, handed):
    calls: list[int] = []

    async def fake_hand_back() -> int:
        calls.append(1)
        return 0

    async def idle(deps: Any, every: float) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(recovery, "hand_back_all", fake_hand_back)
    monkeypatch.setattr(recovery, "run_recovery", idle)

    class D:
        settings = make_settings(recovery_enabled=recovery_on, action_log_enabled=True)

    async with recovery_running(D()):  # type: ignore[arg-type]
        pass
    assert bool(calls) == handed


# --- how much one instance takes on ----------------------------------------------------------------


async def settled() -> None:
    """Waits for this instance's recovered runs to finish."""
    if recovery._in_flight:
        await asyncio.wait(set(recovery._in_flight), timeout=10)


async def test_one_instance_carries_on_at_most_its_share_at_once(ws):
    gate = asyncio.Event()

    async def slow(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        if any("functionResponse" in p for c in body["contents"] for p in c["parts"]):
            await gate.wait()
            return say("Wrote the note.")
        return call(("write_file", NOTE))

    runs = [await crashed(ws, WRITER, Model(call(("write_file", NOTE))), "before_intended") for _ in range(5)]
    await stale(ws, *runs)
    deps = ws["deps"](slow, recovery_max_in_flight=2)

    first = await recover_once(deps, background=True)
    assert len(first["runs"]) == 2
    await asyncio.sleep(0.2)
    second = await recover_once(deps, background=True)
    assert second == {"runs": {}, "busy": 2}, "no room until one finishes"

    gate.set()
    await settled()
    third = await recover_once(deps, background=True)
    assert len(third["runs"]) == 2
    await settled()
    assert len((await recover_once(deps, background=True))["runs"]) == 1
    await settled()
    for r in runs:
        assert (await ws["row"](r))["status"] == "completed"
        assert await ws["files"](r) == 1
