"""Record a scripted eval case's cassettes, and what each run is expected to leave behind.

    uv run python -m evals.record --case smoke/S01 [--runtime classic --runtime adk]
    uv run python -m evals.record --case trial_balance/A01 --runtime classic --from <cassette>
    uv run python -m evals.record --case ap_duplicate/B04 --runtime classic --from-run <run id> [--fixture <agent.json>]

Runs the case in-process on the test database (TEST_DATABASE_URL; never the real one),
in a fresh workspace removed afterwards, with the provider answered from the case's script,
or (--from) from an earlier recording's replies, or (--from-run) from the replies of an
earlier run kept in the test database (the Phase 0 AP-duplicate runs, which were graded
but not recorded): no key, no cost. A suite case's run is also graded (evals/grade.py),
and the grade kept with what the run left behind.

--from-run replays the run's own model replies (its saved conversation, thought signatures
included, then its final answer) on the version of the agent the run used: its spec, and
the skills from --fixture (an agent fixture of that version) or the suite's own when the
spec's steps are the suite's. That version, and the grade the run earned then (from
phase0/results when it is there), are written to `recorded-with.json` beside the cassette.

Writes `evals/cassettes/<suite>/<case>/<runtime>.json` and `<runtime>.expected.json`.
A case recorded live (R6) is recorded by the equivalence run instead, with
MODEL_MODE=record, and its files placed here the same way.
"""

import argparse
import asyncio
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from evals.cases import CASES, RUNTIMES, SUITES, Case, as_recorded, suite_cases
from evals.grade import gather, report
from evals.harness import replies_of, run_case, scripted, signed_in, workspace
from evals.snapshot import snapshot
from tests.conftest import TEST_DATABASE_URL, make_settings


def _dump(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(value, ensure_ascii=False, indent=1, sort_keys=True) + "\n")


def grade_summary(graded: dict[str, Any]) -> dict[str, Any]:
    """What a replay's grade must equal: the verdict, the score and each check's result."""
    return {
        "passed": graded["passed"],
        "score": graded["score"],
        "checks": [[x["kind"], x["check"], x["passed"]] for x in graded["results"]],
    }


PHASE0_RESULTS = Path(__file__).resolve().parents[1] / "phase0" / "results"


Script = tuple[dict[str, Any], ...]


async def from_run(case: Case, run_id: str, fixture: Path | None = None) -> tuple[Script, dict[str, Any]]:
    """The script and the agent version for recording `case` from an earlier run's replies."""
    if not TEST_DATABASE_URL:
        raise SystemExit("Set TEST_DATABASE_URL to a test database.")
    engine = create_async_engine(TEST_DATABASE_URL)
    try:
        async with engine.connect() as c:
            if (await c.execute(text("select current_database()"))).scalar() == "agent_studio":
                raise SystemExit("Refusing: that is the real database.")
            await c.execute(text("set transaction read only"))
            found = (
                await c.execute(
                    text("select spec, state, output, status, inputs from runs where id = cast(:r as uuid)"),
                    {"r": run_id},
                )
            ).first()
            if not found:
                raise SystemExit(f"No run {run_id} in the test database.")
            spec, state, output, status, inputs = found
            usage = (
                await c.execute(
                    text(
                        """select input_tokens, output_tokens, cache_read_tokens from usage_events
                            where run_id = cast(:r as uuid) order by at, id"""
                    ),
                    {"r": run_id},
                )
            ).all()
    finally:
        await engine.dispose()
    if status != "completed" or not output:
        raise SystemExit(f"Run {run_id} is {status}: only a completed run's replies make a whole script.")
    if dict(inputs or {}) != case.values:
        raise SystemExit(f"Run {run_id} was given {inputs}, not {case.key}'s {case.values}.")
    turns = [m["gemini"] for m in state["messages"] if m["role"] == "assistant"]
    if not all(turns):
        raise SystemExit(f"Run {run_id}: a saved turn lacks the provider's parts.")
    # The final answer is saved as the last turn when the run checkpointed after it (as it
    # does near its step limit); otherwise it is only the run's output.
    if len(usage) == len(turns) and not any("functionCall" in p for p in turns[-1]):
        replies_parts = turns
    elif len(usage) == len(turns) + 1:
        replies_parts = [*turns, [{"text": output}]]
    else:
        raise SystemExit(f"Run {run_id}: {len(turns)} saved turns and {len(usage)} metered calls do not pair up.")
    replies = []
    for parts, (inp, out, cached) in zip(replies_parts, usage, strict=True):
        replies.append(
            {
                "candidates": [{"content": {"role": "model", "parts": parts}}],
                "usageMetadata": {
                    "promptTokenCount": (inp or 0) + (cached or 0),
                    "cachedContentTokenCount": cached or 0,
                    "candidatesTokenCount": out or 0,
                },
            }
        )
    # The version of the agent the run used, as differences from the suite's frozen spec.
    suite = json.loads((SUITES / case.suite / "agent.json").read_text(encoding="utf-8"))  # noqa: ASYNC240
    base = {**suite["spec"], "trigger": case.spec.get("trigger")}
    changed = {k: spec[k] for k in spec if k not in ("skills", "sources") and spec[k] != base.get(k)}
    recorded: dict[str, Any] = {"from": {"run": run_id, "database": "agent_studio_v2"}, "spec": changed}
    if fixture:
        version = json.loads(fixture.read_text(encoding="utf-8"))  # noqa: ASYNC240
        if version["spec"]["steps"] != spec["steps"]:
            raise SystemExit(f"{fixture} is not the version run {run_id} used: its steps differ.")
        if version["skills"] != suite["skills"]:
            recorded["skills"] = version["skills"]
    elif spec["steps"] != suite["spec"]["steps"]:
        raise SystemExit(f"Run {run_id} used other steps than the suite's: give --fixture, the agent version it ran.")
    result = PHASE0_RESULTS / f"{case.id}-{run_id}.json"
    if result.exists():
        r = json.loads(result.read_text(encoding="utf-8"))  # noqa: ASYNC240
        recorded["phase0"] = {
            "passed": r["passed"],
            "score": r["score"],
            "checks": [[x["kind"], x["check"], x["passed"]] for x in r["results"]],
        }
    return tuple(replies), recorded


