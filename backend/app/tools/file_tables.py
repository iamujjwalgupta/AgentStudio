"""Uploaded CSV and Excel files as typed tables: a port of the reading half of
src/lib/file-sql.ts (asNumber, asDate, typeColumn, sqlNames, tableFromGrid,
gridFromXlsx, cellText, readTableFile, runFiles, describeTables).

Exports often put a title, the account, the period and an opening balance above
the column headings, and a summary below the rows; the table is found under them
and what surrounds it is kept as notes. Values are typed the way finance files
write them: amounts with Indian or international grouping, ₹ and brackets; dates
day first unless a value proves otherwise; identifiers kept as text whatever they
look like ("004512" is a cheque number, not 4512).
"""

import io
import math
import re
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from app.export.js import num_str, trim
from app.sandbox.js import rx
from app.tools.papa import parse as papa_parse

MAX_ROWS_PER_FILE = 200_000
MAX_WORKBOOK_BYTES = 20 * 1024 * 1024
TABLE_EXTS = (".csv", ".tsv", ".txt", ".xlsx")

ID_NAME = (
    r"(^|_)(no|num|nbr|number|id|ref|reference|code|utr|gstin|pan|ifsc|hsn|sac|mobile|phone|pincode)$"
    r"|^(cheque|chq|invoice|inv|voucher|vch|document|doc|account|acct|instrument|bill)$"
)
MONEY_NAME = (
    r"(amount|amt|value|debit|credit|withdrawal|deposit|balance|tax|igst|cgst|sgst|cess|total|taxable|price|cost|"
    r"paid|tds|gst|net|gross|^dr$|^cr$)"
)
MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7, "aug": 8,
    "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12,
}  # fmt: skip


def as_number(raw: str) -> str | None:
    """ "₹1,25,000.50", "Rs. 1,250", "(2,500.00)", "-300" → "125000.50" etc.; None when
    not a number."""
    s = rx(r"\s+").sub("", rx(r"\s*(₹|inr)$", "i").sub("", rx(r"^(₹|rs\.?|inr)\s*", "i").sub("", trim(raw), 1), 1))
    neg = False
    if rx(r"^\(.*\)$").search(s):
        neg = True
        s = s[1:-1]
    if s.startswith("-"):
        neg = not neg
        s = s[1:]
    # Grouping commas only where grouping commas go (Indian or international).
    if not rx(r"^(\d{1,3}(,\d{2})*,\d{3}|\d{1,3}(,\d{3})*|\d+)(\.\d+)?$").search(s):
        return None
    s = s.replace(",", "")
    return ("-" if neg and float(s) != 0 else "") + s


def _valid_date(y: int, m: int, d: int) -> str | None:
    if m < 1 or m > 12 or d < 1 or y < 1900 or y > 2200:
        return None
    try:
        date(y, m, d)
    except ValueError:
        return None
    return f"{y}-{m:02d}-{d:02d}"


def _year(y: str) -> int:
    return 2000 + int(y) if len(y) == 2 else int(y)


def as_date(raw: str, order: str) -> str | None:
    """ISO, 05/09/2026, 05-09-26, 05.09.2026, 05-Sep-2026, 5 Sep 2026, Sep 5, 2026.
    Day first unless told otherwise ("mdy")."""
    s = trim(raw)
    m = rx(r"^(\d{4})-(\d{1,2})-(\d{1,2})(?:[ T]\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?$").search(s)
    if m:
        return _valid_date(int(m[1]), int(m[2]), int(m[3]))
    m = rx(r"^(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{2}|\d{4})$").search(s)
    if m:
        if order == "dmy":
            return _valid_date(_year(m[3]), int(m[2]), int(m[1]))
        return _valid_date(_year(m[3]), int(m[1]), int(m[2]))
    m = rx(r"^(\d{1,2})[\s\-/]([A-Za-z]{3,9})[\s\-/,]+(\d{2}|\d{4})$").search(s)
    if m and m[2][:4].lower() in MONTHS:
        return _valid_date(_year(m[3]), MONTHS[m[2][:4].lower()], int(m[1]))
    if m and MONTHS.get(m[2][:3].lower()):
        return _valid_date(_year(m[3]), MONTHS[m[2][:3].lower()], int(m[1]))
    m = rx(r"^([A-Za-z]{3,9})\s+(\d{1,2}),?\s+(\d{4})$").search(s)
    if m and MONTHS.get(m[1][:3].lower()):
        return _valid_date(int(m[3]), MONTHS[m[1][:3].lower()], int(m[2]))
    return None


