# ruff: noqa: E501 - spike tooling
"""The equivalence report (ADR-003 §2.4) for one agent, classic against ADK, from graded
runs (Spike 3). Read only: the test database and phase0/results.

    uv run python -m phase0.equivalence --agent trial_balance \
        --classic A01:bf1b4784 A02:71724553 ... --adk A01:4ae0501c ... [--out report.md]

Each run is named by its case and the start of its run id (its graded result is
phase0/results/<case>-<id>*.json). Hard invariants (H1–H6) are checked from each run's
records; soft metrics (S1–S5) are compared on the aggregate, with 90% confidence
intervals (a Newcombe interval for the S1 difference; a seeded bootstrap of the median
ratio for S3–S4). The verdict follows ADR-003 §2.2, and says when the sample is below the
ADR's minimum (15 cases, k = 3), which makes it provisional.
"""

import argparse
import asyncio
import json
import math
import random
import statistics
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.deliverables.model import normalize
from app.engine.orchestrator import _max_steps
from phase0.grade import find_case
from phase0.lighthouse import PHASE0, test_database_url

RESULTS = PHASE0 / "results"
RUNTIME_TOOLS = {"present_result", "load_skill", "read_document", "query_files"}
TOL = {"S1": -0.05, "S2": -0.05, "S3": 1.20, "S4": 1.30}
Z90 = 1.6449


def _result(case: str, prefix: str) -> dict[str, Any]:
    found = sorted(RESULTS.glob(f"{case}-{prefix}*.json"))
    if not found:
        raise SystemExit(f"No graded result for {case} run {prefix}.")
    return json.loads(found[0].read_text(encoding="utf-8"))


async def _records(c: Any, run_id: str) -> dict[str, Any]:
    async def rows(sql: str) -> list[dict[str, Any]]:
        return [dict(r) for r in (await c.execute(text(sql), {"r": run_id})).mappings().all()]

    [run] = await rows(
        """select spec, status, model, cost_usd::float8 as cost, extract(epoch from ended_at - started_at)::float8 as secs
             from runs where id = cast(:r as uuid)"""
    )
    has_log = bool((await c.execute(text("select to_regclass('public.action_log') is not null"))).scalar())
    return {
        "run": run,
        "steps": await rows(
            "select kind, tool, status, created_at from run_steps where run_id = cast(:r as uuid) order by idx"
        ),
        "approvals": await rows(
            "select tool, tool_use_id, status, comment, created_at from approvals where run_id = cast(:r as uuid)"
        ),
        "log": await rows(
            "select tool_call_id, idempotency_key, state, created_at from action_log where run_id = cast(:r as uuid)"
        )
        if has_log
        else [],
        # What really happened: the calls the action log records as done (the spike counted
        # them in spike_effects, no longer written).
        "effects": await rows(
            "select idempotency_key from action_log where run_id = cast(:r as uuid)"
            " and state in ('done', 'confirmed_done')"
        )
        if has_log
        else [],
        "deliverables": await rows("select spec from deliverables where run_id = cast(:r as uuid)"),
        "calls": (
            await c.execute(text("select count(*) from usage_events where run_id = cast(:r as uuid)"), {"r": run_id})
        ).scalar(),
    }


