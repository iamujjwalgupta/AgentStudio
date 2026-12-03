"""Uploaded files read as the Next.js app reads them: CSV parsing (PapaParse), the
table found inside a CSV or workbook and how its columns are typed, and the answers
the file query engine (DuckDB, in its own process) gives an agent, values and errors
alike. Recorded from the Next.js code by tests/fixtures/make_file_vectors.mjs, which
also writes the workbooks read here."""

import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest

from app.tools.file_sql import open_file_session
from app.tools.file_tables import FileError, FileTable, describe_tables, read_table_file, table_from_csv
from app.tools.papa import parse, unparse

V = json.loads((Path(__file__).parent / "fixtures" / "file_vectors.json").read_text(encoding="utf-8"))
BOOKS = Path(__file__).resolve().parents[2] / "node_modules" / ".cache" / "file-vectors"


@pytest.mark.parametrize("v", V["papa"], ids=lambda v: f"{v['csv'][:16]!r}|{sorted(v['opts'].items())}")
def test_csv_parsing_matches_papaparse(v):
    o = v["opts"]
    r = parse(
        v["csv"].strip() if o.get("header") else v["csv"],
        header=bool(o.get("header")),
        skip_empty_lines=o.get("skipEmptyLines", False),
        delimiter=o.get("delimiter", ""),
    )
    assert r["data"] == v["data"]
    assert r["fields"] == v["fields"]
    assert r["delimiter"] == v["delimiter"]


@pytest.mark.parametrize("v", V["unparse"], ids=range(len(V["unparse"])))
def test_csv_writing_matches_papaparse(v):
    assert unparse(v["fields"], v["data"], "\n") == v["csv"]


def as_node(t: FileTable) -> dict[str, Any]:
    """A table in the shape the TypeScript gives it (optional parts left out when empty)."""
    d = dataclasses.asdict(t)
    out: dict[str, Any] = {"table": d["table"], "file": d["file"]}
    if d["sheet"]:
        out["sheet"] = d["sheet"]
    if d["other_sheets"]:
        out["otherSheets"] = d["other_sheets"]
    if d["notes_above"]:
        out["notesAbove"] = d["notes_above"]
    if d["notes_below"]:
        out["notesBelow"] = d["notes_below"]
    out["columns"] = d["columns"]
    out["rows"] = d["rows"]
    return out


@pytest.mark.parametrize("name", list(V["tables"]))
def test_tables_found_in_csv_files_match_nextjs(name):
    try:
        got: Any = as_node(table_from_csv(V["tableCsvs"][name], name, f"{name}.csv"))
    except FileError as e:
        got = {"error": str(e)}
    assert got == V["tables"][name]


def test_describing_tables_matches_nextjs():
    tables = [_from_node(t) for t in V["tables"].values() if "error" not in t]
    assert describe_tables(tables) == V["described"]


@pytest.mark.parametrize("v", V["books"], ids=lambda v: v["name"])
def test_workbooks_read_as_nextjs_reads_them(v):
    path = BOOKS / f"{v['name']}.xlsx"
    if not path.exists():
        pytest.skip("run tests/fixtures/make_file_vectors.mjs to write the workbooks")
    try:
        got: Any = {"name": v["name"], "table": as_node(read_table_file(path, f"{v['name']}.xlsx", "t"))}
    except FileError as e:
        got = {"name": v["name"], "error": str(e)}
    assert got == v


def _from_node(t: dict[str, Any]) -> FileTable:
    return FileTable(
        table=t["table"],
        file=t["file"],
        columns=t["columns"],
        rows=t["rows"],
        sheet=t.get("sheet"),
        other_sheets=t.get("otherSheets", []),
        notes_above=t.get("notesAbove", []),
        notes_below=t.get("notesBelow", []),
    )


async def test_queries_over_files_match_nextjs():
    tables = [_from_node(t) for t in V["tables"].values() if "error" not in t]
    session = await open_file_session(
        tables,
        [
            {"name": "big_view", "sql": "select vendor, sum(amount) as total from us group by vendor order by vendor"},
            {"name": "bad_view", "sql": "select missing from us"},
        ],
    )
    try:
        assert session.view_errors == V["viewErrors"]
        for q in V["queries"]:
            try:
                got: dict[str, Any] = {"sql": q["sql"], "result": await session.select(q["sql"], 50)}
            except Exception as e:  # noqa: BLE001 - errors are part of what is compared
                got = {"sql": q["sql"], "error": str(e)}
            assert got == q, q["sql"]
    finally:
        session.close()
