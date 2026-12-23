# ruff: noqa: F811 - pytest fixtures imported from the action-log tests
"""The ADK runtime on the shared action layer, on a real database (workstream A).

The same guarantees as classic (tests/test_engine_action_log.py, tests/test_recovery.py), for
agents whose spec says `"runtime": "adk"`: ADK drives the run, through google-adk's Runner,
against the stood-in model; every side-effecting call goes through the action log under the
per-call idempotency classes; a run stopped where the process could die (Deps.fault raises
Crash, which nothing catches) is carried on by recovery from what the database holds, with
nothing done twice; a call that cannot be repeated waits for an outcome check or fails closed;
the lease is checked at every step boundary (a worker that lost the run writes nothing more);
a cancelled run stops at its next boundary; a process being stopped hands its runs back.
"""

import asyncio
import uuid
from typing import Any

import httpx
import pytest

from app.engine import orchestrator
from app.engine.orchestrator import (
    CANCELLED,
    advance,
    hand_back_all,
    request_cancel,
    resume_after_approvals,
)
from app.engine.outcome_checks import answer_check
from app.engine.runtime_choice import ADK_OFF
from tests.conftest import needs_db
from tests.test_engine_action_log import (  # noqa: F401 - fixtures
    MARK,
    NOTE,
    WRITER,
    Crash,
    Model,
    crash_at,
    ledger,
    ws,
)
from tests.test_figures import call, say
from tests.test_held_actions import PURPOSE, no_waiting, scratch  # noqa: F401 - fixtures
from tests.test_recovery import CHECKS, ONCE, as_d, attempts, audited, check_of_run, stale

pytestmark = needs_db

ADK = {"adk_runtime_enabled": True}
ADK_WRITER = {**WRITER, "runtime": "adk"}
KILL_POINTS = ("before_intended", "after_intended", "after_execute", "after_done")
UNTOUCHED = [(1, False, None), (2, False, None), (3, False, None)]


def writer_model() -> Model:
    return Model(call(("write_file", NOTE)), say("Wrote the note."), say("Wrote the note."))


def ledger_model() -> Model:
    return Model(call(("sql_execute", {"sql": MARK, "purpose": PURPOSE})), say("Marked."), say("Marked."))


async def start(ws: dict, spec: dict, model: Model, **opts: Any) -> str:
    return await ws["start"](spec, model, **ADK, **opts)


async def crashed(ws: dict, spec: dict, model: Model, point: str, **opts: Any) -> str:
    with pytest.raises(Crash) as e:
        await start(ws, spec, model, fault=crash_at(point), **opts)
    return str(e.value)


async def recover(ws: dict, model: Model, **opts: Any) -> dict[str, str]:
    from app.engine.recovery import recover_once

    return (await recover_once(ws["deps"](model, **ADK, **opts)))["runs"]


async def events(ws: dict, run_id: str) -> int:
    [(n,)] = await ws["seed"].sql("select count(*) from adk_events where session_id = :r", r=run_id)
    return n


async def run_of(ws: dict, run_id: str) -> dict:
    [(resumable, owner, locked, cancel)] = await ws["seed"].sql(
        """select resumable, lease_owner::text, locked_at, cancel_requested_at from runs
            where id = cast(:r as uuid)""",
        r=run_id,
    )
    return {"resumable": resumable, "owner": owner, "locked": locked, "cancel": cancel}


# --- an ADK run on the action log ---------------------------------------------------------------


async def test_an_adk_run_carries_out_its_actions_through_the_log(ws):
    run_id = await start(ws, ADK_WRITER, writer_model())
    r = await ws["row"](run_id)
    assert r["status"] == "completed", r["error"]
    assert r["state"]["runtime"] == "adk"
    assert await ws["files"](run_id) == 1
    [(tool, call_id, key, state)] = await ws["log"](run_id)
    assert (tool, state) == ("write_file", "done") and call_id.startswith("gm_")
    assert (await run_of(ws, run_id))["resumable"] is True