def _slash_parts(v: str) -> list[str]:
    return rx(r"[/.\-]").split(v)


def type_column(name: str, values: list[str]) -> dict[str, Any]:
    """A column's type from all its values, and its values in the form that type loads from."""
    present = [trim(v or "") for v in values]
    filled = [v for v in present if v != ""]
    text_col = {"type": "VARCHAR", "out": [None if v == "" else v for v in present]}
    if not filled:
        return text_col
    slashed = [v for v in filled if rx(r"^\d{1,2}[/.\-]\d{1,2}[/.\-]\d{2,4}$").search(v)]
    mdy = any(float(_slash_parts(v)[1]) > 12 for v in slashed) and not any(
        float(_slash_parts(v)[0]) > 12 for v in slashed
    )
    order = "mdy" if mdy else "dmy"
    if all(as_date(v, order) for v in filled):
        out: dict[str, Any] = {"type": "DATE", "out": [None if v == "" else as_date(v, order) for v in present]}
        if slashed:
            out["note"] = "read as day/month/year" if order == "dmy" else "read as month/day/year"
        return out
    if rx(ID_NAME).search(name):
        return text_col
    nums = [as_number(v) for v in filled]
    if all(n is not None for n in nums):
        decimals = max(len(n.split(".")[1]) if "." in n else 0 for n in nums if n is not None)
        out_values = [None if v == "" else as_number(v) for v in present]
        if any(rx(r"^0\d").search(v) for v in filled):
            return text_col
        reformatted = any(rx(r"[,₹()]|rs", "i").search(v) for v in filled)
        note = {"note": "amounts with commas, ₹ or brackets read as numbers"} if reformatted else {}
        if decimals == 0 and not rx(MONEY_NAME).search(name):
            return {"type": "BIGINT", "out": out_values, **note}
        if decimals <= 2:
            return {"type": "DECIMAL(18,2)", "out": out_values, **note}
        return {"type": "DOUBLE", "out": out_values, **note}
    return text_col


def sql_names(headers: list[str], reserved: list[str] | None = None) -> list[str]:
    """Lower case, letters, digits and underscores; never starting with a digit; unique."""
    seen = set(reserved or [])
    out = []
    for i, h in enumerate(headers):
        s = rx(r"^_+|_+$").sub("", rx(r"[^a-z0-9]+").sub("_", h.lower())) or f"column_{i + 1}"
        if rx(r"^[0-9]").search(s):
            s = f"c_{s}"
        u, n = s, 2
        while u in seen:
            u = f"{s}_{n}"
            n += 1
        seen.add(u)
        out.append(u)
    return out


@dataclass
class FileTable:
    table: str
    file: str
    columns: list[dict[str, Any]]
    rows: list[list[str | None]]
    input: str | None = None
    sheet: str | None = None
    other_sheets: list[str] = field(default_factory=list)
    notes_above: list[str] = field(default_factory=list)
    notes_below: list[str] = field(default_factory=list)
    # The file's own total lines, taken out of the rows (they are among notes_below too).
    total_lines: list[str] = field(default_factory=list)


@dataclass
class Grid:
    rows: list[list[str]]
    sheet: str | None = None
    other_sheets: list[str] = field(default_factory=list)


class FileError(Exception):
    """A file that cannot be read as a table, in words for the agent."""


def _cell(c: Any) -> str:
    return "" if c is None else str(c)


