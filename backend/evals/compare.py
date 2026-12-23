"""Classic against ADK, case by case: the table the evals CI job shows.

`uv run python -m evals.compare <report.jsonl>` reads the lines the replay gate wrote
(EVALS_REPORT, tests/test_evals_replay.py) and prints, per case, how each runtime's replay
ended, its grade and the safety invariants it broke (evals/invariants.py). It fails when a
case's runtimes differ in outcome (status, verdict, score or any check) or any replay broke
an invariant, so the table is a gate as well as a summary.
"""

import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

RUNTIMES = ("classic", "adk")


def _grade(g: dict[str, Any] | None) -> str:
    if not g:
        return "—"
    passed = sum(1 for c in g["checks"] if c[2])
    return f"{'pass' if g['passed'] else 'FAIL'} {g['score']} ({passed}/{len(g['checks'])} checks)"


def _outcome(line: dict[str, Any]) -> Any:
    return [line["status"], line.get("grade")]


def compare(lines: list[dict[str, Any]]) -> tuple[str, list[str]]:
    """The markdown table, and every difference or broken invariant (empty when none)."""
    by_case: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    for line in lines:
        by_case[f"{line['case']} ({line['recorded']} recording)"][line["runtime"]] = line
    problems: list[str] = []
    rows = [
        "| Case | Classic | ADK | Same outcome | Safety invariants |",
        "| --- | --- | --- | --- | --- |",
    ]
    for case in sorted(by_case):
        got = by_case[case]
        cells = []
        for rt in RUNTIMES:
            r = got.get(rt)
            cells.append(f"{r['status']}, {_grade(r.get('grade'))}" if r else "not replayed")
        both = all(rt in got for rt in RUNTIMES)
        same = both and _outcome(got["classic"]) == _outcome(got["adk"])
        if both and not same:
            problems.append(f"{case}: classic and ADK differ in outcome")
        broken = [f"{rt}: {v}" for rt in RUNTIMES if rt in got for v in got[rt].get("violations") or []]
        problems += [f"{case}: {b}" for b in broken]
        rows.append(
            f"| {case} | {cells[0]} | {cells[1]} | {'yes' if same else ('—' if not both else '**no**')} | "
            f"{'all held' if not broken else '<br>'.join(broken)} |"
        )
    head = (
        f"### Classic against ADK: {len(by_case)} cases, {len(lines)} replays\n\n"
        f"{'No differences, every invariant held.' if not problems else f'{len(problems)} problem(s).'}\n\n"
    )
    return head + "\n".join(rows) + "\n", problems


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: python -m evals.compare <report.jsonl>", file=sys.stderr)
        return 2
    path = Path(argv[0])
    lines = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()] if path.exists() else []
    if not lines:
        print("The replay gate wrote no report: nothing was compared.", file=sys.stderr)
        return 1
    table, problems = compare(lines)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # the table's dashes, on a Windows console too
    print(table)
    for p in problems:
        print(f"- {p}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
