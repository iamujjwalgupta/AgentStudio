# ruff: noqa: F811 - pytest fixtures imported from the action-log tests
"""Automatic recovery (Phase 1b stage 6, app/engine/recovery.py), on a real database.

A run is stopped where the process could die (Deps.fault raises Crash, which nothing in the
engine catches); its lease is then made to have run out, as it would after the worker died,
and one recovery pass carries it on from what the database holds. Each test checks that what
the run does in the world (files written, ledger rows marked) happened exactly once.

Covered: a crash before, during and after an action (and after its result was recorded),
outcome checks waiting, answered and stopped, decisions recorded but never acted on, the
lease (live, run out, just started), parents and children, two workers at once, a run that
keeps stopping, and the runs recovery must never touch (the Next.js app's, those started
without the action log)."""

import asyncio
from typing import Any

import pytest

from app.core.config import Settings
from app.engine.orchestrator import advance
from app.engine.outcome_checks import answer_check, write_as_python
from app.engine.recovery import gave_up, recover_once, recovery_running
from app.tools.classes import CLASSES, ToolClass
from tests.conftest import make_settings, needs_db
from tests.test_engine_action_log import (  # noqa: F401 - fixtures
    MARK,
    NOTE,
    WRITER,
    Crash,
    Model,
    crash_at,
    crashed,
    ledger,
    ws,
)
from tests.test_figures import call, say
from tests.test_held_actions import PURPOSE, no_waiting, scratch  # noqa: F401 - fixtures

pytestmark = needs_db

CHECKS = {"outcome_checks_enabled": True}
ONCE = [(1, False, "x"), (2, False, "x"), (3, False, None)]


def writer_model() -> Model:
    return Model(call(("write_file", NOTE)), say("Wrote the note."), say("Wrote the note."))


def as_d(monkeypatch: pytest.MonkeyPatch) -> None:
    """write_file rated D (as before stage 4): stands for a call that cannot be repeated."""
    monkeypatch.setitem(CLASSES, "write_file", ToolClass("internal", "none", "R", True))


async def stale(ws: dict, *run_ids: str) -> None:
    """The worker died a while ago: its lease ran out."""
    for r in run_ids:
        await ws["seed"].sql(
            """update runs set locked_at = now() - interval '10 minutes',
                      started_at = least(started_at, now() - interval '15 minutes') where id = cast(:r as uuid)""",
            r=r,
        )


async def recover(ws: dict, model: Model, **opts: Any) -> dict[str, str]:
    return (await recover_once(ws["deps"](model, **opts)))["runs"]


async def attempts(ws: dict, run_id: str) -> int:
    [(n,)] = await ws["seed"].sql("select recovery_attempts from runs where id = cast(:r as uuid)", r=run_id)
    return n


async def audited(ws: dict, run_id: str) -> list[str]:
    return [
        a
        for (a,) in await ws["seed"].sql(
            "select action from audit_events where entity_id = :r and actor_name = 'Automatic recovery' order by id",
            r=run_id,
        )
    ]


async def backdate_decisions(ws: dict, run_id: str) -> None:
    """The decision was recorded a while ago (past recovery's grace), as python: the database
    refuses any other writer for an outcome check (migration 0008)."""
    await write_as_python(
        ws["deps"](Model()),
        "update approvals set decided_at = now() - interval '5 minutes' where run_id = cast(:r as uuid)"
        " and status <> 'pending'",
        r=run_id,
    )


# --- switched off --------------------------------------------------------------------------


def test_recovery_and_the_switches_it_needs_are_off_by_default():
    # The declared defaults, not this process's environment: the suite also
    # runs with ACTION_LOG_ENABLED=1.
    fields = Settings.model_fields
    switches = ("recovery_enabled", "action_log_enabled", "outcome_checks_enabled", "adk_runtime_enabled")
    assert {k: fields[k].default for k in switches} == dict.fromkeys(switches, False)


@pytest.mark.parametrize(
    ("recovery", "log", "started"),
    [(False, False, False), (True, False, False), (False, True, False), (True, True, True)],
)
async def test_the_worker_runs_only_with_recovery_and_the_action_log_on(monkeypatch, recovery, log, started):
    ran: list[float] = []

    async def worker(_deps: Any, every: float) -> None:
        ran.append(every)

    monkeypatch.setattr("app.engine.recovery.run_recovery", worker)

    class _D:
        settings = make_settings(recovery_enabled=recovery, action_log_enabled=log)

    async with recovery_running(_D()):  # type: ignore[arg-type]
        await asyncio.sleep(0)
    assert bool(ran) is started