async def test_an_adk_run_records_the_steps_a_classic_run_records(ws):
    classic = await ws["start"](WRITER, writer_model(), **ADK)
    adk = await start(ws, ADK_WRITER, writer_model())
    assert await ws["steps"](adk) == await ws["steps"](classic)


async def test_without_the_action_log_switch_an_adk_run_still_logs_but_is_not_resumable(ws):
    run_id = await start(ws, ADK_WRITER, writer_model(), on=False)
    assert (await ws["row"](run_id))["status"] == "completed"
    assert [s for _t, _c, _k, s in await ws["log"](run_id)] == ["done"]
    assert (await run_of(ws, run_id))["resumable"] is False


# --- crashes around an action: recovery carries the run on, nothing twice ----------------------


@pytest.mark.parametrize("point", KILL_POINTS)
async def test_a_crash_at_any_point_is_carried_on_and_the_action_happens_once(ws, point):
    model = writer_model()
    run_id = await crashed(ws, ADK_WRITER, model, point)
    assert (await ws["row"](run_id))["status"] == "running"
    await stale(ws, run_id)

    assert await recover(ws, model) == {run_id: "resumed"}

    r = await ws["row"](run_id)
    assert r["status"] == "completed", r["error"]
    assert await ws["files"](run_id) == 1, "written once, whatever point the process died at"
    assert [s for _t, _c, _k, s in await ws["log"](run_id)] == ["done"]
    assert await audited(ws, run_id) == ["Run carried on after an interruption"]
    assert await attempts(ws, run_id) == 1
    # And a second pass finds nothing left to do.
    assert await recover(ws, model) == {}


async def test_a_crash_before_the_first_event_starts_the_run_again(ws, monkeypatch):
    """The process died after the run was recorded and before ADK wrote anything."""
    from app.adk import runtime

    async def die(*_a: Any, **_k: Any) -> None:
        raise Crash("before the session")

    model = writer_model()
    monkeypatch.setattr(runtime, "_drive", die)
    with pytest.raises(Crash):
        await start(ws, ADK_WRITER, model)
    monkeypatch.undo()
    [(run_id,)] = await ws["seed"].sql("select id::text from runs order by started_at desc limit 1")
    assert await events(ws, run_id) == 0
    await stale(ws, run_id)
    assert await recover(ws, model) == {run_id: "resumed"}
    assert (await ws["row"](run_id))["status"] == "completed"
    assert await ws["files"](run_id) == 1


@pytest.mark.parametrize("checks", [False, True])
async def test_a_call_that_cannot_be_repeated_is_asked_about_or_fails_closed(ws, monkeypatch, checks):
    as_d(monkeypatch)
    model = writer_model()
    run_id = await crashed(ws, ADK_WRITER, model, "after_intended")
    await stale(ws, run_id)
    asked = len(model.sent)

    await recover(ws, model, **(CHECKS if checks else {}))

    r = await ws["row"](run_id)
    assert r["status"] == ("awaiting_outcome_check" if checks else "failed")
    if not checks:
        assert "may already have been carried out" in r["error"]
    assert await ws["files"](run_id) == 0, "not run by recovery: it may have been under way"
    assert len(model.sent) == asked, "the model is not asked again"
    assert [s for _t, _c, _k, s in await ws["log"](run_id)] == ["uncertain"]


