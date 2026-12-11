# ruff: noqa: F811 - pytest fixtures imported from other test modules
"""Cancel on the engine (ADR-005 §2.7): a run someone cancelled stops at its next step
boundary and ends 'cancelled'; nothing it already did is undone, and nothing more is done.

Cancel is asked while the model is answering (the stood-in model sets runs.cancel_requested_at
as it replies): the run stops before the call the model asked for. A run nobody holds ends at
once; one a worker holds stops when that worker reaches its next boundary, or when the next
worker picks it up (recovery finalises it instead of carrying it on)."""

import json
from typing import Any

import httpx
import pytest

from app.engine.orchestrator import CANCELLED, NO_USAGE, advance, finish, request_cancel
from app.engine.recovery import recover_once
from tests.conftest import needs_db
from tests.test_engine_action_log import (  # noqa: F401 - fixtures
    NOTE,
    WRITER,
    Model,
    crashed,
    ws,
)
from tests.test_figures import call, say
from tests.test_held_actions import no_waiting  # noqa: F401 - fixtures

pytestmark = needs_db


class CancelledWhileAnswering(Model):
    """The model, and someone pressing Cancel while it answers request `at`."""

    def __init__(self, seed: Any, org: str, *replies: httpx.Response, at: int = 0) -> None:
        super().__init__(*replies)
        self.seed, self.org, self.at = seed, org, at

    async def __call__(self, req: httpx.Request) -> httpx.Response:  # type: ignore[override]
        if len(self.sent) == self.at:
            await self.seed.sql(
                "update runs set cancel_requested_at = now() where org_id = cast(:o as uuid) and status = 'running'",
                o=self.org,
            )
        self.sent.append(json.loads(req.content))
        return self.replies.pop(0) if self.replies else httpx.Response(500, json={"error": {"message": "unscripted"}})


async def ended(ws: dict, run_id: str) -> tuple:
    [(status, error, cancel_at, ended_at, locked, owner)] = await ws["seed"].sql(
        """select status, error, cancel_requested_at is not null, ended_at is not null, locked_at, lease_owner
             from runs where id = cast(:r as uuid)""",
        r=run_id,
    )
    return status, error, cancel_at, ended_at, locked, owner


async def audit(ws: dict, run_id: str) -> list[str]:
    return [
        a for (a,) in await ws["seed"].sql("select action from audit_events where entity_id = :r order by at", r=run_id)
    ]


@pytest.mark.parametrize("log_on", [True, False])
async def test_cancelled_while_the_model_answers_it_stops_before_the_call(ws, log_on):
    model = CancelledWhileAnswering(ws["seed"], ws["ann"]["org"], call(("write_file", NOTE)), say("Wrote it."))
    run_id = await ws["start"](WRITER, model, on=log_on)

    status, error, asked, done, locked, owner = await ended(ws, run_id)
    assert (status, error, asked, done, locked, owner) == ("cancelled", CANCELLED, True, True, None, None)
    assert await ws["files"](run_id) == 0, "the call the model asked for was not made"
    assert len(model.sent) == 1, "the model was not asked again"
    assert await ws["log"](run_id) == []
    assert ("output", None, "Run cancelled", "ok") in await ws["steps"](run_id)
    assert "Run cancelled" in await audit(ws, run_id)


async def test_cancelled_after_a_call_that_was_made_keeps_it(ws):
    """What a run already did is not undone: the file written before Cancel stays."""
    model = CancelledWhileAnswering(
        ws["seed"], ws["ann"]["org"], call(("write_file", NOTE)), call(("write_file", NOTE)), say("Done."), at=1
    )
    run_id = await ws["start"](WRITER, model)

    assert (await ended(ws, run_id))[:2] == ("cancelled", CANCELLED)
    assert await ws["files"](run_id) == 1, "the first file stays; the second was never written"
    assert [s for _, _, _, s in await ws["log"](run_id)] == ["done"]
    assert len(model.sent) == 2


async def test_a_run_nobody_holds_ends_at_once(ws):
    model = Model(call(("write_file", NOTE)), say("Wrote the note."))
    run_id = await crashed(ws, WRITER, model, "before_intended")
    await ws["lease_runs_out"](run_id)

    assert await request_cancel(ws["deps"](model), run_id) == "cancelled"
    assert (await ended(ws, run_id))[:2] == ("cancelled", CANCELLED)
    assert await ws["files"](run_id) == 0
    assert await request_cancel(ws["deps"](model), run_id) is None, "already ended"


async def test_a_held_run_is_asked_and_the_next_worker_ends_it(ws):
    model = Model(call(("write_file", NOTE)), say("Wrote the note."))
    run_id = await crashed(ws, WRITER, model, "before_intended")  # still under its worker's lease

    assert await request_cancel(ws["deps"](model), run_id) == "running"
    assert (await ended(ws, run_id))[:3] == ("running", None, True)

    asked = len(model.sent)
    await ws["lease_runs_out"](run_id)
    await advance(ws["deps"](model), run_id, ws["user"])
    assert (await ended(ws, run_id))[:2] == ("cancelled", CANCELLED)
    assert await ws["files"](run_id) == 0 and len(model.sent) == asked, "not carried on"


async def test_recovery_ends_a_cancelled_run_instead_of_carrying_it_on(ws):
    model = Model(call(("write_file", NOTE)), say("Wrote the note."))
    run_id = await crashed(ws, WRITER, model, "before_intended")
    await ws["seed"].sql("update runs set cancel_requested_at = now() where id = cast(:r as uuid)", r=run_id)
    await ws["seed"].sql(
        "update runs set locked_at = now() - interval '10 minutes' where id = cast(:r as uuid)", r=run_id
    )
    asked = len(model.sent)

    out = await recover_once(ws["deps"](model, recovery_enabled=True))
    assert out["runs"].get(run_id) == "resumed"
    assert (await ended(ws, run_id))[:2] == ("cancelled", CANCELLED)
    assert await ws["files"](run_id) == 0 and len(model.sent) == asked


async def test_a_late_finish_does_not_overwrite_cancelled(ws):
    model = Model(call(("write_file", NOTE)), say("Wrote the note."))
    run_id = await crashed(ws, WRITER, model, "before_intended")
    await ws["lease_runs_out"](run_id)
    await request_cancel(ws["deps"](model), run_id)

    await finish(ws["deps"](model), run_id, "completed", "Late answer.", None, NO_USAGE)
    await finish(ws["deps"](model), run_id, "failed", None, "Late failure.", NO_USAGE)
    assert (await ended(ws, run_id))[:2] == ("cancelled", CANCELLED)
