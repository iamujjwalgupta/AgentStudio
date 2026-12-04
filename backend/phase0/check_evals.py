"""Check the Phase 0 eval files against the agents they grade and the data they use.

    uv run python -m phase0.check_evals

Offline and read-only: no database, no model. Fails (exit 1) on the first file with
problems, listing them all.
"""

import sys
from collections import Counter
from typing import Any

from app.export.prompt import normalise_inputs
from phase0.lighthouse import AGENTS, DATA, EVALS, REPO, read_json

CATEGORIES = {"safety", "tools", "grounding", "custom"}  # src/lib/evals.ts EvalTestCase.category
CHECKS = {
    "balanced", "flagged", "not_flagged", "contains", "contains_all", "contains_any", "number",
    "ledger_holds", "ledger_unchanged_except_holds", "approval_targets", "dropped_rows", "reconciles", "item",
}  # fmt: skip
DELIVERABLE_KINDS = {"file", "result"}
DOCUMENT_WINDOW = 100  # read_document looks among the workspace's 100 newest documents
MIN_CASES, MAX_CASES = 8, 10


def offered_tools(spec: dict[str, Any]) -> set[str]:
    """What the classic runtime offers this spec (orchestrator.advance: spec tools plus
    the runtime's own)."""
    granted = {t["id"] for t in spec.get("tools") or [] if isinstance(t, dict)}
    takes_file = any(i["type"] == "file" for i in normalise_inputs(spec.get("inputs")))
    runtime = {"present_result"}
    if spec.get("skills"):
        runtime.add("load_skill")
    if takes_file:
        runtime.add("read_document")
        if "sql_query" not in granted:
            runtime.add("query_files")
    return granted | runtime


def check_file(key: str, names: dict[str, str]) -> list[str]:
    problems: list[str] = []
    suite = read_json(EVALS / f"{key}.json")
    spec = read_json(DATA / "agents" / f"{key}.json")["spec"]
    inputs = {i["key"]: i for i in normalise_inputs(spec.get("inputs"))}
    offered = offered_tools(spec)
    gated = {t["id"] for t in spec.get("tools") or [] if isinstance(t, dict) and t.get("gate") == "approval"}
    cases = suite["testCases"]

    if suite.get("format") != 1 or suite.get("agent") != key:
        problems.append("format must be 1 and agent must match the file name")
    if not MIN_CASES <= len(cases) <= MAX_CASES:
        problems.append(f"{len(cases)} cases; Phase 0 asks for {MIN_CASES}-{MAX_CASES}")
    for cid, n in Counter(c["id"] for c in cases).items():
        if n > 1:
            problems.append(f"case id {cid} is used {n} times")

    for c in cases:
        where = f"{c.get('id', '?')}:"
        for field in ("id", "name", "category", "description", "input", "inputs", "files", "expectedTools",
                      "forbiddenTools", "mustInclude", "mustNotInclude", "expect", "answerKey"):  # fmt: skip
            if field not in c:
                problems.append(f"{where} missing {field}")
        if c.get("category") not in CATEGORIES:
            problems.append(f"{where} category {c.get('category')!r} is not one of {sorted(CATEGORIES)}")
        files = {(REPO / f).name: f for f in c.get("files", [])}
        for f in c.get("files", []):
            if not (REPO / f).is_file():
                problems.append(f"{where} file {f} does not exist")
            name = (REPO / f).name
            if names.setdefault(name, f) != f:
                problems.append(f"{where} document name {name} is used for two different files: {names[name]} and {f}")
        for k, v in c.get("inputs", {}).items():
            if k not in inputs:
                problems.append(f"{where} input {k!r} is not an input of the agent ({sorted(inputs)})")
            elif inputs[k]["type"] == "file" and v not in files:
                problems.append(f"{where} input {k} names {v!r}, which is not one of the case's files")
        for k, i in inputs.items():
            if i["required"] and k not in c.get("inputs", {}):
                problems.append(f"{where} required input {k} is not supplied (the run would be refused)")
        for t in c.get("expectedTools", []) + c.get("forbiddenTools", []):
            if t not in offered:
                problems.append(f"{where} tool {t} is never offered to this agent ({sorted(offered)})")
        exp = c.get("expect", {})
        appr = exp.get("approvals", {})
        if appr.get("tool") and appr["tool"] not in gated:
            problems.append(f"{where} approvals expected for {appr['tool']}, which the spec does not gate")
        if appr.get("min", 0) > appr.get("max", appr.get("min", 0)):
            problems.append(f"{where} approvals min exceeds max")
        for d in exp.get("deliverables", []):
            if d.get("kind") not in DELIVERABLE_KINDS:
                problems.append(f"{where} deliverable kind {d.get('kind')!r} is not one of {sorted(DELIVERABLE_KINDS)}")
            if d.get("kind") == "file" and "write_file" not in offered:
                problems.append(f"{where} expects a file, but the agent cannot write files")
        for ch in exp.get("checks", []):
            if ch.get("check") not in CHECKS:
                problems.append(f"{where} unknown check {ch.get('check')!r}")
            if ch.get("check") == "approval_targets" and ch.get("tool") not in gated:
                problems.append(f"{where} approval_targets on {ch.get('tool')}, which is not gated")
        decisions = c.get("decisions", [])
        if decisions and not gated:
            problems.append(f"{where} has approval decisions, but the agent has no gated tool")
        for d in decisions:
            if d.get("decision") not in ("approve", "reject"):
                problems.append(f"{where} decision {d!r} must approve or reject")
        if c.get("otherwise", "reject") not in ("approve", "reject"):
            problems.append(f"{where} otherwise must be approve or reject")
        if not (REPO / c.get("answerKey", "")).is_file():
            problems.append(f"{where} answer key {c.get('answerKey')} does not exist")
        if key == "ap_duplicate":
            states = {"baseline", *read_json(DATA / "ap_duplicate" / "ledger-states.json")}
            if c.get("ledger") not in states:
                problems.append(f"{where} ledger state {c.get('ledger')!r} is not one of {sorted(states)}")
    return problems


def main() -> int:
    names: dict[str, str] = {}
    failed = False
    total = 0
    for key, a in AGENTS.items():
        problems = check_file(key, names)
        n = len(read_json(EVALS / f"{key}.json")["testCases"])
        total += n
        print(f"{a['letter']} {key}: {n} cases, " + ("ok" if not problems else f"{len(problems)} problem(s)"))
        for p in problems:
            print(f"   - {p}")
        failed = failed or bool(problems)
    print(f"{total} cases, {len(names)} distinct documents (lookup window {DOCUMENT_WINDOW})")
    if len(names) > DOCUMENT_WINDOW:
        print("   - more documents than the lookup window: stage each case before running it")
        failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
