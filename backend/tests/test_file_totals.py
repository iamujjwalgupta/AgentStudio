"""A file's own total line is not a row of its table (Phase 0: every trial balance with
a ",Total,debits,credits" line was summed to twice its size, and a ₹9,000 difference
was reported as ₹18,000)."""

from app.tools.file_sql import open_file_session
from app.tools.file_tables import describe_tables, is_total_row, table_from_csv

TB = """Account code,Account name,Debit,Credit
1000,Cash in hand,41584.00,
1010,HDFC Bank current account,1469232.20,
2100,Trade payables,,1500000.00
4100,Sales returns,9000.00,
,Total,1519816.20,1500000.00
"""


def test_a_trial_balance_total_line_is_not_a_row():
    t = table_from_csv(TB, "trial_balance", "tb.csv")
    assert len(t.rows) == 4
    assert t.total_lines == ["Total | 1519816.20 | 1500000.00"]
    assert t.notes_below == ["Total | 1519816.20 | 1500000.00"]
    [d] = describe_tables([t])
    assert d["rows"] == 4
    assert "not a row of this table" in d["file_total_not_a_row"]


async def test_sums_over_the_table_are_of_its_rows_only():
    session = await open_file_session([table_from_csv(TB, "trial_balance", "tb.csv")])
    try:
        r = await session.select("select sum(debit) as d, sum(credit) as c from trial_balance", 5)
    finally:
        session.close()
    assert r["rows"] == [{"d": "1519816.20", "c": "1500000.00"}]


def test_what_a_total_line_looks_like():
    above = [["1000", "Cash", "100.00", ""], ["2000", "Payables", "", "60.00"], ["3000", "Capital", "", "40.00"]]
    # Labelled, key blank: a total even when it does not add up (the file says it is one).
    assert is_total_row(["", "Total", "999.00", "100.00"], above)
    assert is_total_row(["", "Grand Total", "100.00", "100.00"], above)
    assert is_total_row(["Total:", "", "100.00", "100.00"], above)
    # Unlabelled, key blank, every figure its column's sum.
    assert is_total_row(["", "", "100.00", "100.00"], above)


def test_rows_that_are_not_totals_stay():
    above = [["1000", "Cash", "100.00", ""], ["2000", "Payables", "", "60.00"], ["3000", "Capital", "", "40.00"]]
    # A party whose name starts with "Total".
    assert not is_total_row(["4000", "Total Motors Ltd", "", "15.00"], above)
    # A last account whose figure happens to equal a column's sum, with its code filled.
    assert not is_total_row(["5000", "Suspense", "100.00", ""], above)
    # Unlabelled with a key: data.
    assert not is_total_row(["6000", "", "100.00", "100.00"], above)
    # Blank key, but only one of two figures is a sum.
    assert not is_total_row(["", "", "100.00", "7.00"], above)
    # Nothing to sum against.
    assert not is_total_row(["", "Total", "100.00", ""], above[:1])


def test_a_table_without_a_total_line_keeps_every_row():
    csv = 'GL account,GL account name,Closing balance\n1000,Cash,"41,584.00 Dr"\n2000,Payables,"9,000.00 Cr"\n'
    t = table_from_csv(csv, "t", "t.csv")
    assert len(t.rows) == 2
    assert t.total_lines == []
