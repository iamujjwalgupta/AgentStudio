"""Three steps before a run would be stopped, the agent is told to finish: write its
files and give its answer. Phase 0 found a run (agent B, case B05) stopped at its step
budget with nothing written for the user."""

import pytest

from app.engine.orchestrator import budget_warning
from tests import test_figures
from tests.conftest import needs_db
from tests.test_figures import _run, call, say

TOTAL = "select sum(amount) as total from payment_run"


def test_the_warning_names_what_to_finish():
    spec = {"tools": [{"id": "write_file"}], "output": {"format": "Markdown report and checked CSV"}}
    assert budget_warning(spec, 3) == (
        "You have 3 steps left before this run is stopped. Use them to finish: do not start new checks. Write the "
        "files your procedure requires now (write_file). Then give your final answer (Markdown report and checked "
        "CSV), and say in it what you could not check."
    )
    assert "write_file" not in budget_warning({"tools": [], "output": {"format": ""}}, 2)


@needs_db
async def test_an_agent_near_its_step_budget_is_told_to_finish(api, seed, tmp_path, monkeypatch):
    # maxSteps 2: the run is stopped after 6 model calls, so the 4th is told 3 remain.
    monkeypatch.setattr(test_figures, "SPEC", {**test_figures.SPEC, "guardrails": {"maxSteps": 2}})
    replies = [call(("query_files", {"sql": TOTAL}))] * 3 + [say("Total ₹2,57,501.00."), say("Total ₹2,57,501.00.")]
    body, sent, _ = await _run(api, seed, tmp_path, replies)

    assert body["run"]["status"] == "completed", body["run"]["error"]
    told = [
        p.get("text", "")
        for request in sent
        for p in request["contents"][-1]["parts"]
        if "steps left before this run is stopped" in p.get("text", "")
    ]
    assert len(told) == 1
    assert "You have 3 steps left" in told[0]
    assert "steps left" in str(sent[3]["contents"][-1]) and "steps left" not in str(sent[2]["contents"][-1])


@pytest.mark.parametrize("left", [1, 2, 3])
def test_any_count_is_said(left):
    assert budget_warning({}, left).startswith(f"You have {left} steps left")


@needs_db
async def test_at_the_budget_the_agent_may_still_answer_and_the_run_is_marked_for_review(
    api, seed, tmp_path, monkeypatch
):
    # maxSteps 1: stopped after 5 model calls; the 6th has no tools and must answer.
    monkeypatch.setattr(test_figures, "SPEC", {**test_figures.SPEC, "guardrails": {"maxSteps": 1}})
    replies = [call(("query_files", {"sql": TOTAL}))] * 5 + [say("Total ₹2,57,501.00; nothing else was checked.")]
    body, sent, _ = await _run(api, seed, tmp_path, replies)

    assert body["run"]["status"] == "completed", body["run"]["error"]
    assert body["run"]["output"] == "Total ₹2,57,501.00; nothing else was checked."
    last = sent[-1]
    assert "tools" not in last or not last["tools"]
    assert "Your steps are used up" in str(last["contents"][-1])
    assert body["run"]["review"]["status"] == "needs_review"
    assert body["run"]["review"]["issues"][0]["check"] == "budget"


@needs_db
async def test_an_agent_that_still_does_not_answer_fails(api, seed, tmp_path, monkeypatch):
    monkeypatch.setattr(test_figures, "SPEC", {**test_figures.SPEC, "guardrails": {"maxSteps": 1}})
    replies = [call(("query_files", {"sql": TOTAL}))] * 5 + [say("")]
    body, _, _ = await _run(api, seed, tmp_path, replies)
    assert (body["run"]["status"], body["run"]["error"]) == ("failed", "The run exceeded its step budget.")


@needs_db
async def test_one_that_made_files_but_does_not_answer_hands_them_back_for_review(api, seed, tmp_path, monkeypatch):
    # Phase 0, agent A with a Word contract on Flash: a report written, then nothing at the budget.
    monkeypatch.setattr(test_figures, "SPEC", {**test_figures.SPEC, "guardrails": {"maxSteps": 1}})
    report = ("write_file", {"filename": "report.md", "content": "# Run\nTotal: ₹2,57,501.00 across 3 lines"})
    replies = [call(("query_files", {"sql": TOTAL}))] * 4 + [call(report), say("")]
    body, _, _ = await _run(api, seed, tmp_path, replies)

    assert body["run"]["status"] == "completed", body["run"]["error"]
    assert body["run"]["output"].startswith("This run used its whole step budget before the agent gave a final answer.")
    assert [f["name"] for f in body["outputs"]] == ["report.md"]
    assert body["run"]["review"]["status"] == "needs_review"
    assert body["run"]["review"]["issues"][0] == {
        "check": "budget",
        "message": "The run used its whole step budget and the agent gave no final answer: the answer shown is the "
        "platform's.",
    }
