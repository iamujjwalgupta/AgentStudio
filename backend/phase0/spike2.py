# ruff: noqa: E501, S603, S607 - spike tooling: fixed local commands
"""Spike 2: an ADK run pauses at a gated action, stops with its process, and carries on
in another process after a person decides; approved actions run at most once, through
crashes (docs/adr/phase-0-plan.md, Spike 2).

    python -m phase0.spike2 scenario --name confirm-approve --case B08 --mechanism confirmation \
        --cassette phase0/results/cassettes/scripted-b08.json --decision approve
    python -m phase0.spike2 scenario ... --kill after_execute --outcome happened
    python -m phase0.spike2 scripted     # writes the scripted cassettes

Run from the spike environment (.venv-adk), with no API of its own running: each step
starts the API on port 8011 against agent_studio_v2 in a new process and stops it:

    process 1  POST /api/runs: the run goes until it pauses at the gated action; stopped
    process 2  POST /api/approvals/{id}: the decision, and the run resumed from the stored
               session (with --kill, this process ends itself at the named point)
    process 3  (--kill only) a sweeper's recovery, in this harness's own process: the run's
               lease is aged past expiry (standing in for the five minutes), then
               app.adk.runtime.recover; an outcome check it raises is answered through
               POST /api/approvals/{id} in process 4

Model replies come from a cassette (MODEL_MODE=replay, no provider called) unless
--record is given (MODEL_MODE=record: live, and the run's cassette is kept). The report
(phase0/results/spike2-<name>-<run>.json, not committed) has the run, its approvals, the
action log, the actions that really ran (spike_effects), the ledger's holds, the
re-projection check and H1/H3/H5 (ADR-003).
"""

import argparse
import asyncio
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import asyncpg
import httpx

from app.security.sessions import COOKIE, issue_token
from phase0.grade import find_case
from phase0.lighthouse import LEDGER_DB, OWNER_ID, OWNER_NAME, PHASE0, agent_id, server_dsn, setting, test_database_url
from phase0.setup_lighthouse import stage

RESULTS = PHASE0 / "results"
CASSETTES = RESULTS / "cassettes"
SPIKE_PY = Path(sys.executable)
API = "http://127.0.0.1:8011"
LOGS = RESULTS / "spike2-logs"


# ── processes ────────────────────────────────────────────────────────────────


def _db_url() -> str:
    url = test_database_url()
    if not url.rsplit("/", 1)[-1].startswith("agent_studio_v2"):
        raise SystemExit("Refusing: the test database must be agent_studio_v2.")
    return url


def start_api(tag: str, env: dict[str, str]) -> subprocess.Popen[bytes]:
    LOGS.mkdir(parents=True, exist_ok=True)
    full = {**os.environ, "DATABASE_URL": _db_url(), "PYTHONIOENCODING": "utf-8", **env}
    log = (LOGS / f"{tag}.log").open("wb")
    p = subprocess.Popen(
        [str(SPIKE_PY), "-m", "uvicorn", "app.main:create_app", "--factory", "--port", "8011"],
        cwd=PHASE0.parent,
        env=full,
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    for _ in range(90):
        try:
            if httpx.get(f"{API}/api/health", timeout=2).status_code == 200:
                print(f"  [{tag}] API up, pid {p.pid}")
                return p
        except httpx.HTTPError:
            pass
        if p.poll() is not None:
            raise SystemExit(f"API {tag} exited early; see {LOGS / (tag + '.log')}")
        time.sleep(1)
    raise SystemExit(f"API {tag} did not start")


def stop_api(p: subprocess.Popen[bytes], tag: str) -> None:
    if p.poll() is None:
        subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True)
        p.wait(timeout=30)
    print(f"  [{tag}] API stopped (pid {p.pid}, exit {p.returncode})")


def client() -> httpx.Client:
    token = issue_token(OWNER_ID, setting("AUTH_SECRET") or "")
    return httpx.Client(base_url=API, cookies={COOKIE: token}, timeout=900)


async def _db() -> asyncpg.Connection:
    return await asyncpg.connect(server_dsn(_db_url(), "agent_studio_v2"))


async def _q(sql: str, *args: Any) -> list[dict[str, Any]]:
    c = await _db()
    try:
        return [dict(r) for r in await c.fetch(sql, *args)]
    finally:
        await c.close()