@pytest.mark.parametrize(
    ("answer", "status", "files", "log"),
    [
        ("happened", "completed", 0, "confirmed_done"),
        ("did_not_happen", "completed", 1, "done"),
        ("stop", "cancelled", 0, "uncertain"),
    ],
)
async def test_an_answered_outcome_check_carries_the_adk_run_on_as_answered(
    ws, monkeypatch, answer, status, files, log
):
    from app.engine.orchestrator import resume_after_outcome_check, stop_at_outcome_check

    as_d(monkeypatch)
    model = writer_model()
    run_id = await crashed(ws, ADK_WRITER, model, "after_intended")
    await stale(ws, run_id)
    await recover(ws, model, **CHECKS)
    deps = ws["deps"](model, **ADK, **CHECKS)
    await answer_check(
        deps, check_id=await check_of_run(ws, run_id), org_id=ws["ann"]["org"], answer=answer,
        comment="Checked the folder.", user=ws["user"],
    )  # fmt: skip
    if answer == "stop":
        await stop_at_outcome_check(deps, run_id, ws["user"], "Write a file")
    else:
        await resume_after_outcome_check(deps, run_id, ws["user"])

    r = await ws["row"](run_id)
    assert r["status"] == status, r["error"]
    assert await ws["files"](run_id) == files, "repeated only when a person said it had not happened"
    assert [s for _t, _c, _k, s in await ws["log"](run_id)] == [log]


async def test_with_adk_switched_off_recovery_fails_the_run_with_the_reason(ws):
    model = writer_model()
    run_id = await crashed(ws, ADK_WRITER, model, "before_intended")
    await stale(ws, run_id)
    from app.engine.recovery import recover_once

    assert (await recover_once(ws["deps"](model)))["runs"] == {run_id: "resumed"}
    r = await ws["row"](run_id)
    assert (r["status"], r["error"]) == ("failed", ADK_OFF)
    assert await ws["files"](run_id) == 0


# --- approvals ---------------------------------------------------------------------------------


async def held(ws: dict, ledger: dict, model: Model, **opts: Any) -> str:
    run_id = await start(ws, {**ledger, "runtime": "adk"}, model, **opts)
    r = await ws["row"](run_id)
    assert r["status"] == "awaiting_approval", r["error"]
    await ws["seed"].sql(
        "update approvals set status = 'approved', decided_at = now(), decided_by = cast(:u as uuid)"
        " where run_id = cast(:r as uuid) and status = 'pending'",
        r=run_id,
        u=ws["ann"]["id"],
    )
    return run_id


@pytest.mark.parametrize("mechanism", ["confirmation", "long_running"])
async def test_an_approved_action_is_carried_out_once_through_the_log(ws, ledger, scratch, monkeypatch, mechanism):
    monkeypatch.setenv("ADK_APPROVAL", mechanism)
    model = ledger_model()
    run_id = await held(ws, ledger, model)
    [(tool_use_id,)] = await ws["seed"].sql(
        "select tool_use_id from approvals where run_id = cast(:r as uuid)", r=run_id
    )

    await resume_after_approvals(ws["deps"](model, **ADK), run_id, ws["user"])

    r = await ws["row"](run_id)
    assert r["status"] == "completed", r["error"]
    assert await scratch() == ONCE
    [(tool, call_id, _k, state)] = await ws["log"](run_id)
    assert (tool, call_id, state) == ("sql_execute", tool_use_id, "done")


@pytest.mark.parametrize("point", ["after_intended", "after_execute"])
async def test_a_crash_while_an_approved_action_runs_is_never_repeated_blind(ws, ledger, scratch, point):
    model = ledger_model()
    run_id = await held(ws, ledger, model)
    with pytest.raises(Crash):
        await resume_after_approvals(ws["deps"](model, **ADK, fault=crash_at(point)), run_id, ws["user"])
    await stale(ws, run_id)

    await recover(ws, model, **CHECKS)

    assert (await ws["row"](run_id))["status"] == "awaiting_outcome_check"
    # Not repeated: changed once if it had run when the process died, not at all otherwise.
    assert await scratch() == (ONCE if point == "after_execute" else UNTOUCHED)
    [(n,)] = await ws["seed"].sql(
        "select count(*) from approvals where run_id = cast(:r as uuid) and kind = 'action'", r=run_id
    )
    assert n == 1, "nobody is asked to approve it again"

    # "It happened": the run carries on without running it again.
    from app.engine.orchestrator import resume_after_outcome_check

    deps = ws["deps"](model, **ADK, **CHECKS)
    await answer_check(
        deps, check_id=await check_of_run(ws, run_id), org_id=ws["ann"]["org"], answer="happened",
        comment=None, user=ws["user"],
    )  # fmt: skip
    await resume_after_outcome_check(deps, run_id, ws["user"])
    assert (await ws["row"](run_id))["status"] == "completed"
    assert [s for _t, _c, _k, s in await ws["log"](run_id)] == ["confirmed_done"]


