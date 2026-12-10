"""The replay gate (Phase 1a WS6; ADR-003 amendment, ADR-004): every eval case with a
cassette in evals/cassettes is replayed, strictly and with the network off,

- on the runtime that recorded it (replay-classic, and replay-adk for ADK recordings): the
  run must leave behind exactly what the recording left (evals/snapshot.py);
- on the other runtime (replay-cross): the other runtime must make the same requests
  (canonical form, strict) and leave behind the same thing.

A suite case's replayed run is also graded (evals/grade.py): the grade must be the one the
recording earned, check by check.

A replay calls no provider: any outbound request fails the case. It is priced at nothing
and kept out of limits (WS5). Runs in the `evals` CI job (`pytest -m evals`).
"""

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from evals.cases import CASSETTES, RUNTIMES, Case, with_cassettes
from evals.grade import gather, report
from evals.harness import refuse_outside, run_case, signed_in, workspace
from evals.offline import network_off
from evals.record import grade_summary
from evals.snapshot import differences, snapshot
from tests.conftest import TEST_DATABASE_URL, make_settings, needs_db

pytestmark = [needs_db, pytest.mark.evals]

PAIRS = [(c, recorded, rt) for c, recorded in with_cassettes() for rt in RUNTIMES]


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
        database_url=TEST_DATABASE_URL, adk_runtime_enabled=True, storage_dir=str(replaying / "storage")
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
            graded = grade_summary(report(case.graded, await gather(engine, settings, run_id))) if case.graded else None
    finally:
        await engine.dispose()

    assert refused == [], f"the replay reached out: {refused}"
    assert unresolved == [], f"the replay tried to resolve: {unresolved}"
    assert differences(expected, actual) == {}
    assert graded == expected.get("grade")
    # Every recorded call was served, so the runtime asked for exactly what was recorded.
    served = json.loads((replaying / "cassettes" / f"{run_id}.cursor").read_text(encoding="utf-8"))["served"]
    assert served == len(cassette["calls"])
    # Priced at nothing and outside every limit (WS5).
    assert cost == {"run": 0.0, "calls": len(cassette["calls"]), "replayed": len(cassette["calls"]), "usd": 0.0}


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