async def test_with_the_action_log_off_a_pass_touches_nothing(ws):
    model = writer_model()
    run_id = await crashed(ws, WRITER, model, "before_intended")
    await stale(ws, run_id)
    r = await recover_once(ws["deps"](model, on=False))
    assert "action log is off" in r["skipped"]
    assert (await ws["row"](run_id))["status"] == "running" and await attempts(ws, run_id) == 0


# --- crashes around an action ----------------------------------------------------------------


async def test_a_crash_before_the_action_is_carried_on_and_runs_it_once(ws):
    model = writer_model()
    run_id = await crashed(ws, WRITER, model, "before_intended")
    assert await ws["files"](run_id) == 0
    await stale(ws, run_id)

    assert await recover(ws, model) == {run_id: "resumed"}
    r = await ws["row"](run_id)
    assert (r["status"], r["output"]) == ("completed", "Wrote the note.")
    assert await ws["files"](run_id) == 1
    assert [s for t, c, k, s in await ws["log"](run_id)] == ["done"]
    assert await attempts(ws, run_id) == 1
    assert await audited(ws, run_id) == ["Run carried on after an interruption"]


async def test_a_crash_during_a_repeatable_action_finishes_it_once(ws):
    model = writer_model()
    run_id = await crashed(ws, WRITER, model, "after_intended")  # started, not yet carried out
    assert [s for t, c, k, s in await ws["log"](run_id)] == ["intended"]
    await stale(ws, run_id)
    await recover(ws, model)
    assert (await ws["row"](run_id))["status"] == "completed"
    assert await ws["files"](run_id) == 1


@pytest.mark.parametrize("checks", [False, True], ids=["checks-off", "checks-on"])
async def test_a_crash_during_an_action_that_cannot_be_repeated_never_repeats_it(ws, monkeypatch, checks):
    as_d(monkeypatch)
    model = writer_model()
    run_id = await crashed(ws, WRITER, model, "after_intended")
    await stale(ws, run_id)
    asked = len(model.sent)

    await recover(ws, model, **(CHECKS if checks else {}))

    r = await ws["row"](run_id)
    assert r["status"] == ("awaiting_outcome_check" if checks else "failed")
    assert await ws["files"](run_id) == 0, "not run by recovery: it may have been under way"
    assert len(model.sent) == asked
    assert [s for t, c, k, s in await ws["log"](run_id)] == ["uncertain"]


async def test_a_crash_after_the_action_before_its_result_was_saved_finds_what_it_did(ws):
    model = writer_model()
    run_id = await crashed(ws, WRITER, model, "after_execute")
    assert await ws["files"](run_id) == 1
    await stale(ws, run_id)
    await recover(ws, model)
    assert (await ws["row"](run_id))["status"] == "completed"
    assert await ws["files"](run_id) == 1, "found, not written again"


async def test_a_crash_after_the_result_was_recorded_answers_from_the_log(ws):
    model = writer_model()
    run_id = await crashed(ws, WRITER, model, "after_done")
    await stale(ws, run_id)
    await recover(ws, model)
    assert (await ws["row"](run_id))["status"] == "completed"
    assert await ws["files"](run_id) == 1


async def test_a_crash_during_recovery_is_recovered_in_turn(ws):
    model = writer_model()
    run_id = await crashed(ws, WRITER, model, "before_intended")
    await stale(ws, run_id)
    with pytest.raises(Crash):
        await recover_once(ws["deps"](model, fault=crash_at("after_execute")))
    assert await ws["files"](run_id) == 1
    await stale(ws, run_id)
    await recover(ws, model)
    assert (await ws["row"](run_id))["status"] == "completed"
    assert await ws["files"](run_id) == 1
    assert await attempts(ws, run_id) == 2


# --- an approved action that cannot be repeated, and outcome checks -------------------------------


async def held_ledger_run(ws: dict, ledger: dict, model: Model) -> str:
    run_id = await ws["start"](ledger, model)
    assert (await ws["row"](run_id))["status"] == "awaiting_approval"
    await ws["seed"].sql(
        "update approvals set status = 'approved', decided_at = now(), decided_by = cast(:u as uuid)"
        " where run_id = cast(:r as uuid) and status = 'pending'",
        r=run_id,
        u=ws["ann"]["id"],
    )
    return run_id


