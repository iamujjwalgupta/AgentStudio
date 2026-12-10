"""The eval cases, by suite: the smoke cases defined here, and every case of the Finance
suites in `evals/suites/<suite>/` (the lighthouse agents: trial_balance, ap_duplicate,
bank_rec), each graded by evals/grade.py.

A case names its agent's spec, what the run is given (values, input text, the files and
skills its workspace holds) and how its approvals are decided. A *scripted* smoke case also
carries the provider's replies, so `python -m evals.record` can make its cassette with no
key and no cost. A suite case is recorded live (R6) or from an earlier recording's replies
(`evals.record --from`); its cassette is then the source of truth.

Cassettes and what each run is expected to leave behind live under
`evals/cassettes/<suite>/<case>/<runtime>.json` and `<runtime>.expected.json`.
"""

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

CASSETTES = Path(__file__).parent / "cassettes"
SUITES = Path(__file__).parent / "suites"
REPO = Path(__file__).resolve().parents[2]
RUNTIMES = ("classic", "adk")


def _fc(name: str, args: dict[str, Any]) -> dict[str, Any]:
    return {"functionCall": {"name": name, "args": args}}


def reply(*parts: dict[str, Any], tokens: tuple[int, int] = (100, 20)) -> dict[str, Any]:
    """One Gemini generateContent reply, as the provider sends it."""
    return {
        "candidates": [{"content": {"role": "model", "parts": list(parts)}}],
        "usageMetadata": {"promptTokenCount": tokens[0], "candidatesTokenCount": tokens[1]},
    }


@dataclass(frozen=True)
class Case:
    suite: str
    id: str
    spec: dict[str, Any]
    values: dict[str, Any] = field(default_factory=dict)
    input: str = ""
    decisions: tuple[dict[str, Any], ...] = ()
    script: tuple[dict[str, Any], ...] = ()
    # A suite case: the skills and files its workspace holds (paths from the repository's
    # root), the case as its suite defines it (what the grader reads), and whether it works
    # on a ledger database (the AP-duplicate suite), which this harness does not make yet.
    skills: tuple[dict[str, Any], ...] = ()
    files: tuple[str, ...] = ()
    graded: dict[str, Any] | None = None
    ledger: bool = False

    @property
    def key(self) -> str:
        return f"{self.suite}/{self.id}"

    def cassette(self, runtime: str) -> Path:
        return CASSETTES / self.suite / self.id / f"{runtime}.json"

    def expected(self, runtime: str) -> Path:
        return CASSETTES / self.suite / self.id / f"{runtime}.expected.json"


_CHECKER: dict[str, Any] = {
    "name": "Payment run checker",
    "purpose": "Check the week's payment run for anything that should not be paid.",
    "steps": ["Read the payment run.", "Present what you found."],
    "sources": [],
    "tools": [],
    "inputs": [{"key": "period", "label": "Period", "type": "text", "required": True}],
    "output": {"format": "markdown", "instructions": ""},
    "guardrails": {"maxSteps": 8},
}

CASES: dict[str, Case] = {
    c.key: c
    for c in (
        # The engine's own path, end to end: a result presented through present_result (a
        # side-effecting tool, logged on ADK), the end-of-run checks, and the final answer.
        Case(
            suite="smoke",
            id="S01",
            spec=_CHECKER,
            values={"period": "7 Oct 2026"},
            script=(
                reply(
                    {"text": "The run has 14 invoices; none is paid twice."},
                    _fc(
                        "present_result",
                        {
                            "title": "Payment run check — 7 Oct 2026",
                            "summary": "14 invoices checked. No duplicates and nothing to hold.",
                            "currency": "INR",
                            "kpis": [
                                {"label": "Invoices checked", "value": "14", "format": "integer"},
                                {"label": "Duplicates", "value": "0", "format": "integer", "tone": "good"},
                            ],
                        },
                    ),
                ),
                reply({"text": "Final: 14 invoices checked, no duplicates, nothing to hold."}),
                reply({"text": "Final: 14 invoices checked, no duplicates, nothing to hold."}),
                reply({"text": "Final: 14 invoices checked, no duplicates, nothing to hold."}),
            ),
        ),
    )
}


def _test_spec(spec: dict[str, Any]) -> dict[str, Any]:
    """The frozen spec as an eval runs it: started by hand, never on a schedule. Its skills
    are named here and given the workspace's own ids when the workspace is made."""
    out = json.loads(json.dumps(spec))
    if (out.get("trigger") or {}).get("type") == "schedule":
        out["trigger"] = {"type": "manual"}
    return out


def suite_cases() -> list[Case]:
    out = []
    for folder in sorted(p for p in SUITES.iterdir() if (p / "cases.json").exists()):
        fixture = json.loads((folder / "agent.json").read_text(encoding="utf-8"))
        cases = json.loads((folder / "cases.json").read_text(encoding="utf-8"))["testCases"]
        spec = _test_spec(fixture["spec"])
        for c in cases:
            out.append(
                Case(
                    suite=folder.name,
                    id=c["id"],
                    spec=spec,
                    values=dict(c.get("inputs") or {}),
                    input=c.get("input", ""),
                    decisions=tuple(c.get("decisions") or ()),
                    skills=tuple(fixture.get("skills") or ()),
                    files=tuple(c.get("files") or ()),
                    graded=c,
                    ledger=bool(spec.get("sources")),
                )
            )
    return out


CASES.update({c.key: c for c in suite_cases()})


def with_cassettes() -> list[tuple[Case, str]]:
    """Every (case, runtime) that has a cassette and an expected snapshot."""
    return [(c, rt) for c in CASES.values() for rt in RUNTIMES if c.cassette(rt).exists() and c.expected(rt).exists()]
