"""A corrected copy of an uploaded file says which lines it leaves out, and the list
comes from the data. Phase 0 found a "checked" payment run that left out nothing,
because no list was given, while the run reported 15 lines removed."""

import json

from tests.conftest import needs_db
from tests.test_figures import _answer_to, _run, _sql, call, say

DUPLICATES = "select b.row_no from payment_run a join payment_run b on a.amount = b.amount and a.row_no < b.row_no"


def copy(**kw: object) -> tuple[str, dict]:
    return ("write_file", {"filename": "checked.csv", "source_document": "payment_run.csv", **kw})


@needs_db
async def test_a_copy_needs_a_drop_list_that_comes_from_a_query(api, seed, tmp_path):
    replies = [
        # No list at all: refused, rather than copied whole.
        call(copy()),
        # A list typed by hand that no query returned: refused.
        call(copy(drop_rows=[2])),
        # A row that does not exist: refused, rather than ignored.
        call(copy(drop_rows_sql="select 99 as row_no")),
        # A query that does not give row numbers: refused.
        call(copy(drop_rows_sql="select vendor from payment_run")),
        # Built by the platform from the query.
        call(copy(drop_rows_sql=DUPLICATES)),
        # Or the exact rows a query returned.
        call(("query_files", {"sql": DUPLICATES})),
        call(copy(drop_rows=[3], filename="again.csv")),
        # Keeping every line is said explicitly.
        call(copy(drop_rows=[], filename="whole.csv")),
        say("Done."),
        say("Done."),
    ]
    body, sent, run_id = await _run(api, seed, tmp_path, replies)

    assert body["run"]["status"] == "completed", body["run"]["error"]
    assert "Say which lines to leave out" in _answer_to(sent, 1)
    assert "never a list typed by hand" in _answer_to(sent, 2)
    assert "Rows 99 do not exist: the file has 3 data rows" in _answer_to(sent, 3)
    assert "must return a row_no column" in _answer_to(sent, 4)
    built = json.loads(_answer_to(sent, 5))
    assert (built["rowsDropped"], built["rowsKept"]) == ([3], 2)
    assert json.loads(_answer_to(sent, 7))["rowsDropped"] == [3]
    whole = json.loads(_answer_to(sent, 8))
    assert (whole["rowsDropped"], whole["rowsKept"]) == ([], 3)
    files = await _sql("select name from documents where mime = 'generated' and path like :p", p=f"%{tmp_path.name}%")
    assert sorted(n for (n,) in files) == ["again.csv", "checked.csv", "whole.csv"]
    # The run's files come with the run, linked to it, each with how it was made.
    outputs = {f["name"]: f for f in body["outputs"]}
    assert set(outputs) == {"again.csv", "checked.csv", "whole.csv"}
    assert outputs["checked.csv"]["copyOf"] == {"file": "payment_run.csv", "rowsKept": 2, "rowsLeftOut": 1}
    assert outputs["whole.csv"]["url"].startswith("/api/documents/")
    [(linked,)] = await _sql("select count(*) from documents where run_id = cast(:r as uuid)", r=run_id)
    assert linked == 3
    steps = await _sql(
        "select count(*) from run_steps where run_id = cast(:r as uuid) and tool = 'write_file' and status = 'error'",
        r=run_id,
    )
    assert steps == [(4,)]


def test_documents_come_before_data_files():
    from app.repositories.run_outputs import order_key

    files = [
        {"ext": "csv", "createdAt": "1"},
        {"ext": "md", "createdAt": "2"},
        {"ext": "xlsx", "createdAt": "3"},
        {"ext": "docx", "createdAt": "4"},
    ]
    assert [f["ext"] for f in sorted(files, key=order_key)] == ["docx", "xlsx", "csv", "md"]