def ledger_model() -> Model:
    return Model(call(("sql_execute", {"sql": MARK, "purpose": PURPOSE})), say("Marked."), say("Marked."))


async def test_a_decision_recorded_but_never_acted_on_is_carried_out_once(ws, ledger, scratch):
    model = ledger_model()
    run_id = await held_ledger_run(ws, ledger, model)  # the request that decided it died here
    assert await recover(ws, model) == {}, "within the grace period the decision's own request carries it on"
    await backdate_decisions(ws, run_id)

    assert await recover(ws, model) == {run_id: "resumed"}
    assert (await ws["row"](run_id))["status"] == "completed"
    assert await scratch() == ONCE
    assert await audited(ws, run_id) == ["Run carried on after its decision"]


async def asked(ws: dict, ledger: dict, model: Model) -> str:
    """The approved SQL write ran, the worker died before recording it, and recovery asked."""
    from app.engine.orchestrator import resume_after_approvals

    run_id = await held_ledger_run(ws, ledger, model)
    with pytest.raises(Crash):
        await resume_after_approvals(ws["deps"](model, fault=crash_at("after_execute")), run_id, ws["user"])
    await stale(ws, run_id)
    await recover(ws, model, **CHECKS)
    assert (await ws["row"](run_id))["status"] == "awaiting_outcome_check"
    return run_id


async def check_of_run(ws: dict, run_id: str) -> str:
    [(cid,)] = await ws["seed"].sql(
        "select id::text from approvals where run_id = cast(:r as uuid) and kind = 'outcome_check'", r=run_id
    )
    return cid


async def test_a_run_waiting_for_an_answer_is_left_waiting(ws, ledger, scratch):
    model = ledger_model()
    run_id = await asked(ws, ledger, model)
    sent = len(model.sent)
    assert await recover(ws, model, **CHECKS) == {}
    assert (await ws["row"](run_id))["status"] == "awaiting_outcome_check"
    assert len(model.sent) == sent and await scratch() == ONCE
    [(n,)] = await ws["seed"].sql(
        "select count(*) from approvals where run_id = cast(:r as uuid) and kind = 'outcome_check'", r=run_id
    )
    assert n == 1, "nobody asked twice"


@pytest.mark.parametrize(
    ("answer", "status", "marks", "log"),
    [
        ("happened", "completed", "x", "confirmed_done"),
        ("did_not_happen", "completed", "xx", "done"),
        ("stop", "cancelled", "x", "uncertain"),
    ],
)
async def test_an_answer_recorded_but_never_acted_on_is_acted_on_once(ws, ledger, scratch, answer, status, marks, log):
    model = ledger_model()
    run_id = await asked(ws, ledger, model)
    # The answer is recorded; the request that recorded it dies before carrying the run on.
    await answer_check(
        ws["deps"](model), check_id=await check_of_run(ws, run_id), org_id=ws["ann"]["org"], answer=answer,
        comment="Checked the ledger.", user=ws["user"],
    )  # fmt: skip
    await backdate_decisions(ws, run_id)

    assert await recover(ws, model, **CHECKS) == {run_id: "resumed"}
    r = await ws["row"](run_id)
    assert r["status"] == status, r["error"]
    # As answered: not repeated, repeated once (the person said it had not happened), or stopped.
    assert await scratch() == [(1, False, marks), (2, False, marks), (3, False, None)]
    assert [s for t, c, k, s in await ws["log"](run_id)] == [log]
    if answer == "stop":
        assert r["error"].startswith("Stopped by Ann at an outcome check")
    # And a second pass finds nothing left to do.
    assert await recover(ws, model, **CHECKS) == {}


# --- the lease -----------------------------------------------------------------------------------


async def test_a_run_whose_lease_is_live_is_not_taken_over(ws):
    model = writer_model()
    run_id = await crashed(ws, WRITER, model, "before_intended")
    # Started long ago, but its worker renewed the lease a moment ago: still alive.
    await ws["seed"].sql(
        "update runs set started_at = now() - interval '1 hour', locked_at = now() where id = cast(:r as uuid)",
        r=run_id,
    )
    assert await recover(ws, model) == {}
    await stale(ws, run_id)
    assert await recover(ws, model) == {run_id: "resumed"}
    assert await ws["files"](run_id) == 1


