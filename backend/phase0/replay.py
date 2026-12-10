# ruff: noqa: E501, S603, S607 - spike tooling: fixed local commands
"""Spike 3: record a live run's model replies below model_step, replay them with the
network off on the same runtime, and compare what the platform recorded
(docs/adr/phase-0-plan.md, Spike 3; ADR-004).

    uv run python -m phase0.replay record --case A01 --runtime classic     # live: costs money
    uv run python -m phase0.replay replay --case A01 --runtime classic --cassette <file> --times 2
    uv run python -m phase0.replay replay --case A01 --runtime adk --cassette <classic cassette>  # expect drift

Each step starts the API on port 8011 against agent_studio_v2 and stops it: classic from
the app's environment, ADK from the spike environment (.venv-adk). Replays run under
phase0.offline_api (no host but the database resolves) with MODEL_MODE=replay.

A replay is compared with the recorded run on:
- run_steps: kind, tool, title, input, output, status, in order;
- usage: the run's tokens and cost, and its usage_events (count, tokens, cost);
- deliverables: the result's spec, the run's output, and each file it wrote (content hash).
Values that name the run itself (ids, times) are normalised; everything else must match.
"""

import argparse
import asyncio
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from phase0.grade import gather
from phase0.lighthouse import PHASE0, test_database_url
from phase0.run_case import run_case

RESULTS = PHASE0 / "results"
CASSETTES = RESULTS / "cassettes"
LOGS = RESULTS / "spike3-logs"
BACKEND = PHASE0.parent
PYTHON = {
    "classic": BACKEND / ".venv" / "Scripts" / "python.exe",
    "adk": BACKEND.parent.parent / ".venv-adk" / "Scripts" / "python.exe",
}
API = "http://localhost:8011"
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
_TS = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(\.\d+)?([+-]\d{2}:?\d{2}|Z)?")


def _db_url() -> str:
    url = test_database_url()
    if not url.endswith("/agent_studio_v2"):
        raise SystemExit("Refusing: the test database must be agent_studio_v2.")
    return url


def start_api(tag: str, runtime: str, env: dict[str, str], offline: bool) -> subprocess.Popen[bytes]:
    LOGS.mkdir(parents=True, exist_ok=True)
    args = (
        ["-m", "phase0.offline_api"]
        if offline
        else ["-m", "uvicorn", "app.main:create_app", "--factory", "--port", "8011"]
    )
    p = subprocess.Popen(
        [str(PYTHON[runtime]), *args],
        cwd=BACKEND,
        env={**os.environ, "DATABASE_URL": _db_url(), "PYTHONIOENCODING": "utf-8", **env},
        stdout=(LOGS / f"{tag}.log").open("wb"),
        stderr=subprocess.STDOUT,
    )
    for _ in range(90):
        try:
            if httpx.get(f"{API}/api/health", timeout=2).status_code == 200:
                return p
        except httpx.HTTPError:
            pass
        if p.poll() is not None:
            raise SystemExit(f"API {tag} exited early; see {LOGS / (tag + '.log')}")
        time.sleep(1)
    raise SystemExit(f"API {tag} did not start")


def stop_api(p: subprocess.Popen[bytes]) -> None:
    if p.poll() is None:
        subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True)
        p.wait(timeout=30)


def _norm(v: Any, run_id: str) -> Any:
    s = json.dumps(v, ensure_ascii=False, sort_keys=True, default=str)
    s = s.replace(run_id, "<run>")
    s = _UUID.sub("<id>", s)
    s = _TS.sub("<time>", s)
    return json.loads(s)


async def snapshot(run_id: str) -> dict[str, Any]:
    rec = await gather(run_id, ledger=False)
    e = create_async_engine(_db_url())
    try:
        async with e.connect() as c:
            await c.execute(text("set transaction read only"))
            metered = (
                (
                    await c.execute(
                        text("""select count(*)::int as calls, coalesce(sum(input_tokens),0)::int as input,
                                  coalesce(sum(output_tokens),0)::int as output, coalesce(sum(cache_read_tokens),0)::int as cache_read,
                                  coalesce(sum(cost_usd),0)::text as cost, string_agg(model, ',' order by at) as models
                             from usage_events where run_id = cast(:r as uuid)"""),
                        {"r": run_id},
                    )
                )
                .mappings()
                .one()
            )
    finally:
        await e.dispose()
    run = rec.run
    return {
        "status": run["status"],
        "output": _norm(run["output"], run_id),
        "steps": [
            _norm({k: s[k] for k in ("kind", "tool", "title", "input", "output", "status")}, run_id) for s in rec.steps
        ],
        "usage": {
            "run": [run["input_tokens"], run["output_tokens"], run["cache_read_tokens"], str(run["cost_usd"])],
            "metered": dict(metered),
        },
        "deliverable": _norm(rec.deliverable, run_id),
        "files": {name: hashlib.sha256(body.encode()).hexdigest()[:16] for name, body in sorted(rec.files.items())},
    }