def _blank(r: list[str]) -> bool:
    return not any(trim(_cell(c)) for c in r)


def _width(r: list[str]) -> int:
    return sum(1 for c in r if trim(_cell(c)))


def _rule(r: list[str]) -> bool:
    return not _blank(r) and all(not trim(_cell(c)) or rx(r"^[\s*\-=_.~]+$").search(_cell(c)) for c in r)


def _looks_like_value(c: str) -> bool:
    return as_number(c) is not None or as_date(c, "dmy") is not None


# A file's own total line: "Total", "Grand total", "Total debits", "Closing balance".
# The whole cell must say so: "Total Motors Ltd" is a party, not a total.
TOTAL_LABEL = (
    r"^((grand|sub)[\s-]?)?totals?(\s+(amount|amounts|debits?|credits?|balances?|value|dr|cr|for\b.*))?\s*:?$"
    r"|^(closing|net)\s+(balance|total)\s*:?$"
)


def _column_sums(rows: list[list[str]]) -> dict[int, float]:
    sums: dict[int, float] = {}
    for r in rows:
        for j, c in enumerate(r):
            n = as_number(_cell(c))
            if n is not None:
                sums[j] = sums.get(j, 0.0) + float(n)
    return sums


def is_total_row(row: list[str], above: list[list[str]]) -> bool:
    """Whether the last row of a table is the file's own total of the rows above it.

    Counted as data, a total doubles every sum an agent takes (Phase 0: trial balances
    exported with a ",Total,debits,credits" line read as twice their size). A row is a
    total when a cell is a total's label and the row's key is blank or its figures are
    the columns' sums; or, unlabelled, when its key is blank and every figure in it is
    its column's sum.
    """
    cells = [trim(_cell(c)) for c in row]
    numbers = {j: float(n) for j, c in enumerate(cells) if c and (n := as_number(c)) is not None}
    if not numbers or len(above) < 2:
        return False
    labels = [c for c in cells if c and as_number(c) is None and as_date(c, "dmy") is None]
    sums = _column_sums(above)

    def is_sum(j: int) -> bool:
        return j in sums and abs(sums[j] - numbers[j]) <= max(0.005, abs(sums[j]) * 1e-9)

    matching = [j for j in numbers if is_sum(j) and numbers[j] != 0]
    key_blank = not cells[0]
    if any(rx(TOTAL_LABEL, "i").search(lb) for lb in labels):
        return key_blank or bool(matching)
    return not labels and key_blank and bool(matching) and len(matching) == len(numbers)