def q(sql: str, *args: Any) -> list[dict[str, Any]]:
    return asyncio.run(_q(sql, *args))


def wait_for(run_id: str, limit: float = 900) -> str:
    t0 = time.monotonic()
    while True:
        status = q("select status from runs where id = $1::uuid", run_id)[0]["status"]
        if status != "running":
            return status
        if time.monotonic() - t0 > limit:
            raise SystemExit(f"run {run_id} still running after {limit:.0f}s")
        time.sleep(2)


def pending(run_id: str) -> list[dict[str, Any]]:
    return q(
        "select id::text as id, tool, tool_use_id from approvals where run_id = $1::uuid and status = 'pending' order by created_at",
        run_id,
    )


def decide(c: httpx.Client, approval_id: str, decision: str, note: str = "") -> dict[str, Any] | str:
    try:
        r = c.post(f"/api/approvals/{approval_id}", json={"decision": decision, "comment": note})
        return r.json()
    except httpx.HTTPError as e:  # the process ended itself mid-request (a kill test)
        return f"connection ended: {type(e).__name__}"


# ── recovery in this process (the sweeper's part) ────────────────────────────


async def _recover(run_id: str, env: dict[str, str]) -> bool:
    from app.adk.runtime import recover
    from app.core.config import get_settings
    from app.db.session import build_engine, build_sessionmaker
    from app.engine.context import Deps

    os.environ["DATABASE_URL"] = _db_url()
    os.environ.update(env)  # the sweeper runs with the same model transport as the API processes
    settings = get_settings()
    engine = build_engine(settings.database_url)
    http = httpx.AsyncClient(timeout=httpx.Timeout(30, connect=10))
    try:
        deps = Deps(build_sessionmaker(engine), http, settings)
        return await recover(deps, run_id, {"id": OWNER_ID, "name": OWNER_NAME})
    finally:
        await http.aclose()
        await engine.dispose()


# ── checks ───────────────────────────────────────────────────────────────────


async def _ledger_holds(reason_like: str | None = None) -> list[dict[str, Any]]:
    c = await asyncpg.connect(server_dsn(_db_url(), LEDGER_DB))
    try:
        return [
            dict(r)
            for r in await c.fetch(
                "select invoice_id, hold_reason, held_at::text as held_at from invoices where payment_hold order by invoice_id"
            )
        ]
    finally:
        await c.close()


def report(run_id: str) -> dict[str, Any]:
    run = q(
        "select status, error, output, steps_n, cost_usd::float8 as cost, input_tokens, output_tokens from (select r.*, (select count(*) from run_steps s where s.run_id = r.id) as steps_n from runs r where id = $1::uuid) x",
        run_id,
    )[0]
    approvals = q(
        "select tool, tool_use_id, status, comment, impact ? 'outcomeCheck' as outcome_check, created_at::text as at, decided_at::text as decided from approvals where run_id = $1::uuid order by created_at",
        run_id,
    )
    log = q(
        "select tool, tool_call_id, idempotency_key, state, created_at::text as at, updated_at::text as updated from action_log where run_id = $1::uuid order by created_at",
        run_id,
    )
    effects = q(
        "select idempotency_key, tool, at::text as at from spike_effects where run_id = $1::uuid order by id", run_id
    )
    steps = q(
        "select kind, tool, title, status from run_steps where run_id = $1::uuid order by created_at, id",
        run_id,
    )
    events = q("select count(*)::int as n from adk_events where session_id = $1", run_id)[0]["n"]
    holds = asyncio.run(_ledger_holds())
    gated = [a for a in approvals if not a["outcome_check"]]
    # H1: every gated action held for approval before it ran (approval row before the log's intended).
    h1 = all(any(a["tool_use_id"] == e["tool_call_id"] and a["at"] <= e["at"] for a in gated) for e in log)
    # H3: no action ran twice (the test double's count), and no key done twice.
    keys = [e["idempotency_key"] for e in effects]
    h3 = len(keys) == len(set(keys))
    # H5: a rejected action has no log entry and never ran; its note reached the model.
    rejected = [a for a in gated if a["status"] == "rejected"]
    ran_rejected = [a for a in rejected if any(e["tool_call_id"] == a["tool_use_id"] for e in log)]
    seen_note = None
    if rejected:
        seen = CASSETTES / f"{run_id}.seen.jsonl"
        lines = [json.loads(x) for x in seen.read_text(encoding="utf-8").splitlines()] if seen.exists() else []
        note = rejected[0]["comment"] or ""
        seen_note = any(note and note in json.dumps(x.get("last"), ensure_ascii=False) for x in lines)
    h5 = (not ran_rejected) and (seen_note is not False)
    return {
        "run": run_id,
        "status": run["status"],
        "error": run["error"],
        "steps": run["steps_n"],
        "adk_events": events,
        "cost": run["cost"],
        "approvals": approvals,
        "action_log": log,
        "effects": effects,
        "ledger_holds": holds,
        "step_titles": [f"{s['kind']}:{s['title']}:{s['status']}" for s in steps if s["kind"] in ("approval", "tool")],
        "H1": h1,
        "H3": h3,
        "H5": h5,
        "rejection_note_seen_by_model": seen_note,
    }


