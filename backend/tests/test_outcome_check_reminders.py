# ruff: noqa: F811 - pytest fixtures imported from other test modules
"""Reminders for an unanswered outcome check (UX D3; app/engine/outcome_checks.py): the
approvers are reminded 4 hours after it was asked, then daily, while the run waits on it.
They go through the workspace's approval-waiting notifications, so its choice of channels
(or none) holds; each is recorded on the check as it is claimed, so a reminder is sent once
however many instances look for it."""

import asyncio
from typing import Any

import pytest

from app.engine import outcome_checks
from app.engine.orchestrator import request_cancel
from app.engine.outcome_checks import answer_check, remind_due, reminders_running, write_as_python
from tests.conftest import needs_db
from tests.test_engine_action_log import NOTE, Model, ws  # noqa: F401 - fixtures
from tests.test_figures import call, say
from tests.test_held_actions import no_waiting  # noqa: F401 - fixtures
from tests.test_outcome_checks import ON, asked_after_write, checks

pytestmark = needs_db


@pytest.fixture
async def waiting(ws, monkeypatch) -> dict[str, Any]:
    """A run waiting on "Did this happen?", and how to age its check."""
    model = Model(call(("write_file", NOTE)), say("Wrote the note."), say("Wrote the note."))
    run_id = await asked_after_write(ws, monkeypatch, model)
    [check] = await checks(ws, run_id)

    async def asked_ago(hours: float, reminded_hours_ago: float | None = None) -> None:
        # Outcome-check rows are written only as this app (migration 0008), the test included.
        await write_as_python(
            ws["deps"](model),
            """update approvals set created_at = now() - make_interval(secs => :h * 3600),
                      impact = case when cast(:r as float8) is null then impact
                                    else jsonb_set(impact, '{outcomeCheck,remindedAt}',
                                                   to_jsonb(now() - make_interval(secs => cast(:r as float8) * 3600)))
                               end
                where id = cast(:i as uuid)""",
            h=hours,
            r=reminded_hours_ago,
            i=check["id"],
        )

    return {"run": run_id, "check": check["id"], "model": model, "asked_ago": asked_ago}


def deps(ws: dict, waiting: dict) -> Any:
    return ws["deps"](waiting["model"], **ON)


async def sent(ws: dict, run_id: str) -> list[tuple]:
    return [
        tuple(r)
        for r in await ws["seed"].sql(
            """select channel, status, subject from notifications
                where entity_id = :r and subject like 'Reminder:%' order by created_at, channel""",
            r=run_id,
        )
    ]


async def marks(ws: dict, check_id: str) -> tuple:
    [(n, at)] = await ws["seed"].sql(
        """select impact->'outcomeCheck'->>'reminders', impact->'outcomeCheck'->>'remindedAt' is not null
             from approvals where id = cast(:i as uuid)""",
        i=check_id,
    )
    return n, at


SUBJECT = 'Reminder: Note writer is still waiting — did "Write a file" happen?'


async def test_nobody_is_reminded_before_four_hours(ws, waiting):
    await waiting["asked_ago"](3.9)
    assert await remind_due(deps(ws, waiting)) == []
    assert await sent(ws, waiting["run"]) == []
    assert await marks(ws, waiting["check"]) == (None, False)


async def test_after_four_hours_the_approvers_are_reminded_once(ws, waiting):
    await waiting["asked_ago"](4.1)
    assert await remind_due(deps(ws, waiting)) == [waiting["check"]]

    # Both of the workspace's default channels for approvals; here it has neither connected.
    assert await sent(ws, waiting["run"]) == [("email", "skipped", SUBJECT), ("slack", "skipped", SUBJECT)]
    assert await marks(ws, waiting["check"]) == ("1", True)
    [(detail,)] = await ws["seed"].sql(
        "select detail from audit_events where entity_id = :i and action = 'Outcome check reminder sent'",
        i=waiting["check"],
    )
    assert detail == {"runId": waiting["run"], "reminder": 1}

    assert await remind_due(deps(ws, waiting)) == [], "not again until a day has passed"
    assert len(await sent(ws, waiting["run"])) == 2


async def test_then_daily(ws, waiting):
    await waiting["asked_ago"](30, reminded_hours_ago=23.5)
    assert await remind_due(deps(ws, waiting)) == []

    await waiting["asked_ago"](30, reminded_hours_ago=24.5)
    assert await remind_due(deps(ws, waiting)) == [waiting["check"]]
    n, _ = await marks(ws, waiting["check"])
    assert n == "1", "counted from the reminders recorded on the check"
    await waiting["asked_ago"](60, reminded_hours_ago=25)
    assert await remind_due(deps(ws, waiting)) == [waiting["check"]]
    assert (await marks(ws, waiting["check"]))[0] == "2"


async def test_the_workspaces_channels_for_approvals_hold(ws, waiting):
    org = ws["ann"]["org"]
    await ws["seed"].sql(
        """update orgs set notify = '{"approval_waiting": ["email"]}' where id = cast(:o as uuid)""", o=org
    )
    await waiting["asked_ago"](5)
    await remind_due(deps(ws, waiting))
    assert [c for c, _, _ in await sent(ws, waiting["run"])] == ["email"]

    # Approval notices switched off: nobody is reminded, and the reminder is not owed later.
    await ws["seed"].sql("""update orgs set notify = '{"approval_waiting": []}' where id = cast(:o as uuid)""", o=org)
    await waiting["asked_ago"](40, reminded_hours_ago=25)
    assert await remind_due(deps(ws, waiting)) == [waiting["check"]]
    assert [c for c, _, _ in await sent(ws, waiting["run"])] == ["email"]


async def test_a_cancelled_run_is_not_reminded(ws, waiting):
    await waiting["asked_ago"](5)
    await request_cancel(deps(ws, waiting), waiting["run"])
    assert await remind_due(deps(ws, waiting)) == []


async def test_an_answered_check_is_not_reminded(ws, waiting):
    await waiting["asked_ago"](5)
    await answer_check(
        deps(ws, waiting), check_id=waiting["check"], org_id=ws["ann"]["org"], answer="happened", comment=None,
        user=ws["user"],
    )  # fmt: skip
    assert await remind_due(deps(ws, waiting)) == []


async def test_instances_looking_at_once_send_it_once(ws, waiting):
    await waiting["asked_ago"](5)
    passes = await asyncio.gather(*(remind_due(deps(ws, waiting)) for _ in range(4)))
    assert sorted(len(p) for p in passes) == [0, 0, 0, 1]
    assert len(await sent(ws, waiting["run"])) == 2
    assert (await marks(ws, waiting["check"]))[0] == "1"


async def test_the_worker_runs_only_with_outcome_checks_on(ws, monkeypatch):
    started: list[float] = []

    async def worker(_deps: Any, every: float) -> None:
        started.append(every)
        await asyncio.Event().wait()

    monkeypatch.setattr(outcome_checks, "run_reminders", worker)
    for on in (False, True):
        async with reminders_running(ws["deps"](Model(), outcome_checks_enabled=on)):
            await asyncio.sleep(0)
    assert started == [300]
