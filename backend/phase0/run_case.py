# ruff: noqa: E501 - spike tooling
"""Run one eval case live through the API, decide its approvals as the case says, and
grade the run.

    uv run python -m phase0.run_case --case B01 [--api http://localhost:8011]

Needs an API serving agent_studio_v2 (DATABASE_URL set to the test database) and the
Phase 0 workspace's Gemini key. The case is staged first (its files, and for agent B
the ledger reset to its starting state). Calls the API as the workspace's owner with a
session signed locally from AUTH_SECRET: a test tool, never pointed at anything else.
The report is printed and saved under phase0/results/ (not committed).
"""

import argparse
import asyncio
import json
import sys
import time
from typing import Any

import httpx

from app.security.sessions import COOKIE, issue_token
from phase0.grade import find_case, grade_run, show
from phase0.lighthouse import OWNER_ID, PHASE0, agent_id, setting
from phase0.setup_lighthouse import stage

RESULTS = PHASE0 / "results"


async def run_case(case_id: str, api: str, limit_seconds: float, runtime: str = "classic") -> dict[str, Any]:
    key, case = find_case(case_id)
    await stage(case_id)
    token = issue_token(OWNER_ID, setting("AUTH_SECRET") or "")
    decisions = list(case.get("decisions", []))
    started = time.monotonic()
    async with httpx.AsyncClient(base_url=api, cookies={COOKIE: token}, timeout=900) as client:
        r = await client.post(
            "/api/runs", json={"agentId": agent_id(key, runtime), "input": case["input"], "values": case["inputs"]}
        )
        r.raise_for_status()
        run_id = r.json()["runId"]
        print(f"{case_id}: run {run_id} started")
        while True:
            body = (await client.get(f"/api/runs/{run_id}")).json()
            status = body["run"]["status"]
            if status == "awaiting_approval":
                for a in [a for a in body["approvals"] if a["status"] == "pending"]:
                    d = decisions.pop(0) if decisions else {"decision": case.get("otherwise", "reject")}
                    decision = "approved" if d["decision"] == "approve" else "rejected"
                    print(f"  {decision} {a['tool']} ({d.get('note', 'no note')})")
                    res = await client.post(
                        f"/api/approvals/{a['id']}", json={"decision": decision, "comment": d.get("note", "")}
                    )
                    res.raise_for_status()
                continue
            if status not in ("running",):
                break
            if time.monotonic() - started > limit_seconds:
                raise SystemExit(f"{case_id}: still {status} after {limit_seconds:.0f}s; see run {run_id}")
            await asyncio.sleep(3)
    print(f"  finished: {status} in {time.monotonic() - started:.0f}s")
    return await grade_run(run_id, case_id)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--case", required=True, action="append", help="a case id; repeat for several, run in turn")
    p.add_argument("--api", default="http://localhost:8011")
    p.add_argument("--timeout", type=float, default=1200)
    p.add_argument("--runtime", default="classic", choices=["classic", "adk"], help="the agent's ADK twin (Spike 1)")
    a = p.parse_args()
    RESULTS.mkdir(exist_ok=True)
    ok = True
    for case_id in a.case:
        report = asyncio.run(run_case(case_id, a.api, a.timeout, a.runtime))
        report["runtime"] = a.runtime
        show(report)
        out = RESULTS / f"{case_id}-{report['run']}.json"
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
        ok = ok and report["passed"]
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