async def test_a_run_just_started_and_not_yet_claimed_is_left_to_its_starter(ws):
    model = writer_model()
    run_id = await crashed(ws, WRITER, model, "before_intended")
    await ws["seed"].sql("update runs set locked_at = null, started_at = now() where id = cast(:r as uuid)", r=run_id)
    assert await recover(ws, model) == {}
    await ws["seed"].sql(
        "update runs set started_at = now() - interval '10 minutes' where id = cast(:r as uuid)", r=run_id
    )
    assert await recover(ws, model) == {run_id: "resumed"}


# --- parents and children ------------------------------------------------------------------------

CHILD = {**WRITER, "name": "Child writer"}
PARENT = {**WRITER, "name": "Delegator", "tools": [{"id": "invoke_agent", "gate": "auto"}]}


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
    """A parent and the child it delegated to, both stopped while the child was writing."""
    await ws["seed"].agent(ws["ann"]["org"], "Child writer", spec=CHILD)
    parent = await crashed(ws, PARENT, model, "after_execute")
    [(child,)] = await ws["seed"].sql("select id::text from runs where parent_run_id = cast(:r as uuid)", r=parent)
    return parent, child


async def finished_once(ws: dict, parent: str, child: str, model: Model) -> None:
    assert (await ws["row"](parent))["status"] == "completed"
    assert (await ws["row"](child))["status"] == "completed"
    [(n,)] = await ws["seed"].sql("select count(*) from runs where parent_run_id = cast(:r as uuid)", r=parent)
    assert n == 1, "no second child"
    assert await ws["files"](child) == 1, "the child wrote its file once"
    assert model.replies == []


async def test_a_parent_and_child_stopped_together_are_carried_on_by_the_parent(ws):
    model = family_model()
    parent, child = await family(ws, model)
    await stale(ws, parent, child)

    assert await recover(ws, model) == {parent: "resumed"}, "the child is left to its parent"
    await finished_once(ws, parent, child, model)
    assert (await attempts(ws, parent), await attempts(ws, child)) == (1, 0)


async def test_a_parent_waits_while_its_child_is_still_being_worked_on(ws):
    model = family_model()
    parent, child = await family(ws, model)
    await stale(ws, parent)
    await ws["seed"].sql("update runs set locked_at = now() where id = cast(:r as uuid)", r=child)
    assert await recover(ws, model) == {}, "the child's worker may still be alive"

    await stale(ws, child)
    assert await recover(ws, model) == {parent: "resumed"}
    await finished_once(ws, parent, child, model)


async def test_a_parent_that_reaches_a_child_still_held_is_put_down_not_told_it_is_running(ws):
    model = family_model()
    parent, child = await family(ws, model)
    await stale(ws, parent)
    await ws["seed"].sql("update runs set locked_at = now() where id = cast(:r as uuid)", r=child)
    sent = len(model.sent)

    # Carried on directly (as a worker that took it before the child's lease was seen).
    await ws["lease_runs_out"](parent)
    await advance(ws["deps"](model), parent, ws["user"])

    r = await ws["row"](parent)
    assert r["status"] == "running" and "turn" in r["state"], "put down where it was"
    [(locked,)] = await ws["seed"].sql("select locked_at from runs where id = cast(:r as uuid)", r=parent)
    assert locked is None, "its lease given up"
    assert len(model.sent) == sent, "the model was not told anything"
    assert [(t, s) for t, c, k, s in await ws["log"](parent)] == [("invoke_agent", "intended")]
    assert await attempts(ws, parent) == 0

    await stale(ws, child)
    await ws["seed"].sql("update runs set started_at = now() - interval '1 hour' where id = cast(:r as uuid)", r=parent)
    assert await recover(ws, model) == {parent: "resumed"}
    await finished_once(ws, parent, child, model)


async def test_a_child_whose_parent_has_ended_is_carried_on_by_itself(ws):
    model = Model(
        call(("invoke_agent", {"agent": "Child writer", "input": "Write the note."})),
        call(("write_file", NOTE)),
        say("Child wrote it."),
        say("Child wrote it."),
    )
    parent, child = await family(ws, model)
    await ws["seed"].sql("update runs set status = 'failed', locked_at = null where id = cast(:r as uuid)", r=parent)
    await stale(ws, child)
    assert await recover(ws, model) == {child: "resumed"}
    assert (await ws["row"](child))["status"] == "completed"
    assert await ws["files"](child) == 1


# --- several workers, and a run that keeps stopping -----------------------------------------------