async def record(
    case: Case,
    runtime: str,
    source: Path | None = None,
    script: tuple[dict[str, Any], ...] = (),
    recorded: dict[str, Any] | None = None,
) -> dict[str, object]:
    if recorded is not None:
        case = as_recorded(case, recorded)
    if not script:
        script = replies_of(json.loads(source.read_text(encoding="utf-8"))) if source else case.script  # noqa: ASYNC240
    if not script:
        raise SystemExit(f"{case.key} has no script: record it live (R6), or --from an earlier recording.")
    if not TEST_DATABASE_URL:
        raise SystemExit("Set TEST_DATABASE_URL to a test database.")
    engine = create_async_engine(TEST_DATABASE_URL)
    with tempfile.TemporaryDirectory() as tmp:
        settings = make_settings(
            database_url=TEST_DATABASE_URL,
            adk_runtime_enabled=True,
            storage_dir=str(Path(tmp) / "storage"),
            # As every cassette here was recorded and is replayed (evals/README.md).
            mark_untrusted_output=False,
        )
        os.environ.update({"MODEL_MODE": "record", "MODEL_CASSETTES": str(Path(tmp) / "cassettes")})
        try:
            async with engine.connect() as c:
                if (await c.execute(text("select current_database()"))).scalar() == "agent_studio":
                    raise SystemExit("Refusing: that is the real database.")
            async with workspace(engine, settings, case) as ws:
                outside, sent = scripted(script)
                async with signed_in(settings, ws, outside) as client:
                    run_id = await run_case(client, ws.agents[runtime], case)
                expected = await snapshot(engine, settings, run_id)
                if case.graded:
                    record_ = await gather(engine, settings, run_id, ws.ledger_dsn)
                    expected["grade"] = grade_summary(report(case.graded, record_))
            cassette = json.loads((Path(tmp) / "cassettes" / f"{run_id}.json").read_text(encoding="utf-8"))
        finally:
            os.environ.pop("MODEL_MODE", None)
            os.environ.pop("MODEL_CASSETTES", None)
            await engine.dispose()
    # What the transport cannot know: which case and runtime made it (ADR-004 §2.4).
    cassette.update({"case": case.key, "runtime": runtime, "scripted": True})
    if source:
        cassette["from"] = source.name  # the recording whose replies were the script
    if recorded is not None:
        cassette["from"] = f"run {recorded['from']['run']}"
        _dump(case.recorded_with, recorded)
    _dump(case.cassette(runtime), cassette)
    _dump(case.expected(runtime), expected)
    out = {
        "case": case.key,
        "runtime": runtime,
        "status": expected["status"],
        "calls": len(sent),
        "script": len(script),
    }
    if "grade" in expected:
        out["grade"] = expected["grade"]["score"]
        if recorded and "phase0" in recorded:
            out["phase0"] = recorded["phase0"]["score"]
            out["sameGrade"] = expected["grade"] == recorded["phase0"]
    return out


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--case", action="append", required=True, choices=sorted(CASES))
    p.add_argument("--runtime", action="append", choices=RUNTIMES)
    p.add_argument("--from", dest="source", type=Path, help="a recording whose replies are the script")
    p.add_argument("--from-run", help="a run in the test database whose replies are the script")
    p.add_argument("--fixture", type=Path, help="with --from-run: the agent version (agent.json) the run used")
    a = p.parse_args()
    for key in a.case:
        script: tuple[dict[str, Any], ...] = ()
        recorded = None
        case = CASES[key]
        if a.from_run:  # from the suite's own version, whatever an earlier recording ran on
            case = {c.key: c for c in suite_cases(recordings=False)}[key]
            script, recorded = asyncio.run(from_run(case, a.from_run, a.fixture))
        for runtime in a.runtime or case.runtimes:
            print(json.dumps(asyncio.run(record(case, runtime, a.source, script, recorded))))


if __name__ == "__main__":
    main()
