"""Every tool has its classes (docs/adr/evidence/tool-inventory.md), and they hold together:
a tool cannot be registered without saying what it does to the world and how a retry of it
is made safe (Phase 1a WS7)."""

import re
from pathlib import Path

from app.tools.catalog import TOOLS
from app.tools.classes import CLASSES, UNRATED, ToolClass, class_of, may_run_together

INVENTORY = Path(__file__).resolve().parents[2] / "docs" / "adr" / "evidence" / "tool-inventory.md"


def test_every_registered_tool_has_classes_and_no_entry_names_a_tool_that_is_gone():
    assert set(CLASSES) == set(TOOLS)


def test_the_classes_hold_together():
    for tool_id, c in CLASSES.items():
        reads = c.effect == "none"
        # A read is repeated freely, runs beside other reads, and is not logged.
        assert (c.idempotency is None) == reads, tool_id
        assert (c.concurrency == "P") == reads, tool_id
        assert c.logged != reads, tool_id
        # An external write runs alone; an internal one keeps the run's order.
        assert c.concurrency == {"none": "P", "internal": "R", "external": "X"}[c.effect], tool_id
        # A call nobody can deduplicate is either checked by a person or about to be keyed.
        if c.idempotency == "none":
            assert c.verify_hint or c.planned, tool_id
        if c.effect == "external" and c.idempotency == "none":
            assert c.verify_hint, tool_id


def test_a_risky_tool_is_never_a_read():
    for tool_id, t in TOOLS.items():
        if t.risk != "low":
            assert CLASSES[tool_id].effect == "external", tool_id


def test_the_inventorys_totals():
    by = {k: sorted(t for t, c in CLASSES.items() if c.concurrency == k) for k in "PRX"}
    assert (len(by["P"]), len(by["R"]), len(by["X"])) == (8, 4, 9)
    assert by["R"] == ["invoke_agent", "present_result", "query_files", "write_file"]
    assert sum(c.logged for c in CLASSES.values()) == 13
    d_now = sorted(t for t, c in CLASSES.items() if c.effect == "external" and c.idempotency == "none")
    # Stage 7: GitHub and Jira find their own issues (C). http_request and sql_execute are D
    # by default and safer per call where their connection says so (call_class.py).
    assert d_now == ["http_request", "post_message", "post_teams_message", "send_email", "sql_execute"]
    # write_file and present_result are under the action log, ungated as they are (decision 3).
    assert CLASSES["write_file"].logged and CLASSES["present_result"].logged


def test_only_a_turn_of_reads_runs_at_once():
    assert may_run_together(["web_search", "fetch_url", "sql_query"])
    assert not may_run_together(["web_search"])  # nothing to run beside
    assert not may_run_together(["sql_query", "write_file"])
    assert not may_run_together(["kv_get", "kv_set"])  # kv_get must not race the write it may read
    assert not may_run_together(["web_search", "mcp__someone__lookup"])


def test_an_unrated_tool_is_treated_as_the_riskiest_kind():
    assert class_of("mcp__someone__lookup") is UNRATED
    assert (UNRATED.idempotency, UNRATED.concurrency, UNRATED.logged) == ("none", "X", True)
    assert UNRATED.verify_hint


def _row(c: ToolClass) -> list[str]:
    return [
        c.effect,
        c.idempotency or "—",
        c.planned or "—",
        c.concurrency,
        "yes" if c.logged else "no",
        "yes" if c.verify_hint else "no",
    ]


def test_the_inventory_document_says_what_the_code_says():
    """tool-inventory.md §5 is the Phase 1b consumable: it must not drift from classes.py."""
    text = INVENTORY.read_text(encoding="utf-8")
    table = text.split("<!-- classes:begin -->")[1].split("<!-- classes:end -->")[0]
    documented = {}
    for line in table.strip().splitlines()[2:]:
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        name = re.sub(r"[`*]", "", cells[0])
        documented[name] = cells[1:]
    expected = {tool_id: _row(c) for tool_id, c in CLASSES.items()}
    expected["unrated (MCP)"] = _row(UNRATED)
    assert documented == expected
