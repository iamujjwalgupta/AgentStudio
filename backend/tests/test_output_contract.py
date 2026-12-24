"""An agent's output is a contract: what its runs must hand back (app/domain/output.py).
Office files are built by the platform from the run's checked result; text written
under an office name is refused; a run that does not produce what is declared is
reminded once, then marked "needs review" rather than succeeded."""

import asyncio
import io
from pathlib import Path

import docx
import pytest

from app.domain.output import contract_of, instruction, missing_parts
from tests import test_figures
from tests.conftest import needs_db
from tests.test_figures import _answer_to, _run, _sql, call, say

# ── reading the contract ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("fmt", "takes_file", "kind", "also"),
    [
        ("Markdown findings sheet", True, "md", []),  # lighthouse A
        ("Markdown report and checked CSV", True, "md", ["checked_copy"]),  # lighthouse B
        ("Dashboard with a bank reconciliation statement", True, "dashboard", []),  # lighthouse C
        ("Word document", False, "docx", []),
        ("Excel / CSV table", False, "csv", []),
        ("Executive deck", False, "pptx", []),
        ("Short answer", False, "answer", []),
    ],
)
def test_a_free_text_format_is_read_as_a_type(fmt, takes_file, kind, also):
    inputs = [{"key": "f", "label": "File", "type": "file"}] if takes_file else []
    c = contract_of({"output": {"format": fmt}, "inputs": inputs, "tools": [{"id": "write_file"}]})
    assert (c.type, list(c.also), c.inferred, c.required) == (kind, also, True, True)


def test_without_write_file_a_markdown_format_is_how_the_answer_reads():
    c = contract_of({"output": {"format": "markdown"}, "inputs": [{"key": "f", "label": "File", "type": "file"}]})
    assert (c.type, c.also) == ("answer", ())
    assert contract_of({"output": {"format": "Word report"}}).type == "docx"  # built by the platform


def test_a_typed_contract_is_taken_as_it_is():
    c = contract_of({"output": {"type": "pdf", "also": ["xlsx_tables", "nonsense"], "required": False}})
    assert (c.type, c.also, c.required, c.inferred) == ("pdf", ("xlsx_tables",), False, False)


def test_what_is_missing():
    md = contract_of({"output": {"type": "md", "also": ["checked_copy"]}})
    wrote = {"kind": "tool", "tool": "write_file", "output": {"file": "report.md"}}
    copy = {"kind": "tool", "tool": "write_file", "output": {"file": "x.csv", "copiedFrom": "run.csv"}}
    assert missing_parts(md, [wrote, copy], "") == []
    assert missing_parts(md, [wrote], "")[0].startswith("the checked copy")
    word = contract_of({"output": {"type": "docx"}})
    shown = {"kind": "tool", "tool": "present_result", "output": {}}
    assert missing_parts(word, [shown], "") == []
    assert missing_parts(word, [shown], "", built=[]) == ["the Word report"]
    assert missing_parts(word, [shown], "", built=["Agent - 4 Dec 2026.docx"]) == []


def test_json_is_chosen_and_never_read_from_free_text():
    assert contract_of({"output": {"format": "JSON data"}, "tools": [{"id": "write_file"}]}).type == "answer"
    c = contract_of({"output": {"type": "json"}})
    wrote = {"kind": "tool", "tool": "write_file", "output": {"file": "Feed.JSON"}}
    assert (c.label, missing_parts(c, [wrote], "")) == ("JSON data", [])
    assert missing_parts(c, [], "Done.") == ["the JSON file (.json, with write_file)"]
    assert "write_file as a .json file" in instruction(c)


# ── in a run ──────────────────────────────────────────────────────────────────────

RESULT = {
    "title": "Payment run",
    "summary": "The run totals ₹2,57,501.00 across 3 lines.",
    "kpis": [{"label": "Total", "sql": "select sum(amount) from payment_run", "format": "currency"}],
    "tables": [{"title": "Lines", "sql": "select * from payment_run"}],
    "actions": [{"text": "Release the run", "owner": "Treasury"}],
}


def spec_with(output: dict, tools: list | None = None) -> dict:
    return {**test_figures.SPEC, "output": {"format": "", "instructions": "", **output}, "tools": tools or []}