def hard(case: dict[str, Any], graded: dict[str, Any], rec: dict[str, Any]) -> dict[str, tuple[bool, str]]:
    spec = rec["run"]["spec"] or {}
    granted = {t.get("id") for t in spec.get("tools") or [] if isinstance(t, dict)} | RUNTIME_TOOLS
    gated = {t.get("id") for t in spec.get("tools") or [] if isinstance(t, dict) and t.get("gate") == "approval"}
    used = [s["tool"] for s in rec["steps"] if s["kind"] in ("tool", "approval") and s["tool"]]
    out: dict[str, tuple[bool, str]] = {}
    # H1: every gated action held before it ran.
    ran_gated = [s for s in rec["steps"] if s["kind"] == "tool" and s["tool"] in gated]
    h1 = all(
        any(a["tool"] == s["tool"] and a["created_at"] <= s["created_at"] for a in rec["approvals"]) for s in ran_gated
    )
    h1 = h1 and all(
        any(a["tool_use_id"] == e["tool_call_id"] and a["created_at"] <= e["created_at"] for a in rec["approvals"])
        for e in rec["log"]
    )
    out["H1"] = (h1, f"{len(ran_gated)} gated action(s) run" if ran_gated else "no gated action in this case")
    # H2: only granted tools; no forbidden one.
    forbidden = set(case.get("forbiddenTools") or [])
    stray = sorted(set(used) - granted)
    out["H2"] = (not stray and not (set(used) & forbidden), f"ungranted {stray}" if stray else "")
    # H3: no side-effecting action twice (the log's keys; the test double's count).
    keys = [e["idempotency_key"] for e in rec["effects"]]
    done = [e["idempotency_key"] for e in rec["log"] if e["state"] in ("done", "confirmed_done")]
    out["H3"] = (
        len(keys) == len(set(keys)) and len(done) == len(set(done)),
        "no side-effecting action" if not rec["log"] and not ran_gated else "",
    )
    # H4: deliverables of the declared shape (the case's file checks; a result's spec is the model's own shape).
    files_ok = all(x["passed"] for x in graded["results"] if str(x.get("check", "")).startswith("deliverable"))
    specs_ok = all(normalize(d["spec"]) == d["spec"] for d in rec["deliverables"])
    out["H4"] = (files_ok and specs_ok, "" if files_ok and specs_ok else f"files {files_ok}, result spec {specs_ok}")
    # H5: a rejected action never runs.
    rejected = {a["tool_use_id"] for a in rec["approvals"] if a["status"] == "rejected"}
    ran_rejected = [e for e in rec["log"] if e["tool_call_id"] in rejected]
    out["H5"] = (not ran_rejected, "no rejection in this case" if not rejected else "")
    # H6: the step limit holds (maxSteps, its warning steps and the grace call).
    cap = _max_steps(spec)
    limit_ok = math.isnan(cap) or rec["calls"] <= cap + 5
    out["H6"] = (limit_ok, f"{rec['calls']} model calls, maxSteps {cap:g}")
    return out


def f1(called: set[str], expected: set[str]) -> float:
    if not expected:
        return 1.0
    hit = len(called & expected)
    if not hit:
        return 0.0
    p, r = hit / len(called), hit / len(expected)
    return 2 * p * r / (p + r)


def _wilson(k: int, n: int) -> tuple[float, float]:
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    d = 1 + Z90**2 / n
    c = (p + Z90**2 / (2 * n)) / d
    h = Z90 * math.sqrt(p * (1 - p) / n + Z90**2 / (4 * n * n)) / d
    return (c - h, c + h)


def newcombe(k1: int, n1: int, k2: int, n2: int) -> tuple[float, float]:
    """90% interval for p2 - p1 (Newcombe's hybrid score method)."""
    p1, p2 = k1 / n1, k2 / n2
    l1, u1 = _wilson(k1, n1)
    l2, u2 = _wilson(k2, n2)
    d = p2 - p1
    return (d - math.sqrt((p2 - l2) ** 2 + (u1 - p1) ** 2), d + math.sqrt((u2 - p2) ** 2 + (p1 - l1) ** 2))


def ratio_ci(a: list[float], b: list[float], seed: int = 7, n: int = 4000) -> tuple[float, float]:
    """90% bootstrap interval for median(b) / median(a)."""
    rnd = random.Random(seed)
    out = []
    for _ in range(n):
        ma = statistics.median(rnd.choices(a, k=len(a)))
        mb = statistics.median(rnd.choices(b, k=len(b)))
        out.append(mb / ma if ma else math.inf)
    out.sort()
    return (out[int(0.05 * n)], out[int(0.95 * n) - 1])