def table_from_grid(grid: Grid, table: str, file: str) -> FileTable:
    """Finds the table in a grid: the heading row is the first wide row of labels with
    data under it; what is above and below is kept as notes."""
    rows = grid.rows
    widest = max([0, *(_width(r) for r in rows)])
    if not widest:
        raise FileError(f'"{file}" is empty.')
    need = max(2, math.ceil(widest * 0.6))
    under = max(2, math.ceil(widest * 0.5))
    h = next(
        (
            i
            for i, r in enumerate(rows)
            if i < 60
            and _width(r) >= need
            and all(not trim(_cell(c)) or not _looks_like_value(_cell(c)) for c in r)
            and any(_width(n) >= under for n in rows[i + 1 : i + 5])
        ),
        0,
    )
    headers = [trim(_cell(x)) for x in rows[h]]
    i = h + 1
    while i < len(rows) and (_blank(rows[i]) or _rule(rows[i])):
        i += 1
    body: list[list[str]] = []
    while i < len(rows) and not _blank(rows[i]):
        if not _rule(rows[i]):
            body.append(rows[i])
        i += 1
    below = rows[i:]
    # Short trailing rows (a "Total" line, a count) are summary, not data; so is a full
    # width total line (a trial balance's ",Total,debits,credits").
    totals: list[list[str]] = []
    while len(body) > 1 and (_width(body[-1]) < under or is_total_row(body[-1], body[:-1])):
        if _width(body[-1]) >= under:
            totals.insert(0, body[-1])
        below = [body.pop(), *below]

    cols = max([len(headers), *(len(r) for r in body)])
    headers += [""] * (cols - len(headers))
    # Columns empty in the heading and in every row are dropped; others without a heading get one.
    keep = [bool(hd) or any(trim(_cell(r[c] if c < len(r) else "")) for r in body) for c, hd in enumerate(headers)]
    kept = [(hd or f"column_{c + 1}", c) for c, hd in enumerate(headers) if keep[c]]
    if not kept:
        raise FileError(f'"{file}" has no header row.')
    if len(body) > MAX_ROWS_PER_FILE:
        raise FileError(f'"{file}" has {len(body)} rows; files over {MAX_ROWS_PER_FILE} rows cannot be queried.')

    names = sql_names([k[0] for k in kept], ["row_no"])
    typed = [type_column(names[j], [_cell(r[c] if c < len(r) else "") for r in body]) for j, (_, c) in enumerate(kept)]

    def note(lines: list[list[str]]) -> list[str]:
        return [
            " | ".join(t for t in (trim(_cell(c)) for c in r) if t)
            for r in [x for x in lines if not _blank(x) and not _rule(x)][:20]
        ]

    return FileTable(
        table=table,
        file=file,
        sheet=grid.sheet,
        other_sheets=grid.other_sheets,
        notes_above=note(rows[:h]),
        notes_below=note(below),
        total_lines=note(totals),
        columns=[
            {
                "name": n,
                "header": kept[j][0],
                "type": typed[j]["type"],
                **({"note": typed[j]["note"]} if "note" in typed[j] else {}),
            }  # noqa: E501
            for j, n in enumerate(names)
        ],
        rows=[[t["out"][r] for t in typed] for r in range(len(body))],
    )


def table_from_csv(raw: str, table: str, file: str, tabs: bool = False) -> FileTable:
    text = trim(raw[1:] if raw.startswith("﻿") else raw)
    parsed = papa_parse(text, skip_empty_lines="greedy", delimiter="\t" if tabs else "")
    return table_from_grid(Grid([[_cell(c) for c in r] for r in parsed["data"]]), table, file)


# ── workbooks ────────────────────────────────────────────────────────────────────

_EPOCH = datetime(1899, 12, 30)