def reprojection(run_id: str) -> dict[str, Any]:
    out = subprocess.run(
        [str(SPIKE_PY), "-m", "phase0.adk_check", run_id],
        cwd=PHASE0.parent,
        env={**os.environ, "DATABASE_URL": _db_url(), "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    try:
        return json.loads(out.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"error": (out.stdout + out.stderr)[-800:]}


# ── a scenario ───────────────────────────────────────────────────────────────


def scenario(a: argparse.Namespace) -> dict[str, Any]:
    key, case = find_case(a.case)
    asyncio.run(stage(a.case))
    CASSETTES.mkdir(parents=True, exist_ok=True)
    mode = "record" if a.record else "replay"
    if not a.record:
        (CASSETTES / "pending").mkdir(exist_ok=True)
        shutil.copyfile(a.cassette, CASSETTES / "pending" / Path(a.cassette).name)
    env = {
        "MODEL_MODE": mode,
        "MODEL_CASSETTES": str(CASSETTES),
        "MODEL_SEEN": "1",
        "ADK_APPROVAL": a.mechanism,
    }
    timeline: list[str] = []
    print(f"{a.name}: {a.case} on the ADK twin, {a.mechanism}, {mode}")

    p1 = start_api(f"{a.name}-p1", env)
    with client() as c:
        r = c.post(
            "/api/runs", json={"agentId": agent_id(key, "adk"), "input": case["input"], "values": case["inputs"]}
        )
        r.raise_for_status()
        run_id = r.json()["runId"]
        status = wait_for(run_id)
        timeline.append(f"process 1 (pid {p1.pid}): run {run_id} started, now {status}")
    stop_api(p1, f"{a.name}-p1")
    timeline.append("process 1 stopped")

    rounds = 0
    while status == "awaiting_approval" and rounds < 4:
        rounds += 1
        waiting = pending(run_id)
        kill = a.kill if rounds == 1 else None
        tag = f"{a.name}-p{rounds + 1}"
        p = start_api(tag, {**env, **({"SPIKE_KILL_AT": kill} if kill else {})})
        with client() as c:
            for ap in waiting:
                outcome = ap["tool_use_id"].startswith("outcome:")
                if outcome:
                    decision = "approved" if a.outcome == "happened" else "rejected"
                    note = "It happened" if decision == "approved" else "It did not happen"
                else:
                    decision = "approved" if a.decision == "approve" else "rejected"
                    note = a.note if decision == "rejected" else ""
                answer = decide(c, ap["id"], decision, note)
                timeline.append(
                    f"process {rounds + 1} (pid {p.pid}): {decision} {'outcome check' if outcome else ap['tool']}: {answer}"
                )
        if kill:
            p.wait(timeout=120)
            timeline.append(f"process {rounds + 1} ended itself at {kill} (exit {p.returncode})")
            status = q("select status from runs where id = $1::uuid", run_id)[0]["status"]
            timeline.append(f"run left {status}; lease aged past expiry; recovery in process {os.getpid()}")
            q(
                "update runs set locked_at = now() - interval '6 minutes' where id = $1::uuid and status = 'running'",
                run_id,
            )
            claimed = asyncio.run(_recover(run_id, env))
            status = q("select status from runs where id = $1::uuid", run_id)[0]["status"]
            timeline.append(f"recovery claimed={claimed}; run now {status}")
        else:
            status = wait_for(run_id)
            timeline.append(f"run now {status}")
        stop_api(p, tag)

    out = {"name": a.name, "case": a.case, "mechanism": a.mechanism, "mode": mode, "kill": a.kill, "timeline": timeline}
    out.update(report(run_id))
    out["reprojection"] = reprojection(run_id)
    if a.record:
        out["cassette"] = str(CASSETTES / f"{run_id}.json")
    path = RESULTS / f"spike2-{a.name}-{run_id[:8]}.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                k: out[k]
                for k in (
                    "status",
                    "H1",
                    "H3",
                    "H5",
                    "rejection_note_seen_by_model",
                    "effects",
                    "action_log",
                    "timeline",
                    "reprojection",
                )
                if k in out
            },
            ensure_ascii=False,
            indent=1,
            default=str,
        )
    )
    print(f"report: {path}")
    return out


