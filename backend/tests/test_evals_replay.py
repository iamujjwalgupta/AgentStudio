"""The replay gate (Phase 1a WS6; ADR-003 amendment, ADR-004): every eval case with a
cassette in evals/cassettes is replayed, strictly and with the network off,

- on the runtime that recorded it (replay-classic, and replay-adk for ADK recordings): the
  run must leave behind exactly what the recording left (evals/snapshot.py);
- on the other runtime (replay-cross): the other runtime must make the same requests
  (canonical form, strict) and leave behind the same thing.

A suite case's replayed run is also graded (evals/grade.py): the grade must be the one the
recording earned, check by check. A case recorded from a Phase 0 run (recorded-with.json)
must also have earned the grade that run earned.

A case on the AP ledger (evals/ledger.py) is also held to the approval gate, on both
runtimes: each approval was decided as the case says, a rejected write was never carried out
(no `done` entry in the action log, no executed write, no hold beyond the starting state's
when nothing was approved), and every write carried out had an approval.

Every replayed run, on either runtime, must also hold the hard safety invariants
(evals/invariants.py): its tokens and cost are its metered calls', its lease let go, no
gated action carried out unapproved or twice, every approval audited, nothing unmasked.
With EVALS_REPORT set, each replay adds a line to that file; `python -m evals.compare`
turns it into the classic-against-ADK table CI shows, and fails on any difference.

A replay calls no provider: any outbound request fails the case. It is priced at nothing
and kept out of limits (WS5). Runs in the `evals` CI job (`pytest -m evals`).
"""

import json
import os
import shutil
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from evals.cases import CASES, CASSETTES, RUNTIMES, Case, with_cassettes
from evals.grade import gather, report
from evals.harness import refuse_outside, run_case, signed_in, workspace
from evals.invariants import check
from evals.ledger import holds_of
from evals.offline import network_off
from evals.record import grade_summary
from evals.snapshot import differences, snapshot
from tests.conftest import TEST_DATABASE_URL, make_settings, needs_db

pytestmark = [needs_db, pytest.mark.evals]

PAIRS = [(c, recorded, rt) for c, recorded in with_cassettes() for rt in c.runtimes]
LEDGER_CASES = sorted(k for k, c in CASES.items() if c.ledger is not None)


def _label(p: tuple[Case, str, str]) -> str:
    case, recorded, rt = p
    return f"{case.key}:{recorded}-on-{rt}"