async def test_a_held_call_run_again_after_a_crash_is_not_asked_about_twice(ws, ledger, scratch):
    """The process died after the approval was asked for and before the run was paused."""
    from app.adk import runtime

    model = ledger_model()
    real_pause = runtime._pause

    async def die(*_a: Any, **_k: Any) -> None:
        raise Crash("before the pause")

    runtime._pause = die  # type: ignore[assignment]
    try:
        with pytest.raises(Crash):
            await start(ws, {**ledger, "runtime": "adk"}, model)
    finally:
        runtime._pause = real_pause  # type: ignore[assignment]
    [(run_id,)] = await ws["seed"].sql("select id::text from runs order by started_at desc limit 1")
    assert (await ws["row"](run_id))["status"] == "running"
    await stale(ws, run_id)

    assert await recover(ws, model) == {run_id: "resumed"}

    assert (await ws["row"](run_id))["status"] == "awaiting_approval"
    [(n,)] = await ws["seed"].sql("select count(*) from approvals where run_id = cast(:r as uuid)", r=run_id)
    assert n == 1, "the request made before the crash stands"
    assert await scratch() == UNTOUCHED


# --- cancel ------------------------------------------------------------------------------------


class SideEffectModel(Model):
    """A model that does something (async) when request `at` arrives, before answering it."""

    def __init__(self, at: int, effect: Any, *replies: httpx.Response) -> None:
        super().__init__(*replies)
        self.at = at
        self.effect = effect

    async def __call__(self, req: httpx.Request) -> httpx.Response:  # type: ignore[override]
        if len(self.sent) == self.at:
            await self.effect()
        return super().__call__(req)


async def latest_run(ws: dict) -> str:
    [(run_id,)] = await ws["seed"].sql("select id::text from runs order by started_at desc limit 1")
    return run_id


async def test_a_cancelled_adk_run_stops_at_its_next_step_and_carries_out_nothing_more(ws):
    async def cancel() -> None:
        await request_cancel(ws["deps"](Model(), **ADK), await latest_run(ws))

    model = SideEffectModel(0, cancel, call(("write_file", NOTE)), say("Wrote the note."))
    run_id = await start(ws, ADK_WRITER, model)

    r = await ws["row"](run_id)
    assert (r["status"], r["error"]) == ("cancelled", CANCELLED)
    assert await ws["files"](run_id) == 0, "stopped before the call the model asked for"
    assert await ws["log"](run_id) == []
    assert len(model.sent) == 1


async def test_cancelling_an_adk_run_waiting_for_approval_withdraws_the_request(ws, ledger, scratch):
    run_id = await start(ws, {**ledger, "runtime": "adk"}, ledger_model())
    assert (await ws["row"](run_id))["status"] == "awaiting_approval"
    assert await request_cancel(ws["deps"](Model(), **ADK), run_id) == "cancelled"
    [(status, comment)] = await ws["seed"].sql(
        "select status, comment from approvals where run_id = cast(:r as uuid)", r=run_id
    )
    assert (status, comment) == ("rejected", "cancelled")
    assert await scratch() == UNTOUCHED


# --- the lease ---------------------------------------------------------------------------------


async def test_a_worker_that_lost_the_run_writes_nothing_more(ws):
    async def taken_over() -> None:
        await ws["seed"].sql(
            "update runs set lease_owner = cast(:o as uuid) where id = cast(:r as uuid)",
            o=str(uuid.uuid4()),
            r=await latest_run(ws),
        )

    model = SideEffectModel(0, taken_over, call(("write_file", NOTE)), say("Wrote the note."))
    run_id = await start(ws, ADK_WRITER, model)

    r = await ws["row"](run_id)
    assert r["status"] == "running", "left to the worker that holds it now"
    assert await ws["files"](run_id) == 0 and await ws["log"](run_id) == []
    # The model's reply was not saved into the session the other worker carries on.
    assert await events(ws, run_id) == 1, "only the first message, written before the takeover"


