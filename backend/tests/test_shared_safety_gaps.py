# ruff: noqa: F811 - pytest fixtures imported from the action-log tests
"""Two gaps the runtimes shared, closed on both (workstream B), on a real database:

- a run's tokens and cost are charged as each model call is metered (Meter.charge_run), so a
  run that stops before its end (a crash, a takeover) keeps what its calls cost, and the run's
  totals are always its metered calls' sum;
- an outcome check is fenced by the run's lease: a worker that lost the run neither asks, nor
  pauses the run, nor fails it closed; one that loses it between asking and pausing leaves the
  question for the run's new holder and does not pause the run under it.
"""

import uuid
from typing import Any

import httpx
import pytest

from app.engine import outcome_checks
from app.engine.actions import ActionUncertain
from app.engine.orchestrator import NO_USAGE, LeaseLost, _on_uncertain
from tests.conftest import needs_db
from tests.test_engine_action_log import (  # noqa: F401 - fixtures
    NOTE,
    WRITER,
    Crash,
    Model,
    crash_at,
    ws,
)
from tests.test_figures import call
from tests.test_recovery import CHECKS, as_d, stale

pytestmark = needs_db

ADK = {"adk_runtime_enabled": True}
SPECS = {"classic": WRITER, "adk": {**WRITER, "runtime": "adk"}}
TOKENS = "input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, cost_usd::float8"


def counted(text: str) -> httpx.Response:
    """A final answer that, like the call before it, costs tokens (say() costs none)."""
    return httpx.Response(
        200,
        json={
            "candidates": [{"content": {"parts": [{"text": text}]}}],
            "usageMetadata": {"promptTokenCount": 7, "candidatesTokenCount": 3},
        },
    )


def writer_model() -> Model:
    """call() costs 10 in / 5 out; each answer after it 7 in / 3 out."""
    return Model(call(("write_file", NOTE)), counted("Wrote the note."), counted("Wrote the note."))


def billed(model: Model) -> tuple[int, int]:
    """What the provider billed: one call() and then an answer per further request it was sent."""
    answers = len(model.sent) - 1
    return 10 + 7 * answers, 5 + 3 * answers


async def events_of(ws: dict, run_id: str) -> int:
    [(n,)] = await ws["seed"].sql(
        "select count(*) from usage_events where run_id = cast(:r as uuid) and feature = 'agent_run'", r=run_id
    )
    return int(n)


async def crashed(ws: dict, runtime: str, model: Model, point: str) -> str:
    with pytest.raises(Crash) as e:
        await ws["start"](SPECS[runtime], model, fault=crash_at(point), **ADK)
    return str(e.value)


async def recover(ws: dict, model: Model, **opts: Any) -> dict[str, str]:
    from app.engine.recovery import recover_once

    return (await recover_once(ws["deps"](model, **ADK, **opts)))["runs"]


async def charged(ws: dict, run_id: str) -> tuple[tuple, tuple]:
    """The run's own totals, and the sum of its metered model calls."""
    [run] = await ws["seed"].sql(f"select {TOKENS} from runs where id = cast(:r as uuid)", r=run_id)
    [metered] = await ws["seed"].sql(
        """select coalesce(sum(input_tokens), 0), coalesce(sum(output_tokens), 0), coalesce(sum(cache_read_tokens), 0),
                  coalesce(sum(cache_write_tokens), 0), coalesce(sum(cost_usd), 0)::float8
             from usage_events where run_id = cast(:r as uuid) and feature = 'agent_run'""",
        r=run_id,
    )
    return tuple(run), tuple(metered)


async def lease_of(ws: dict, run_id: str) -> str:
    [(owner,)] = await ws["seed"].sql("select lease_owner::text from runs where id = cast(:r as uuid)", r=run_id)
    return owner


async def take_over(ws: dict, run_id: str) -> str:
    """Another worker takes the run over."""
    thief = str(uuid.uuid4())
    await ws["seed"].sql(
        "update runs set lease_owner = cast(:o as uuid), locked_at = now() where id = cast(:r as uuid)",
        r=run_id,
        o=thief,
    )
    return thief


