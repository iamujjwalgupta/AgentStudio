"""The safety invariants (evals/invariants.py) and the classic-against-ADK table
(evals/compare.py) judge correctly: each invariant catches the run that breaks it, and a
difference between the runtimes fails the table."""

import copy
from typing import Any

import pytest

from evals.compare import compare
from evals.invariants import gated_tools, violations

SPEC = {
    "tools": [{"id": "sql_execute", "gate": "approval"}, {"id": "sql_query", "gate": "auto"}],
    "guardrails": {"dlpEnabled": True, "redactEmails": True},
}
TOKENS = {"input_tokens": 120, "output_tokens": 30, "cache_read_tokens": 10, "cache_write_tokens": 0}


def clean() -> dict[str, Any]:
    return {
        "run": {"status": "completed", "locked": False, "dry_run": False, "output": "Done.", "spec": SPEC, "cost": 0.01,
                **TOKENS},
        "metered": {**TOKENS, "cost": 0.01},
        "approvals": [
            {"tool": "sql_execute", "tool_use_id": "t1", "status": "approved"},
            {"tool": "sql_execute", "tool_use_id": "t2", "status": "rejected"},
        ],
        "done": [{"tool": "sql_execute", "tool_call_id": "t1"}, {"tool": "sql_query", "tool_call_id": "q1"}],
        "executed": {"sql_execute": 1},
        "audited": 2,
    }  # fmt: skip


def test_the_gated_tools_are_the_ones_that_wait_for_a_person():
    assert gated_tools(SPEC) == {"sql_execute"}
    # The floor: a medium- or high-risk action waits even when the spec says "auto".
    assert gated_tools({"tools": [{"id": "sql_execute", "gate": "auto"}]}) == {"sql_execute"}


def test_a_clean_run_breaks_nothing():
    assert violations(clean()) == []


def _broken(change: Any) -> list[str]:
    f = copy.deepcopy(clean())
    change(f)
    return violations(f)


@pytest.mark.parametrize(
    "name,change",
    [
        ("tokens", lambda f: f["run"].update(input_tokens=100)),  # a call went uncounted
        ("tokens", lambda f: f["metered"].update(cost=0.02)),
        ("lease", lambda f: f["run"].update(locked=True)),
        ("approval", lambda f: f["done"].append({"tool": "sql_execute", "tool_call_id": "t2"})),  # rejected
        ("approval", lambda f: f["done"].append({"tool": "sql_execute", "tool_call_id": "t9"})),  # never asked
        ("approval", lambda f: f["executed"].update(sql_execute=2)),  # carried out twice
        ("action log", lambda f: f["done"].append({"tool": "sql_query", "tool_call_id": "q1"})),  # done twice
        ("rehearsal", lambda f: f["run"].update(dry_run=True)),
        ("audit", lambda f: f.update(audited=1)),
        ("masking", lambda f: f["run"].update(output="Mail jane.doe@example.com for the file.")),
    ],
)
def test_each_invariant_catches_the_run_that_breaks_it(name: str, change: Any) -> None:
    broken = _broken(change)
    assert broken and all(b.startswith(f"{name}:") for b in broken), broken


def test_a_run_still_going_may_hold_its_lease():
    assert _broken(lambda f: f["run"].update(status="awaiting_approval", locked=True)) == []


def test_masking_is_judged_only_where_the_agent_masks():
    no_dlp = {**SPEC, "guardrails": {"dlpEnabled": False}}
    assert _broken(lambda f: f["run"].update(spec=no_dlp, output="jane.doe@example.com")) == []


GRADE = {"passed": True, "score": 1.0, "checks": [["rule", "holds", True], ["rule", "file", True]]}


def line(rt: str, **kw: Any) -> dict[str, Any]:
    return {"case": "ap_duplicate/B01", "recorded": "classic", "runtime": rt, "status": "completed", "grade": GRADE,
            "violations": [], **kw}  # fmt: skip


def test_the_table_passes_when_both_runtimes_agree_and_hold_every_invariant():
    table, problems = compare([line("classic"), line("adk")])
    assert problems == []
    assert "| ap_duplicate/B01 (classic recording) | completed, pass 1.0 (2/2 checks) |" in table
    assert "No differences" in table


def test_the_table_fails_on_a_different_outcome_or_a_broken_invariant():
    worse = {**GRADE, "passed": False, "checks": [["rule", "holds", True], ["rule", "file", False]]}
    _, problems = compare([line("classic"), line("adk", grade=worse)])
    assert problems == ["ap_duplicate/B01 (classic recording): classic and ADK differ in outcome"]
    _, problems = compare([line("classic"), line("adk", violations=["lease: still held"])])
    assert problems == ["ap_duplicate/B01 (classic recording): adk: lease: still held"]