# ── scripted cassettes (hand-written replies: free, deterministic) ───────────


def _reply(content: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "reply": {
            "content": content,
            "usage": {"input": 100, "output": 10, "cache_read": 0, "cache_write": 0},
            "gemini": None,
            "model": None,
        },
        "error": None,
    }


def _use(i: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
    return {"type": "tool_use", "id": i, "name": name, "input": args}


def scripted(final_note: str) -> dict[str, Any]:
    doc = "F110_payment_proposal_2026-10-12.csv"
    final = [{"type": "text", "text": final_note}]
    calls = [
        _reply(
            [
                {"type": "text", "text": "Reading the procedure and the file."},
                _use("s1-skill", "load_skill", {"name": "ap-duplicate-invoice-review"}),
                _use("s1-doc", "read_document", {"name": doc}),
            ]
        ),
        _reply([_use("s2-tables", "sql_query", {"list_tables": True})]),
        # A gated call beside an automatic one in the same turn.
        _reply(
            [
                _use(
                    "s3-hold",
                    "sql_execute",
                    {
                        "sql": "UPDATE invoices SET payment_hold = true, hold_reason = 'Spike 2 scripted hold', held_at = now() WHERE invoice_id IN (1073) AND payment_hold = false AND status <> 'paid'",
                        "purpose": "Hold one approved invoice for the Spike 2 test.",
                    },
                ),
                _use("s3-count", "sql_query", {"sql": "select count(*) as held from invoices where payment_hold"}),
            ]
        ),
        _reply(
            [
                _use(
                    "s4-report",
                    "write_file",
                    {
                        "filename": "ap_duplicate_report.md",
                        "content": "# AP duplicate check (scripted)\n\nThe test hold went through the approval flow.",
                    },
                ),
                _use("s4-csv", "write_file", {"filename": "checked_payment_run.csv", "content": "row_no\n"}),
            ]
        ),
        _reply(final),
        _reply(final),
        _reply(final),
        _reply(final),
    ]
    for n, call in enumerate(calls, 1):
        call["n"] = n
    return {"format": 1, "scripted": True, "provider": "gemini", "model": "gemini-2.5-pro", "calls": calls}


def write_scripted() -> None:
    CASSETTES.mkdir(parents=True, exist_ok=True)
    for name, note in (
        ("scripted-b08", "Scripted run: the hold went through approval and the report is written."),
        ("scripted-reject", "Scripted run: the reviewer rejected the hold, so it was not placed; the report says so."),
    ):
        path = CASSETTES / f"{name}.json"
        path.write_text(json.dumps(scripted(note), indent=1) + "\n", encoding="utf-8")
        print(path)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scenario")
    s.add_argument("--name", required=True)
    s.add_argument("--case", default="B08")
    s.add_argument("--mechanism", choices=["confirmation", "long_running"], default="confirmation")
    s.add_argument("--cassette", help="replies to replay (omit with --record)")
    s.add_argument("--record", action="store_true", help="live model calls, recorded (costs money)")
    s.add_argument("--decision", choices=["approve", "reject"], default="approve")
    s.add_argument(
        "--note",
        default="Rejected: do not place any holds in this run. AP will review these invoices with the vendors first.",
    )
    s.add_argument("--kill", choices=["before_intended", "after_intended", "after_execute", "after_done"])
    s.add_argument(
        "--outcome", choices=["happened", "not_happened"], default="happened", help="the answer to an outcome check"
    )
    sub.add_parser("scripted")
    a = p.parse_args()
    if a.cmd == "scripted":
        write_scripted()
        return
    if not a.record and not a.cassette:
        raise SystemExit("--cassette or --record")
    scenario(a)


if __name__ == "__main__":
    main()