async def checks_of(ws: dict, run_id: str) -> list[str]:
    return [
        s
        for (s,) in await ws["seed"].sql(
            "select status from approvals where run_id = cast(:r as uuid) and kind = 'outcome_check'", r=run_id
        )
    ]


# --- tokens: charged as each call is metered ------------------------------------------------


@pytest.mark.parametrize("runtime", ["classic", "adk"])
async def test_a_crashed_attempts_model_calls_stay_counted_on_the_run(ws, runtime):
    model = writer_model()
    run_id = await crashed(ws, runtime, model, "after_execute")
    run, metered = await charged(ws, run_id)
    # The process died after its first model call: the run's row already counts it, priced.
    assert len(model.sent) == 1
    assert run[:2] == (10, 5) and run == metered and run[4] > 0

    await stale(ws, run_id)
    assert await recover(ws, model) == {run_id: "resumed"}
    r = await ws["row"](run_id)
    assert r["status"] == "completed", r["error"]
    run, metered = await charged(ws, run_id)
    assert run == metered, "every metered call is on the run, the crashed attempt's included, none twice"
    # Recovery did not ask the crashed call again, and counted each request the model was sent once.
    assert len(model.sent) >= 2 and model.sent[1] != model.sent[0]
    assert run[:2] == billed(model) and await events_of(ws, run_id) == len(model.sent)


@pytest.mark.parametrize("runtime", ["classic", "adk"])
async def test_a_completed_runs_totals_are_its_metered_calls(ws, runtime):
    model = writer_model()
    run_id = await ws["start"](SPECS[runtime], model, **ADK)
    assert (await ws["row"](run_id))["status"] == "completed"
    run, metered = await charged(ws, run_id)
    assert run == metered and run[:2] == billed(model) and run[4] > 0
    assert await events_of(ws, run_id) == len(model.sent)


# --- outcome checks: fenced by the lease ----------------------------------------------------


@pytest.mark.parametrize("checks", [True, False], ids=["asked", "fail-closed"])
async def test_a_worker_that_lost_the_run_neither_asks_nor_pauses_nor_fails_it(ws, monkeypatch, checks):
    as_d(monkeypatch)
    model = writer_model()
    run_id = await crashed(ws, "classic", model, "after_intended")
    lost = await lease_of(ws, run_id)
    await take_over(ws, run_id)
    deps = ws["deps"](model, **ADK, **(CHECKS if checks else {}))
    run = await deps.one("select * from runs where id = cast(:r as uuid)", r=run_id)
    assert run is not None
    e = ActionUncertain("write_file", "k", "Write a file may already have been carried out.")

    with pytest.raises(LeaseLost):
        await _on_uncertain(deps, dict(run), "write_file", "c1", NOTE, e, NO_USAGE, owner=lost)

    r = await ws["row"](run_id)
    assert r["status"] == "running" and r["error"] is None
    assert await checks_of(ws, run_id) == [], "nobody is asked by a worker that no longer holds the run"
    assert not [s for s in await ws["steps"](run_id) if "outcome unknown" in str(s)]


@pytest.mark.parametrize("runtime", ["classic", "adk"])
async def test_a_run_taken_over_while_asking_is_not_paused_under_its_new_holder(ws, monkeypatch, runtime):
    as_d(monkeypatch)
    model = writer_model()
    run_id = await crashed(ws, runtime, model, "after_intended")
    await stale(ws, run_id)
    asked = outcome_checks.raise_check
    thief: dict[str, str] = {}

    async def taken_over_meanwhile(deps: Any, **kw: Any) -> str:
        cid = await asked(deps, **kw)
        thief["owner"] = await take_over(ws, run_id)
        return cid

    monkeypatch.setattr(outcome_checks, "raise_check", taken_over_meanwhile)
    await recover(ws, model, **CHECKS)

    r = await ws["row"](run_id)
    assert r["status"] == "running", "the run is its new holder's: not paused under it"
    assert await lease_of(ws, run_id) == thief["owner"]
    # The question stands, for the new holder to find (raise_check asks nobody twice).
    assert await checks_of(ws, run_id) == ["pending"]
    assert await ws["files"](run_id) == 0