def compare(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k in ("status", "output", "steps", "usage", "deliverable", "files"):
        same = a[k] == b[k]
        out[k] = same
        if not same and k == "steps":
            diffs = [(i, x, y) for i, (x, y) in enumerate(zip(a[k], b[k], strict=False)) if x != y]
            out["steps_detail"] = f"{len(a[k])} vs {len(b[k])} steps; first difference {str(diffs[:1])[:600]}"
        elif not same:
            out[f"{k}_detail"] = f"{str(a[k])[:300]} vs {str(b[k])[:300]}"
    out["identical"] = all(out[k] for k in ("status", "output", "steps", "usage", "deliverable", "files"))
    return out


def record(a: argparse.Namespace) -> None:
    CASSETTES.mkdir(parents=True, exist_ok=True)
    p = start_api(
        f"record-{a.case}-{a.runtime}",
        a.runtime,
        {"MODEL_MODE": "record", "MODEL_CASSETTES": str(CASSETTES)},
        offline=False,
    )
    try:
        t0 = time.monotonic()
        report = asyncio.run(run_case(a.case, API, 900, a.runtime))
        secs = time.monotonic() - t0
    finally:
        stop_api(p)
    run_id = report["run"]
    kept = CASSETTES / f"{a.case}-{a.runtime}-{run_id[:8]}.json"
    cassette = json.loads((CASSETTES / f"{run_id}.json").read_text(encoding="utf-8"))
    # What the transport cannot know: which runtime and eval case made it (ADR-004 §2.4).
    cassette.update({"runtime": a.runtime, "case": a.case})
    kept.write_text(json.dumps(cassette, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "case": a.case,
                "runtime": a.runtime,
                "run": run_id,
                "passed": report["passed"],
                "score": report["score"],
                "calls": len(cassette["calls"]),
                "seconds": round(secs),
                "cassette": str(kept),
            },
            indent=1,
        )
    )


def replay(a: argparse.Namespace) -> None:
    cassette = json.loads(Path(a.cassette).read_text(encoding="utf-8"))
    recorded = cassette["run"]
    base = asyncio.run(snapshot(recorded))
    results = []
    for i in range(a.times):
        # Claimed by the run whose first request matches it (transport._claim).
        (CASSETTES / "pending").mkdir(exist_ok=True)
        shutil.copyfile(a.cassette, CASSETTES / "pending" / Path(a.cassette).name)
        tag = f"replay-{a.case}-{a.runtime}-{i + 1}"
        p = start_api(tag, a.runtime, {"MODEL_MODE": "replay", "MODEL_CASSETTES": str(CASSETTES)}, offline=True)
        try:
            t0 = time.monotonic()
            try:
                report = asyncio.run(run_case(a.case, API, 300, a.runtime))
                run_id, passed = report["run"], report["passed"]
            except SystemExit as e:
                run_id, passed = None, False
                print(f"  replay {i + 1}: {e}")
            secs = time.monotonic() - t0
        finally:
            stop_api(p)
        refused = (LOGS / f"{tag}.log").read_text(encoding="utf-8", errors="replace").count("NETWORK OFF: refused")
        row: dict[str, Any] = {
            "replay": i + 1,
            "run": run_id,
            "seconds": round(secs, 1),
            "network_refusals": refused,
            "passed": passed,
        }
        if run_id:
            snap = asyncio.run(snapshot(run_id))
            row["vs recorded"] = compare(base, snap)
            if results and results[0].get("_snap"):
                row["vs replay 1"] = compare(results[0]["_snap"], snap)["identical"]
            row["_snap"] = snap
            row["error"] = None if snap["status"] == "completed" else (asyncio.run(_error(run_id)))
        results.append(row)
    out = {
        "case": a.case,
        "runtime": a.runtime,
        "cassette": a.cassette,
        "cassette_runtime": cassette.get("runtime"),
        "recorded": recorded,
        "replays": [{k: v for k, v in r.items() if k != "_snap"} for r in results],
    }
    path = RESULTS / f"spike3-{a.case}-{a.runtime}-{recorded[:8]}.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=1, default=str))


async def _error(run_id: str) -> str | None:
    e = create_async_engine(_db_url())
    try:
        async with e.connect() as c:
            return (await c.execute(text("select error from runs where id = cast(:r as uuid)"), {"r": run_id})).scalar()
    finally:
        await e.dispose()


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record")
    r.add_argument("--case", required=True)
    r.add_argument("--runtime", choices=["classic", "adk"], required=True)
    s = sub.add_parser("replay")
    s.add_argument("--case", required=True)
    s.add_argument("--runtime", choices=["classic", "adk"], required=True)
    s.add_argument("--cassette", required=True)
    s.add_argument("--times", type=int, default=2)
    a = p.parse_args()
    {"record": record, "replay": replay}[a.cmd](a)


if __name__ == "__main__":
    main()
