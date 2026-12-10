"""Record a scripted eval case's cassettes, and what each run is expected to leave behind.

    uv run python -m evals.record --case smoke/S01 [--runtime classic --runtime adk]

Runs the case in-process on the test database (TEST_DATABASE_URL; never the real one),
in a fresh workspace removed afterwards, with the provider answered from the case's script:
no key, no cost. Writes `evals/cassettes/<suite>/<case>/<runtime>.json` and
`<runtime>.expected.json`. A case recorded live (R6) is recorded by the equivalence run
instead, with MODEL_MODE=record, and its files placed here the same way.
"""

import argparse
import asyncio
import json
import os
import tempfile
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from evals.cases import CASES, RUNTIMES, Case
from evals.harness import run_case, scripted, signed_in, workspace
from evals.snapshot import snapshot
from tests.conftest import TEST_DATABASE_URL, make_settings


def _dump(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(value, ensure_ascii=False, indent=1, sort_keys=True) + "\n")


async def record(case: Case, runtime: str) -> dict[str, object]:
    if not case.script:
        raise SystemExit(f"{case.key} has no script: it is recorded live, by the equivalence run.")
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
                outside, sent = scripted(case.script)
                async with signed_in(settings, ws, outside) as client:
                    run_id = await run_case(client, ws.agents[runtime], case)
                expected = await snapshot(engine, settings, run_id)
            cassette = json.loads((Path(tmp) / "cassettes" / f"{run_id}.json").read_text(encoding="utf-8"))
        finally:
            os.environ.pop("MODEL_MODE", None)
            os.environ.pop("MODEL_CASSETTES", None)
            await engine.dispose()
    # What the transport cannot know: which case and runtime made it (ADR-004 §2.4).
    cassette.update({"case": case.key, "runtime": runtime, "scripted": True})
    _dump(case.cassette(runtime), cassette)
    _dump(case.expected(runtime), expected)
    return {"case": case.key, "runtime": runtime, "status": expected["status"], "calls": len(sent)}


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--case", action="append", required=True, choices=sorted(CASES))
    p.add_argument("--runtime", action="append", choices=RUNTIMES)
    a = p.parse_args()
    for key in a.case:
        for runtime in a.runtime or RUNTIMES:
            print(json.dumps(asyncio.run(record(CASES[key], runtime))))


if __name__ == "__main__":
    main()