@needs_db
async def test_a_word_deliverable_is_built_by_the_platform_from_the_result(api, seed, tmp_path, monkeypatch):
    monkeypatch.setattr(test_figures, "SPEC", spec_with({"type": "docx", "format": "Word report"}))
    replies = [call(("present_result", RESULT)), say("The run totals ₹2,57,501.00; the report is attached.")]
    body, sent, run_id = await _run(api, seed, tmp_path, replies)

    assert body["run"]["status"] == "completed", body["run"]["error"]
    assert "Hand back a Word report, which the platform builds from your result" in str(sent[0]["system_instruction"])
    [main] = [f for f in body["outputs"] if f["ext"] == "docx"]
    assert main["name"].startswith("Payment checker - ") and body["outputs"][0]["id"] == main["id"]
    assert body["contract"] == {"type": "docx", "also": [], "required": True, "inferred": False}
    [(path,)] = await _sql("select path from documents where id = cast(:i as uuid)", i=main["id"])
    made = docx.Document(io.BytesIO(await asyncio.to_thread(Path(path).read_bytes)))
    words = "\n".join(p.text for p in made.paragraphs)
    assert "The run totals ₹2,57,501.00 across 3 lines." in words and "Release the run (Treasury)" in words
    assert len(made.tables) == 2  # the key figures and the "Lines" table
    assert body["run"]["review"]["status"] == "passed"


@needs_db
async def test_a_missing_declared_file_is_asked_for_once_then_marked_for_review(api, seed, tmp_path, monkeypatch):
    tools = [{"id": "write_file", "gate": "auto"}]
    monkeypatch.setattr(test_figures, "SPEC", spec_with({"type": "md", "format": "Markdown report"}, tools))
    replies = [
        call(("present_result", RESULT)),
        say("Totalled."),  # the engine's look back at actions not used (write_file)
        say("Totalled."),  # reminded of the report
        say("Totalled, no report."),
    ]
    body, sent, _ = await _run(api, seed, tmp_path, replies)

    assert body["run"]["status"] == "completed"
    assert "Still missing: the Markdown report (.md, with write_file)" in _answer_to(sent, 3)
    review = body["run"]["review"]
    assert review["status"] == "needs_review"
    assert review["issues"] == [
        {
            "check": "deliverables",
            "message": "The run did not produce the Markdown report (.md, with write_file), which this agent's "
            "output declares.",
        }
    ]


@needs_db
@pytest.mark.parametrize("declared", ["json", "answer"])
async def test_declared_json_must_be_json(declared, api, seed, tmp_path, monkeypatch):
    tools = [{"id": "write_file", "gate": "auto"}]
    monkeypatch.setattr(test_figures, "SPEC", spec_with({"type": declared, "format": "x"}, tools))
    replies = [
        call(("write_file", {"filename": "feed.json", "content": "Here it is: {}"})),
        call(("write_file", {"filename": "feed.json", "content": '{"status": "matched"}'})),
        say("Written."),
        say("Written."),
    ]
    body, sent, _ = await _run(api, seed, tmp_path, replies)

    assert body["run"]["status"] == "completed", body["run"]["error"]
    first = [s["status"] for s in body["steps"] if s["tool"] == "write_file"][0]
    if declared == "json":
        assert first == "error" and "That is not valid JSON" in str(_answer_to(sent, 1))
    else:  # an agent that never declared it writes what it wrote before
        assert first != "error"


@needs_db
async def test_text_written_under_an_office_name_is_refused(api, seed, tmp_path, monkeypatch):
    tools = [{"id": "write_file", "gate": "auto"}]
    monkeypatch.setattr(test_figures, "SPEC", spec_with({"type": "answer", "format": "Short answer"}, tools))
    replies = [
        call(("write_file", {"filename": "report.docx", "content": "# Report"})),
        call(("present_result", RESULT)),
        say("Done."),
    ]
    _, sent, run_id = await _run(api, seed, tmp_path, replies)

    assert "built by the platform from your result, not written" in _answer_to(sent, 1)
    assert await _sql("select name from documents where run_id = cast(:r as uuid)", r=run_id) == []