async def test_a_run_another_worker_holds_is_not_driven(ws):
    model = writer_model()
    run_id = await crashed(ws, ADK_WRITER, model, "before_intended")
    # Its lease is live: a second advance() (a duplicate dispatch) leaves it alone.
    await ws["seed"].sql("update runs set locked_at = now() where id = cast(:r as uuid)", r=run_id)
    sent = len(model.sent)
    await advance(ws["deps"](model, **ADK), run_id, ws["user"])
    assert len(model.sent) == sent and (await ws["row"](run_id))["status"] == "running"


async def test_a_process_being_stopped_hands_its_adk_runs_back(ws):
    entered, release = asyncio.Event(), asyncio.Event()

    async def wait() -> None:
        entered.set()
        await release.wait()

    model = SideEffectModel(0, wait, call(("write_file", NOTE)), say("Wrote the note."), say("Wrote the note."))
    deps = ws["deps"](model, **ADK)
    agent = await ws["seed"].agent(ws["ann"]["org"], "Note writer", spec=ADK_WRITER)
    from app.engine.orchestrator import start_run

    # Started in the background, as a request starts it; held at its first model call.
    run_id = await start_run(
        deps, org_id=ws["ann"]["org"], agent_id=agent, spec=ADK_WRITER, version=1, input="Go.", user=ws["user"]
    )
    await asyncio.wait_for(entered.wait(), 10)

    assert await hand_back_all(seconds=5) == 1

    run = await run_of(ws, run_id)
    assert run["owner"] is None, "given up"
    assert (await ws["row"](run_id))["status"] == "running"
    assert await events(ws, run_id) == 1
    release.set()
    # Recovery takes it over once the lease the hand-back left runs out.
    await stale(ws, run_id)
    model.at = -1
    assert await recover(ws, model) == {run_id: "resumed"}
    assert (await ws["row"](run_id))["status"] == "completed"
    assert await ws["files"](run_id) == 1


@pytest.mark.parametrize("closing", ["as a caller that stopped early", "by a plain cancel"])
async def test_a_run_stopped_during_an_action_leaves_it_open_and_does_it_once(ws, monkeypatch, closing):
    # Handed back while an action is under way. ADK would answer that call "aborted" if it sealed
    # the invocation: the run is closed so that it does not (runtime.CLOSED_EARLY, private to
    # ADK), and the session store refuses ADK's abort events anyway (sessions.ABORTED), so a
    # later ADK without that private name, stopping by a plain cancel, is just as safe.
    from app.adk import actions as adk_actions
    from app.adk import runtime

    if closing == "by a plain cancel":
        monkeypatch.setattr(runtime, "CLOSED_EARLY", None)
    entered, release = asyncio.Event(), asyncio.Event()
    real = adk_actions.perform

    async def held_first(*a: Any, **kw: Any) -> Any:
        if not entered.is_set():
            entered.set()
            await release.wait()
        return await real(*a, **kw)

    monkeypatch.setattr(adk_actions, "perform", held_first)
    model = writer_model()
    deps = ws["deps"](model, **ADK)
    agent = await ws["seed"].agent(ws["ann"]["org"], "Note writer", spec=ADK_WRITER)
    from app.engine.orchestrator import start_run

    run_id = await start_run(
        deps, org_id=ws["ann"]["org"], agent_id=agent, spec=ADK_WRITER, version=1, input="Go.", user=ws["user"]
    )
    await asyncio.wait_for(entered.wait(), 10)

    assert await hand_back_all(seconds=5) == 1

    # The message and the model's call: no "aborted" answer, no abort marker.
    assert await events(ws, run_id) == 2
    [(aborted,)] = await ws["seed"].sql(
        "select count(*) from adk_events where session_id = :r and event->>'error_code' is not null", r=run_id
    )
    assert aborted == 0
    release.set()
    await stale(ws, run_id)
    assert await recover(ws, model) == {run_id: "resumed"}
    r = await ws["row"](run_id)
    assert r["status"] == "completed", r["error"]
    assert await ws["files"](run_id) == 1, "the action under way is carried out once"
    assert [s for _t, _c, _k, s in await ws["log"](run_id)] == ["done"]