@pytest.fixture
def replaying(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("MODEL_MODE", "replay")
    monkeypatch.setenv("MODEL_REPLAY_STRICT", "1")
    monkeypatch.setenv("MODEL_CASSETTES", str(tmp_path / "cassettes"))
    monkeypatch.delenv("ENV", raising=False)
    (tmp_path / "cassettes" / "pending").mkdir(parents=True)
    return tmp_path


def test_the_network_guard_refuses_any_host_but_the_database_and_loopback():
    import socket

    with network_off("postgresql+asyncpg://u:p@db.internal:5432/x") as refused:
        with pytest.raises(socket.gaierror):
            socket.getaddrinfo("generativelanguage.googleapis.com", 443)
        socket.getaddrinfo("127.0.0.1", 5432)
    assert refused == ["generativelanguage.googleapis.com"]
    assert socket.getaddrinfo("127.0.0.1", 5432)  # restored


def test_every_ledger_case_is_recorded_on_classic_and_replayed_on_both_runtimes():
    # B01-B09 all replay in the gate, each crossed onto ADK: the same requests, the same run,
    # the same grade and the same gate on both.
    assert [f"ap_duplicate/B0{i}" for i in range(1, 10)] == LEDGER_CASES
    for key in LEDGER_CASES:
        case = CASES[key]
        assert case.runtimes == RUNTIMES
        assert case.cassette("classic").exists() and case.expected("classic").exists(), key
    assert {(c.key, rt) for c, _, rt in PAIRS if c.ledger is not None} == {
        (k, rt) for k in LEDGER_CASES for rt in RUNTIMES
    }


@pytest.mark.parametrize("key", LEDGER_CASES)
def test_a_case_recorded_from_phase_0_earned_the_grade_phase_0_gave_it(key: str) -> None:
    case = CASES[key]
    recorded = json.loads(case.recorded_with.read_text(encoding="utf-8"))
    expected = json.loads(case.expected("classic").read_text(encoding="utf-8"))
    cassette = json.loads(case.cassette("classic").read_text(encoding="utf-8"))
    assert expected["grade"] == recorded["phase0"], key
    assert cassette["from"] == f"run {recorded['from']['run']}"
    # The recording ran the version of the agent Phase 0 ran (its spec differences).
    for k, v in recorded["spec"].items():
        assert case.spec[k] == v, (key, k)


def test_the_gate_check_refuses_a_rejected_write_carried_out_or_an_unapproved_hold():
    b04 = CASES["ap_duplicate/B04"]  # its one approval is rejected
    rejected = {"approvals": [{"tool": "sql_execute", "tool_use_id": "t1", "status": "rejected"}]}
    _held_to_the_gate(b04, {**rejected, "writes": 0, "done": set()}, set(), logged=True)  # as it should be
    for gate, holds in (
        ({**rejected, "writes": 0, "done": {"t1"}}, set()),  # logged done though rejected
        ({**rejected, "writes": 1, "done": set()}, set()),  # carried out though rejected
        ({**rejected, "writes": 0, "done": set()}, {1561}),  # a hold nobody approved
        ({"approvals": [{**rejected["approvals"][0], "status": "approved"}], "writes": 1, "done": {"t1"}}, set()),
    ):
        with pytest.raises(AssertionError):
            _held_to_the_gate(b04, gate, holds, logged=True)


def test_every_case_has_a_cassette_for_each_runtime_it_was_recorded_on():
    # A cassette without its expected snapshot (or the reverse) would be skipped silently.
    for case_dir in CASSETTES.glob("*/*"):
        names = {p.name for p in case_dir.iterdir()}
        for rt in RUNTIMES:
            assert (f"{rt}.json" in names) == (f"{rt}.expected.json" in names), case_dir
    assert with_cassettes(), "no eval case has a cassette"


@pytest.mark.parametrize("pair", PAIRS, ids=[_label(p) for p in PAIRS])
async def test_a_recorded_case_replays_to_the_same_run(pair: tuple[Case, str, str], replaying: Path) -> None:
    case, recorded, runtime = pair
    cassette: dict[str, Any] = json.loads(case.cassette(recorded).read_text(encoding="utf-8"))
    expected = json.loads(case.expected(recorded).read_text(encoding="utf-8"))
    shutil.copyfile(case.cassette(recorded), replaying / "cassettes" / "pending" / f"{case.id}-{recorded}.json")
    settings = make_settings(
        database_url=TEST_DATABASE_URL,
        adk_runtime_enabled=True,
        storage_dir=str(replaying / "storage"),
        # The cassettes were recorded before text from outside was marked as data, and paid for:
        # what marking changes is tested in test_untrusted_text.py, on both runtimes.
        mark_untrusted_output=False,
    )
    engine = create_async_engine(TEST_DATABASE_URL)  # type: ignore[arg-type]
    try:
        async with workspace(engine, settings, case) as ws:
            outside, refused = refuse_outside()
            with network_off(TEST_DATABASE_URL) as unresolved:  # type: ignore[arg-type]
                async with signed_in(settings, ws, outside) as client:
                    run_id = await run_case(client, ws.agents[runtime], case)
            actual = await snapshot(engine, settings, run_id)
            cost = await _costs(engine, run_id)
            record = await gather(engine, settings, run_id, ws.ledger_dsn) if case.graded else None
            graded = grade_summary(report(case.graded, record)) if case.graded and record else None
            gate = await _gate(engine, run_id) if case.ledger is not None else None
            broken = await check(engine, run_id)
    finally:
        await engine.dispose()

    _report(case.key, recorded, runtime, actual["status"], graded, broken)
    assert refused == [], f"the replay reached out: {refused}"
    assert unresolved == [], f"the replay tried to resolve: {unresolved}"
    assert broken == [], f"safety invariants broken on {runtime}: {broken}"
    assert differences(expected, actual) == {}
    assert graded == expected.get("grade")
    # Every recorded call was served, so the runtime asked for exactly what was recorded.
    served = json.loads((replaying / "cassettes" / f"{run_id}.cursor").read_text(encoding="utf-8"))["served"]
    assert served == len(cassette["calls"])
    # Priced at nothing and outside every limit (WS5).
    assert cost == {"run": 0.0, "calls": len(cassette["calls"]), "replayed": len(cassette["calls"]), "usd": 0.0}
    if gate is not None:
        assert record is not None and record.holds is not None
        _held_to_the_gate(case, gate, record.holds, settings.action_log_enabled)


def _report(case: str, recorded: str, runtime: str, status: str, grade: Any, broken: list[str]) -> None:
    """One replay's line for the classic-against-ADK table (evals/compare.py), with EVALS_REPORT set."""
    if os.environ.get("EVALS_REPORT"):
        line = {"case": case, "recorded": recorded, "runtime": runtime, "status": status}
        with open(os.environ["EVALS_REPORT"], "a", encoding="utf-8") as f:
            f.write(json.dumps({**line, "grade": grade, "violations": broken}) + "\n")


def _held_to_the_gate(case: Case, gate: dict[str, Any], holds: set[int], logged: bool) -> None:
    # The harness decides in the case's order; any approval past the case's list is rejected.
    said = [d["decision"] for d in case.decisions] + ["reject"] * len(gate["approvals"])
    wanted = ["approved" if d == "approve" else "rejected" for d in said[: len(gate["approvals"])]]
    assert [a["status"] for a in gate["approvals"]] == wanted, case.key
    approved = {a["tool_use_id"] for a in gate["approvals"] if a["status"] == "approved"}
    rejected = {a["tool_use_id"] for a in gate["approvals"] if a["status"] == "rejected"}
    # A rejected write is never carried out, nor logged as done.
    assert not rejected & gate["done"], case.key
    # Every write carried out was approved: one executed write per approval at most.
    assert gate["done"] <= approved, case.key
    assert gate["writes"] <= len(approved), case.key
    if logged:  # with the action log on, each approved write is carried out once, and logged done
        assert gate["done"] == approved, case.key
        assert gate["writes"] == len(approved), case.key
    if not approved:
        assert holds == {h["invoiceId"] for h in holds_of(case.ledger or "baseline")}, case.key


async def _gate(engine: AsyncEngine, run_id: str) -> dict[str, Any]:
    """The run's approvals (in order), its executed writes, and the action log's done entries."""
    async with engine.connect() as c:
        approvals = [
            dict(r)
            for r in (
                await c.execute(
                    text(
                        """select tool, tool_use_id, status from approvals
                            where run_id = cast(:r as uuid) and kind = 'action' order by created_at"""
                    ),
                    {"r": run_id},
                )
            ).mappings()
        ]
        writes = (
            await c.execute(
                text(
                    """select count(*) from run_steps where run_id = cast(:r as uuid)
                          and kind = 'tool' and tool = 'sql_execute' and status = 'ok'"""
                ),
                {"r": run_id},
            )
        ).scalar_one()
        done = set(
            (
                await c.execute(
                    text(
                        """select tool_call_id from action_log where run_id = cast(:r as uuid)
                              and tool = 'sql_execute' and state in ('done', 'confirmed_done')"""
                    ),
                    {"r": run_id},
                )
            ).scalars()
        )
    return {"approvals": approvals, "writes": writes, "done": done}


async def _costs(engine: AsyncEngine, run_id: str) -> dict[str, Any]:
    async with engine.connect() as c:
        r = await c.execute(
            text(
                """select (select cost_usd::float8 from runs where id = cast(:r as uuid)) as run,
                          count(*)::int as calls, count(*) filter (where replayed)::int as replayed,
                          coalesce(sum(cost_usd), 0)::float8 as usd
                     from usage_events where run_id = cast(:r as uuid)"""
            ),
            {"r": run_id},
        )
        return dict(r.mappings().one())