async def test_two_workers_recovering_at_once_carry_a_run_on_once(ws):
    model = writer_model()
    run_id = await crashed(ws, WRITER, model, "before_intended")
    await stale(ws, run_id)
    sent = len(model.sent)

    first, second = await asyncio.gather(recover(ws, model), recover(ws, model))

    outcomes = sorted([*first.values(), *second.values()])
    assert outcomes in (["resumed"], ["resumed", "taken"]), outcomes
    assert (await ws["row"](run_id))["status"] == "completed"
    assert await ws["files"](run_id) == 1
    assert len(await ws["log"](run_id)) == 1
    assert await attempts(ws, run_id) == 1
    assert len(model.sent) == sent + 2, "the model was asked as for one run"


async def test_two_workers_and_a_family_carry_each_on_once(ws):
    model = family_model()
    parent, child = await family(ws, model)
    await stale(ws, parent, child)
    await asyncio.gather(recover(ws, model), recover(ws, model), recover(ws, model))
    await finished_once(ws, parent, child, model)


async def test_a_run_that_keeps_stopping_is_ended_not_retried_for_ever(ws):
    model = writer_model()
    run_id = await crashed(ws, WRITER, model, "before_intended")
    await ws["seed"].sql("update runs set recovery_attempts = 3 where id = cast(:r as uuid)", r=run_id)
    await stale(ws, run_id)
    sent = len(model.sent)

    assert await recover(ws, model) == {run_id: "ended"}
    r = await ws["row"](run_id)
    assert (r["status"], r["error"]) == ("failed", gave_up(3))
    assert await ws["files"](run_id) == 0 and len(model.sent) == sent
    assert await audited(ws, run_id) == ["Run ended after repeated interruptions"]


# --- runs recovery never touches -----------------------------------------------------------------


async def test_runs_not_started_with_the_action_log_are_never_touched(ws):
    """The Next.js app's runs on a shared database, and runs started with the log off: their
    last turn may not be saved, so carrying them on could repeat what they did."""
    model = writer_model()
    off = await crashed(ws, WRITER, writer_model(), "before_intended")  # started with the log on...
    await ws["seed"].sql("update runs set resumable = false where id = cast(:r as uuid)", r=off)  # ...or not
    legacy = await ws["seed"].run(
        ws["ann"]["org"], await ws["seed"].agent(ws["ann"]["org"], "Legacy"), status="running"
    )
    await stale(ws, off, legacy)

    assert await recover(ws, model) == {}
    for r in (off, legacy):
        assert (await ws["row"](r))["status"] == "running" and await attempts(ws, r) == 0


async def test_whether_a_run_is_resumable_is_decided_when_it_starts(ws):
    model = Model(say("Done."), say("Done."), say("Done."), say("Done."))
    on = await ws["start"](WRITER, model, on=True)
    off = await ws["start"](WRITER, model, on=False)
    rows = dict(
        await ws["seed"].sql("select id::text, resumable from runs where id = any(cast(:ids as uuid[]))", ids=[on, off])
    )
    assert (rows[on], rows[off]) == (True, False)


@pytest.mark.parametrize(
    ("log", "extra", "expected"),
    [
        (True, {}, True),
        (False, {}, False),
        (True, {"runtime": "classic"}, True),
        (True, {"runtime": "adk"}, True),  # carried on from its stored session
        (False, {"runtime": "adk"}, False),
        (True, {"swarm": {"enabled": True, "workers": ["a"]}}, False),  # a team keeps no turn
        (True, {"swarm": {"enabled": False}}, True),
    ],
)
def test_only_single_agent_runs_with_the_log_are_resumable(log, extra, expected):
    from app.engine.orchestrator import resumable

    class _D:
        settings = make_settings(action_log_enabled=log)

    assert resumable(_D(), {**WRITER, **extra}) is expected  # type: ignore[arg-type]


async def test_a_suspended_workspaces_runs_wait_until_it_is_opened_again(ws):
    model = writer_model()
    run_id = await crashed(ws, WRITER, model, "before_intended")
    await stale(ws, run_id)
    org = "(select org_id from runs where id = cast(:r as uuid))"
    await ws["seed"].sql(f"insert into org_controls (org_id, suspended_at) values ({org}, now())", r=run_id)
    assert await recover(ws, model) == {}
    assert await ws["files"](run_id) == 0 and await attempts(ws, run_id) == 0
    await ws["seed"].sql(f"delete from org_controls where org_id = {org}", r=run_id)
    assert await recover(ws, model) == {run_id: "resumed"}