# --- parents and children (invoke_agent) -------------------------------------------------------

ADK_CHILD = {**ADK_WRITER, "name": "Child writer"}
ADK_PARENT = {**ADK_WRITER, "name": "Delegator", "tools": [{"id": "invoke_agent", "gate": "auto"}]}


def family_model() -> Model:
    return Model(
        call(("invoke_agent", {"agent": "Child writer", "input": "Write the note."})),  # parent
        call(("write_file", NOTE)),  # child: stops after writing
        say("Child wrote it."),  # child, carried on
        say("Child wrote it."),
        say("The child wrote the note."),  # parent, carried on
        say("The child wrote the note."),
    )


async def family(ws: dict, model: Model) -> tuple[str, str]:
    """An ADK parent and the ADK child it delegated to, both stopped while the child was writing."""
    await ws["seed"].agent(ws["ann"]["org"], "Child writer", spec=ADK_CHILD)
    parent = await crashed(ws, ADK_PARENT, model, "after_execute")
    [(child,)] = await ws["seed"].sql("select id::text from runs where parent_run_id = cast(:r as uuid)", r=parent)
    return parent, child


async def finished_once(ws: dict, parent: str, child: str, model: Model) -> None:
    assert (await ws["row"](parent))["status"] == "completed", (await ws["row"](parent))["error"]
    assert (await ws["row"](child))["status"] == "completed", (await ws["row"](child))["error"]
    [(n,)] = await ws["seed"].sql("select count(*) from runs where parent_run_id = cast(:r as uuid)", r=parent)
    assert n == 1, "no second child"
    assert await ws["files"](child) == 1, "the child wrote its file once"
    assert model.replies == []


async def test_an_adk_parent_and_child_stopped_together_are_carried_on_by_the_parent(ws):
    model = family_model()
    parent, child = await family(ws, model)
    await stale(ws, parent, child)

    assert await recover(ws, model) == {parent: "resumed"}, "the child is left to its parent"
    await finished_once(ws, parent, child, model)
    assert (await attempts(ws, parent), await attempts(ws, child)) == (1, 0)


async def test_an_adk_parent_that_reaches_a_child_still_held_waits_for_it(ws):
    model = family_model()
    parent, child = await family(ws, model)
    await stale(ws, parent)
    await ws["seed"].sql("update runs set locked_at = now() where id = cast(:r as uuid)", r=child)
    sent = len(model.sent)

    # Carried on directly (as a worker that took it before the child's lease was seen).
    await ws["lease_runs_out"](parent)
    await advance(ws["deps"](model, **ADK), parent, ws["user"])

    row = await ws["row"](parent)
    assert (row["status"], row["state"]["waitingOn"]) == ("awaiting_approval", [child]), "it waits where it was"
    assert (await run_of(ws, parent))["locked"] is None, "its lease given up"
    assert len(model.sent) == sent, "the model was not told anything"
    assert [(t, s) for t, _c, _k, s in await ws["log"](parent)] == [("invoke_agent", "intended")]
    assert await recover(ws, model) == {}, "nothing to carry on while the child is held"

    # The child's worker dies: the child is carried on, and the parent goes on once it has ended.
    await stale(ws, child)
    await ws["seed"].sql("update runs set started_at = now() - interval '1 hour' where id = cast(:r as uuid)", r=parent)
    assert await recover(ws, model) == {child: "resumed"}
    while tasks := [t for t in orchestrator._running if not t.done()]:
        await asyncio.wait(tasks, timeout=20)
    await finished_once(ws, parent, child, model)