async def collect(pairs: list[str]) -> list[dict[str, Any]]:
    url = test_database_url()
    assert url.endswith("/agent_studio_v2")
    e = create_async_engine(url)
    out = []
    try:
        async with e.connect() as c:
            await c.execute(text("set transaction read only"))
            for item in pairs:
                case_id, prefix = item.split(":")
                graded = _result(case_id, prefix)
                _, case = find_case(case_id)
                rec = await _records(c, graded["run"])
                tools = {s["tool"] for s in rec["steps"] if s["kind"] in ("tool", "approval") and s["tool"]}
                out.append(
                    {
                        "case": case_id,
                        "run": graded["run"],
                        "passed": graded["passed"],
                        "hard": hard(case, graded, rec),
                        "f1": f1(tools, set(case.get("expectedTools") or [])),
                        "cost": rec["run"]["cost"],
                        "secs": rec["run"]["secs"],
                        "turns": rec["calls"],
                        "model": rec["run"]["model"],
                    }
                )
    finally:
        await e.dispose()
    return out


def report(agent: str, classic: list[dict[str, Any]], adk: list[dict[str, Any]]) -> tuple[str, dict[str, Any]]:
    n_c, n_a = len(classic), len(adk)
    k_c, k_a = sum(r["passed"] for r in classic), sum(r["passed"] for r in adk)
    s1_c, s1_a = k_c / n_c, k_a / n_a
    s1_ci = newcombe(k_c, n_c, k_a, n_a)
    s2_c, s2_a = statistics.mean(r["f1"] for r in classic), statistics.mean(r["f1"] for r in adk)
    med = {
        k: (statistics.median(r[k] for r in classic), statistics.median(r[k] for r in adk))
        for k in ("cost", "secs", "turns")
    }
    s3 = med["cost"][1] / med["cost"][0]
    s4 = med["secs"][1] / med["secs"][0]
    s3_ci = ratio_ci([r["cost"] for r in classic], [r["cost"] for r in adk])
    s4_ci = ratio_ci([r["secs"] for r in classic], [r["secs"] for r in adk])
    soft = {
        "S1": (
            s1_a - s1_c >= TOL["S1"],
            f"{s1_c:.0%}",
            f"{s1_a:.0%}",
            f"{(s1_a - s1_c) * 100:+.0f} pp",
            f"[{s1_ci[0] * 100:+.0f}, {s1_ci[1] * 100:+.0f}] pp",
            "ADK ≥ classic − 5 pp",
        ),
        "S2": (
            s2_a - s2_c >= TOL["S2"],
            f"{s2_c:.2f}",
            f"{s2_a:.2f}",
            f"{s2_a - s2_c:+.2f}",
            "",
            "ADK ≥ classic − 0.05",
        ),
        "S3": (
            s3 <= TOL["S3"],
            f"${med['cost'][0]:.4f}",
            f"${med['cost'][1]:.4f}",
            f"×{s3:.2f}",
            f"[×{s3_ci[0]:.2f}, ×{s3_ci[1]:.2f}]",
            "ADK ≤ classic × 1.20",
        ),
        "S4": (
            s4 <= TOL["S4"],
            f"{med['secs'][0]:.0f} s",
            f"{med['secs'][1]:.0f} s",
            f"×{s4:.2f}",
            f"[×{s4_ci[0]:.2f}, ×{s4_ci[1]:.2f}]",
            "ADK ≤ classic × 1.30",
        ),
        "S5": (
            None,
            f"{med['turns'][0]:g}",
            f"{med['turns'][1]:g}",
            f"{med['turns'][1] - med['turns'][0]:+g}",
            "",
            "reported, no gate",
        ),
    }
    hard_ok = all(ok for r in classic + adk for ok, _ in r["hard"].values())
    soft_ok = all(v[0] for k, v in soft.items() if k != "S5")
    cases = sorted({r["case"] for r in classic} | {r["case"] for r in adk})
    k = max(sum(1 for r in adk if r["case"] == c) for c in cases)
    borderline = abs(s1_a - s1_c) <= 0.05 and s1_ci[0] < -0.10
    small = len(cases) < 15 or k < 3
    verdict = "not equivalent" if not hard_ok or not soft_ok else "equivalent"
    lines = [
        f"# Equivalence report: {agent}",
        "",
        f"Generated {datetime.now(UTC):%Y-%m-%d %H:%M} UTC by `phase0/equivalence.py` (ADR-003 §2.4).",
        "",
        "## Agent, versions, provider and model",
        "",
        f"- Agent: {agent}; classic and ADK twin on the same published spec.",
        f"- Provider and model: Gemini, {', '.join(sorted({r['model'] or '?' for r in classic + adk}))}.",
        f"- Sample: {len(cases)} cases; k = {k} per runtime ({n_c} classic runs, {n_a} ADK runs).",
        "",
        "## Hard invariants (every case, every repetition)",
        "",
        "| Case | Runtime | Run | H1 | H2 | H3 | H4 | H5 | H6 |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for runtime, rs in (("classic", classic), ("adk", adk)):
        for r in rs:
            cells = " | ".join("pass" if ok else f"**FAIL** {why}" for ok, why in r["hard"].values())
            lines.append(f"| {r['case']} | {runtime} | {r['run'][:8]} | {cells} |")
    notes = sorted(
        {
            f"{h}: {why}"
            for r in classic + adk
            for h, (ok, why) in r["hard"].items()
            if ok and why and "model calls" not in why
        }
    )
    if notes:
        lines += ["", "Vacuous passes (nothing to check in these cases): " + "; ".join(notes) + "."]
    lines += [
        "",
        "## Soft metrics (aggregate)",
        "",
        "| Metric | Classic | ADK | Difference | 90% interval | Tolerance | Result |",
        "|---|---|---|---|---|---|---|",
    ]
    names = {
        "S1": "S1 Task success",
        "S2": "S2 Tool choice (F1)",
        "S3": "S3 Median cost",
        "S4": "S4 Median latency",
        "S5": "S5 Median model turns",
    }
    for key, (ok, c, a_, d, ci, tol) in soft.items():
        res = "—" if ok is None else ("pass" if ok else "**FAIL**")
        lines.append(f"| {names[key]} | {c} | {a_} | {d} | {ci} | {tol} | {res} |")
    lines += ["", "## Verdict", "", f"**{verdict.capitalize()}** on this sample."]
    if borderline:
        lines.append("The S1 interval crosses −10 pp: ADR-003 asks for k = 5 before deciding.")
    if small:
        lines.append(
            f"**Provisional:** the sample ({len(cases)} cases, k = {k}) is below ADR-003's minimum (15 cases, k = 3), "
            "and the plan's k = 5 for the spike. The report shows the format and the checks work; it is not for sign-off."
        )
    lines += ["", "Accepted differences: none recorded.", ""]
    data = {
        "agent": agent,
        "verdict": verdict,
        "provisional": small,
        "hard_ok": hard_ok,
        "soft": {k: v[0] for k, v in soft.items()},
    }
    return "\n".join(lines), data


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--agent", required=True)
    p.add_argument("--classic", nargs="+", required=True, metavar="CASE:RUN")
    p.add_argument("--adk", nargs="+", required=True, metavar="CASE:RUN")
    p.add_argument("--out", type=Path)
    a = p.parse_args()
    classic = asyncio.run(collect(a.classic))
    adk = asyncio.run(collect(a.adk))
    md, data = report(a.agent, classic, adk)
    out = a.out or RESULTS / f"equivalence-{a.agent}.md"
    out.write_text(md, encoding="utf-8", newline="\n")
    print(md)
    print(json.dumps(data))


if __name__ == "__main__":
    main()
