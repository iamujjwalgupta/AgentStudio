"""A run's result is shown summary-first: a short card beside the files it wrote. The
full dashboard is for agents whose output is one, or users who ask for one in their
own words. The platform decides, and records it on the result (deliverables.spec.view)."""

import json

import pytest

from app.engine.orchestrator import result_view
from app.export.prompt import SUMMARY
from tests import test_figures
from tests.conftest import needs_db
from tests.test_figures import _answer_to, _run, _sql, call, say


@pytest.mark.parametrize(
    ("fmt", "message", "view"),
    [
        ("Markdown report and checked CSV", "", "summary"),
        ("Dashboard with a bank reconciliation statement", "", "dashboard"),
        ("Short answer", "Show me this as a dashboard please", "dashboard"),
        ("Short answer", "chart the removals by vendor", "dashboard"),
        ("Short answer", "Which suppliers should I chase first?", "summary"),
    ],
)
def test_who_gets_a_dashboard(fmt, message, view):
    assert result_view({"output": {"format": fmt}}, message) == view


RESULT = {
    "title": "Run",
    "summary": "The run totals ₹2,57,501.00 across 3 lines.",
    "kpis": [
        {"label": "Total", "sql": "select sum(amount) from payment_run", "format": "currency"},
        {"label": "Lines", "sql": "select count(*) from payment_run", "format": "integer"},
        {"label": "Vendors", "sql": "select count(distinct vendor) from payment_run", "format": "integer"},
    ],
    "tables": [{"title": "Lines", "sql": "select * from payment_run"}],
}


@needs_db
async def test_by_default_the_result_is_a_summary_card(api, seed, tmp_path):
    replies = [call(("present_result", RESULT)), say("Totalled."), say("Totalled.")]
    body, sent, run_id = await _run(api, seed, tmp_path, replies)

    assert body["run"]["status"] == "completed", body["run"]["error"]
    assert SUMMARY in sent[0]["system_instruction"]["parts"][0]["text"]
    assert "1–3 charts" not in sent[0]["system_instruction"]["parts"][0]["text"]
    # Three figures, a table and no chart: no request for charts on a summary card.
    note = json.loads(_answer_to(sent, 1))["note"]
    assert "summary card" in note and "charts" not in note
    [(view,)] = await _sql("select spec->>'view' from deliverables where run_id = cast(:r as uuid)", r=run_id)
    assert view == "summary"
    assert body["deliverable"]["spec"]["view"] == "summary"


@needs_db
async def test_an_agent_whose_output_is_a_dashboard_gets_one(api, seed, tmp_path, monkeypatch):
    spec = {**test_figures.SPEC, "output": {"format": "Dashboard with the totals", "instructions": ""}}
    monkeypatch.setattr(test_figures, "SPEC", spec)
    replies = [call(("present_result", RESULT)), call(("present_result", RESULT)), say("Totalled."), say("Totalled.")]
    body, sent, run_id = await _run(api, seed, tmp_path, replies)

    assert body["run"]["status"] == "completed", body["run"]["error"]
    assert "1–3 charts" in sent[0]["system_instruction"]["parts"][0]["text"]
    # A dashboard with no chart is asked once for charts, as before.
    assert "Shown, but with no charts" in json.loads(_answer_to(sent, 1))["note"]
    views = await _sql("select spec->>'view' from deliverables where run_id = cast(:r as uuid)", r=run_id)
    assert {v for (v,) in views} == {"dashboard"}