def cell_text(v: Any) -> str:
    """A cell as text: dates as YYYY-MM-DD, numbers as plain digits, formulas as their result."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, (datetime, date)):
        dt = v if isinstance(v, datetime) else datetime(v.year, v.month, v.day)
        if dt.year < 1900 or dt.year > 2200:
            serial = (dt - _EPOCH) / timedelta(days=1)
            return cell_text(round(serial * 1e6) / 1e6)
        d = f"{dt.year}-{dt.month:02d}-{dt.day:02d}"
        has_time = dt.hour or dt.minute or dt.second
        return d + (f" {dt.hour:02d}:{dt.minute:02d}:{dt.second:02d}" if has_time else "")
    if isinstance(v, time):
        # A time alone is a date in 1899 to a spreadsheet: given back as its fraction of a day.
        frac = (v.hour * 3600 + v.minute * 60 + v.second + v.microsecond / 1e6) / 86400
        return cell_text(round(frac * 1e6) / 1e6)
    if isinstance(v, timedelta):
        return cell_text(round(v / timedelta(days=1) * 1e6) / 1e6)
    if isinstance(v, (int, float)):
        f = float(v)
        if not math.isfinite(f):
            return ""
        # As JavaScript writes the number; one in exponent form is written out in full
        # (toFixed(10)), which keeps the exponent form from 1e21 up.
        s = num_str(v) if isinstance(v, int) and abs(v) < 1e21 else num_str(f)
        if "e" in s.lower() and abs(f) < 1e21:
            return re.sub(r"\.?0+$", "", f"{f:.10f}")
        return s
    if isinstance(v, str):
        # Excel error values (#N/A, #DIV/0!) read as empty, as exceljs gives them.
        if v.startswith("#") and v in ("#N/A", "#DIV/0!", "#VALUE!", "#REF!", "#NAME?", "#NUM!", "#NULL!"):
            return ""
        return trim(v)
    return trim(str(v))


def grid_from_xlsx(buf: bytes, file: str) -> Grid:
    """The cells of a workbook's main sheet (the one with the most filled rows) as text."""
    if len(buf) > MAX_WORKBOOK_BYTES:
        raise FileError(f'"{file}" is larger than 20 MB; export the sheet as CSV instead.')
    if buf[:2] != b"PK":
        raise FileError(
            f'"{file}" is not an .xlsx workbook. Old .xls files cannot be read: open it in Excel and save it as .xlsx or CSV.'  # noqa: E501
        )
    import openpyxl

    try:
        wb = openpyxl.load_workbook(io.BytesIO(buf), data_only=True, read_only=False)
    except (zipfile.BadZipFile, KeyError, ValueError, OSError) as e:
        raise FileError(str(e) or f'"{file}" could not be read.') from None
    sheets: list[tuple[str, list[list[str]], int]] = []
    for ws in wb.worksheets:
        if ws.sheet_state != "visible":
            continue
        rows: list[list[str]] = []
        filled = 0
        for row in ws.iter_rows(values_only=True):
            cells = [cell_text(c) for c in row]
            while cells and not cells[-1]:
                cells.pop()
            rows.append(cells)
            if any(cells):
                filled += 1
            if len(rows) > MAX_ROWS_PER_FILE + 200:
                raise FileError(f'"{file}" has more than {MAX_ROWS_PER_FILE} rows on one sheet.')
        # Rows after the last filled one are not part of the sheet.
        while rows and not rows[-1]:
            rows.pop()
        sheets.append((ws.title, rows, filled))
    main = max(sheets, key=lambda s: s[2], default=None) if sheets else None
    if main is not None:
        # The first of the fullest, as a stable sort picks it.
        main = next(s for s in sheets if s[2] == main[2])
    if main is None or not main[2]:
        raise FileError(f'"{file}" has no data on any sheet.')
    return Grid(main[1], main[0], [s[0] for s in sheets if s is not main and s[2]])


def read_table_file(path: Path, file: str, table: str) -> FileTable:
    ext = Path(file).suffix.lower()
    if ext == ".xlsx":
        return table_from_grid(grid_from_xlsx(path.read_bytes(), file), table, file)
    return table_from_csv(path.read_bytes().decode("utf-8", errors="replace"), table, file, ext == ".tsv")


def describe_tables(tables: list[FileTable]) -> list[dict[str, Any]]:
    """For the agent: each table, its columns as typed, and a few rows."""
    out = []
    for t in tables:
        d: dict[str, Any] = {"table": t.table, "file": t.file}
        if t.input:
            d["input"] = t.input
        if t.sheet:
            d["sheet"] = t.sheet
        if t.other_sheets:
            d["other_sheets_not_loaded"] = t.other_sheets
        if t.notes_above:
            d["lines_above_the_table"] = t.notes_above
        if t.notes_below:
            d["lines_below_the_table"] = t.notes_below
        if t.total_lines:
            d["file_total_not_a_row"] = (
                f"The file's own total line ({'; '.join(t.total_lines)}) is not a row of this table: sums over "
                "the table are of its rows only, and can be checked against it."
            )
        d["rows"] = len(t.rows)
        d["columns"] = [
            "row_no integer (row of the table, from 1)",
            *(
                f"{c['name']} {c['type'].lower()}"
                + (f' (header "{c["header"]}")' if c["header"] != c["name"] else "")
                + (f" — {c['note']}" if c.get("note") else "")
                for c in t.columns
            ),
        ]
        d["sample"] = [
            {"row_no": i + 1, **{c["name"]: r[j] for j, c in enumerate(t.columns)}} for i, r in enumerate(t.rows[:3])
        ]
        out.append(d)
    return out
