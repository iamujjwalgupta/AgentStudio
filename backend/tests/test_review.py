"""A completed run's outputs are compared with its records: a run whose answer, files
or dashboard disagree with what it queried, copied or changed is marked "needs review"
(app/engine/review.py). Phase 0 found a run whose answer said 15 lines were removed
from a payment run while its checked copy left out none."""

from typing import Any

from app.engine.review import _CHANGED_CLAIMS, _REMOVED_CLAIMS, claims, review_run
from tests.conftest import needs_db
from tests.test_figures import _run, _sql, call, say


def test_reading_what_an_answer_says_was_removed_or_held():
    run_1 = (
        "- **Removed:** 15 lines totaling ₹59,62,408.82\n- **Payment Holds Placed:** 12 invoices totaling ₹52,43,622.78"
    )
    md = run_1.replace("*", "")
    assert claims(md, _REMOVED_CLAIMS) == {15}
    assert claims(md, _CHANGED_CLAIMS) == {12}
    # An amount's decimals followed by a row number are not a count of rows.
    run_2 = "1 line (Invoice 1558, amount ₹4,14,915.31, Row 103) was removed. Removed & Held: 1 line."
    assert claims(run_2, _REMOVED_CLAIMS) == {1}
    assert claims("10 invoices were placed on payment hold; row 3 updated.", _CHANGED_CLAIMS) == {10}
    assert claims("Nothing was removed.", _REMOVED_CLAIMS) == set()
    # Agent B on Gemini Pro, case B01: only 14 were dropped.
    assert claims("Checked file (131 rows kept, exactly 14 rows dropped).", _REMOVED_CLAIMS) == {14}
    assert claims("Removed from Run: 14 lines totaling ₹55,49,752.19", _REMOVED_CLAIMS) == {14}


class Records:
    """A run's records, as review_run reads them."""

    def __init__(self, output: str, steps: list[dict[str, Any]], spec: dict[str, Any] | None = None) -> None:
        self.run = {"output": output, "state": {}, "spec": spec or {}, "input": "", "inputs": {}}
        self.steps = [{"idx": i, "status": None, "input": {}, "output": None, **s} for i, s in enumerate(steps)]

    async def one(self, sql: str, **_: Any) -> dict[str, Any]:
        return self.run

    async def q(self, sql: str, **_: Any) -> list[dict[str, Any]]:
        return [] if "from documents" in sql else self.steps


async def test_holds_said_must_be_the_holds_made():
    executed = {
        "kind": "tool",
        "tool": "sql_execute",
        "title": "Execute SQL write statement — approved and executed",
        "output": {"command": "UPDATE", "rowCount": 10},
    }
    said_12 = Records(
        "12 invoices were placed on payment hold.", [{"kind": "approval", "tool": "sql_execute"}, executed]
    )
    review = await review_run(said_12, "r")
    assert review["status"] == "needs_review"
    assert review["issues"] == [
        {
            "check": "actions",
            "message": "The result says 12 records were held or changed, but the approved actions changed 10.",
        }
    ]
    assert (await review_run(Records("10 invoices were placed on hold.", [executed]), "r"))["status"] == "passed"
    # A part of the holds may be named, with the whole (agent B on Pro, case B01).
    parts = "Holds Placed: 10 invoices.\nSuspected Duplicates Held in Ledger (9 Invoices, ₹26,20,731.13)"
    assert (await review_run(Records(parts, [executed]), "r"))["status"] == "passed"
    # Only parts, never the whole: something is missing.
    only_part = await review_run(Records("9 invoices were held as duplicates.", [executed]), "r")
    assert only_part["issues"][0]["message"].startswith("The result says 9 records")
    # Rejected: nothing changed, so nothing may be said to be held.
    rejected = Records("3 invoices put on hold.", [{"kind": "approval", "tool": "sql_execute", "status": "rejected"}])
    assert (await review_run(rejected, "r"))["issues"][0]["check"] == "actions"


DUPLICATES = "select b.row_no from payment_run a join payment_run b on a.amount = b.amount and a.row_no < b.row_no"
COPY = ("write_file", {"filename": "checked.csv", "source_document": "payment_run.csv", "drop_rows_sql": DUPLICATES})


@needs_db
async def test_a_run_that_says_other_than_it_did_needs_review(api, seed, tmp_path):
    replies = [
        call(COPY),
        call(
            (
                "present_result",
                {"title": "Checked", "kpis": [{"label": "Lines", "sql": "select count(*) from payment_run"}]},
            )
        ),
        say("Done: 2 lines removed from the run."),
    ]
    body, _, run_id = await _run(api, seed, tmp_path, replies)

    assert body["run"]["status"] == "completed"
    assert body["run"]["review"]["status"] == "needs_review"
    assert body["run"]["review"]["issues"] == [
        {"check": "copies", "message": "The result says 2 lines were removed, but checked.csv leaves out 1."}
    ]
    [(org,)] = await _sql("select org_id::text from runs where id = cast(:r as uuid)", r=run_id)
    trail = await _sql(
        "select detail from audit_events where action = 'Run needs review' and org_id = cast(:o as uuid)", o=org
    )
    assert trail == [({"issues": ["The result says 2 lines were removed, but checked.csv leaves out 1."]},)]


@needs_db
async def test_a_run_whose_outputs_agree_passes(api, seed, tmp_path):
    replies = [
        call(COPY),
        call(
            (
                "present_result",
                {"title": "Checked", "kpis": [{"label": "Lines", "sql": "select count(*) from payment_run"}]},
            )
        ),
        say("Done: 1 line removed from the run."),
    ]
    body, _, _ = await _run(api, seed, tmp_path, replies)

    assert body["run"]["status"] == "completed"
    assert body["run"]["review"]["status"] == "passed"
    assert body["run"]["review"]["checked"] == ["deliverables", "figures", "copies"]
