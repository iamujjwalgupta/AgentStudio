"""Record a scripted eval case's cassettes, and what each run is expected to leave behind.

    uv run python -m evals.record --case smoke/S01 [--runtime classic --runtime adk]
    uv run python -m evals.record --case trial_balance/A01 --runtime classic --from <cassette>

Runs the case in-process on the test database (TEST_DATABASE_URL; never the real one),
in a fresh workspace removed afterwards, with the provider answered from the case's script,
or (--from) from an earlier recording's replies: no key, no cost. A suite case's run is also
graded (evals/grade.py), and the grade kept with what the run left behind.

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

from evals.cases import CASES, RUNTIMES, Case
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


async def record(case: Case, runtime: str, source: Path | None = None) -> dict[str, object]:
    script = replies_of(json.loads(source.read_text(encoding="utf-8"))) if source else case.script  # noqa: ASYNC240
    if not script:
        raise SystemExit(f"{case.key} has no script: record it live (R6), or --from an earlier recording.")
    if not TEST_DATABASE_URL:
        raise SystemExit("Set TEST_DATABASE_URL to a test database.")
    engine = create_async_engine(TEST_DATABASE_URL)
    with tempfile.TemporaryDirectory() as tmp:
        settings = make_settings(
            database_url=TEST_DATABASE_URL, adk_runtime_enabled=True, storage_dir=str(Path(tmp) / "storage")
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
                    expected["grade"] = grade_summary(report(case.graded, await gather(engine, settings, run_id)))
            cassette = json.loads((Path(tmp) / "cassettes" / f"{run_id}.json").read_text(encoding="utf-8"))
        finally:
            os.environ.pop("MODEL_MODE", None)
            os.environ.pop("MODEL_CASSETTES", None)
            await engine.dispose()
    # What the transport cannot know: which case and runtime made it (ADR-004 §2.4).
    cassette.update({"case": case.key, "runtime": runtime, "scripted": True})
    if source:
        cassette["from"] = source.name  # the recording whose replies were the script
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
    return out


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--case", action="append", required=True, choices=sorted(CASES))
    p.add_argument("--runtime", action="append", choices=RUNTIMES)
    p.add_argument("--from", dest="source", type=Path, help="a recording whose replies are the script")
    a = p.parse_args()
    for key in a.case:
        for runtime in a.runtime or RUNTIMES:
            print(json.dumps(asyncio.run(record(CASES[key], runtime, a.source))))


if __name__ == "__main__":
    main()
