"""A presented result as files: an Excel workbook, a PDF report and a PowerPoint deck. All
three read the same stored result as the page, so they always show the same figures. A
port of src/lib/deliverable-export.ts. The libraries differ (openpyxl, reportlab and
python-pptx here; exceljs, pdfkit and pptxgenjs there), so the files are compared by
what is in them (tests/test_deliverable_files.py), not byte for byte. One difference
shows only there: openpyxl writes numbers to 16 significant digits, exceljs to 17
(0.15 against 0.15000000000000002); Excel shows 15."""

import io
import math
import re
from datetime import UTC, datetime
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from app.deliverables.model import (
    _LONG_MONTHS,
    MS_PER_DAY,
    format_value,
    js_keys,
    len16,
    parse_date,
    to_number,
    utc_parts,
)
from app.domain.timezones import zone
from app.export.js import UNDEFINED, num_str
from app.export.js import text as js_text
from app.sandbox.js import replace as js_replace

NAVY = "00338D"
NAVY_DARK = "001F5C"
SKY = "0091DA"
MUTED = "516A92"
LINE = "D9E1EE"
ZEBRA = "F6F8FC"
COLOURS = ["00338D", "0091DA", "00A3A1", "483698", "C6007E", "F68D2E"]
TONE_COLOUR = {"good": "00A3A1", "bad": "D1345B", "warn": "D68910", "neutral": NAVY}


def is_numeric(f: Any) -> bool:
    return f in ("currency", "number", "integer", "percent")


def cell_of(row: Any, key: str) -> Any:
    """row[key] for a row as stored: an object, or a list read by index."""
    if isinstance(row, dict):
        return row.get(key, UNDEFINED)
    if isinstance(row, list) and key in js_keys(row):
        return row[int(key)]
    return UNDEFINED


def _generated(d: dict[str, Any], tz: str) -> datetime | None:
    """When the result was made, on the clock of `tz`: the workspace's zone. A day given without a
    time is that day everywhere."""
    t = parse_date(d["generatedAt"])
    if t is None:
        return None
    try:
        at = datetime(*utc_parts(t), tzinfo=UTC)
        return at.astimezone(zone(tz)) if ":" in d["generatedAt"] else at
    except (ValueError, OverflowError):  # a year no calendar here goes to
        return None


def generated_at(d: dict[str, Any], tz: str = "UTC") -> str:
    """ "24/12/2026, 13:30:00 (Asia/Kolkata)". In UTC the zone goes without saying, as it did when
    these files were always in UTC."""
    at = _generated(d, tz)
    if at is None:
        return "Invalid Date"
    return at.strftime("%d/%m/%Y, %H:%M:%S") + ("" if at.tzinfo is UTC or tz == "UTC" else f" ({tz})")


# ── Excel ──────────────────────────────────────────────────────────────────────────


def excel_format(f: Any, currency: str) -> str | None:
    if f == "currency":
        if currency == "INR":
            return '[>=10000000]"₹"#\\,##\\,##\\,##0.00;[>=100000]"₹"#\\,##\\,##0.00;"₹"#,##0.00'
        return '"$"#,##0.00' if currency == "USD" else f'#,##0.00 "{currency}"'
    return {"number": "#,##0.00", "integer": "#,##0", "percent": "0.0%", "date": "dd-mmm-yyyy"}.get(f)


def excel_value(v: Any, f: Any) -> Any:
    if v is None or v is UNDEFINED or v == "":
        return None
    if f == "date":
        t = parse_date(v)
        # A date as Excel holds it: days since 30 Dec 1899, as exceljs writes a Date.
        return js_text(v) if t is None else 25569 + t / MS_PER_DAY
    if is_numeric(f):
        n = to_number(v)
        if n is None:
            return js_text(v)
        return n / 100 if f == "percent" and abs(n) > 1 else n
    return num_str(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else js_text(v)


def _sheet_names(titles: list[str]) -> list[str]:
    """At most 31 characters, none of \\ / ? * [ ] :, unique."""
    used = {"summary", "chart data"}
    out: list[str] = []
    for t in titles:
        base = (js_replace(r"\s+", js_replace(r"[\\/?*[\]:]", t, " ", "g"), " ", "g").strip() or "Table")[:28]
        name, i = base, 2
        while name.lower() in used:
            name = f"{base[:25]} {i}"
            i += 1
        used.add(name.lower())
        out.append(name)
    return out


def _fill(colour: str) -> PatternFill:
    return PatternFill(fill_type="solid", fgColor=f"FF{colour}")


def _header(ws: Any, r: int, cols: int) -> None:
    for ci in range(1, cols + 1):
        c = ws.cell(r, ci)
        if c.value is None:
            continue
        c.font = Font(bold=True, color="FFFFFFFF")
        c.fill = _fill(NAVY)
        c.alignment = Alignment(vertical="center")
        c.border = Border(bottom=Side(style="thin", color=f"FF{NAVY_DARK}"))
    ws.row_dimensions[r].height = 20


def to_xlsx(d: dict[str, Any], tz: str = "UTC") -> bytes:
    wb = Workbook()
    s = wb.active
    s.title = "Summary"
    s.sheet_view.showGridLines = False
    for letter, width in zip("ABC", (34, 26, 60), strict=True):
        s.column_dimensions[letter].width = width
    s.merge_cells("A1:C1")
    a1 = s["A1"]
    a1.value = d["title"]
    a1.font = Font(bold=True, size=16, color="FFFFFFFF")
    a1.fill = _fill(NAVY)
    a1.alignment = Alignment(vertical="center", indent=1)
    s.row_dimensions[1].height = 30
    r = 2
    if d.get("subtitle"):
        s.merge_cells(f"A{r}:C{r}")
        s[f"A{r}"].value = d["subtitle"]
        s[f"A{r}"].font = Font(italic=True, color=f"FF{MUTED}")
        r += 1
    sources = f" · Sources: {', '.join(d['sources'])}" if d["sources"] else ""
    s[f"A{r}"].value = f"Generated {generated_at(d, tz)}{sources}"
    s[f"A{r}"].font = Font(size=9, color=f"FF{MUTED}")
    r += 2
    if d.get("summary"):
        s.merge_cells(f"A{r}:C{r}")
        c = s[f"A{r}"]
        c.value = d["summary"]
        c.alignment = Alignment(wrap_text=True, vertical="top")
        s.row_dimensions[r].height = min(120, 15 * math.ceil(len16(d["summary"]) / 110))
        r += 2
    if d["kpis"]:
        s[f"A{r}"].value = "Headline figures"
        s[f"A{r}"].font = Font(bold=True, size=12, color=f"FF{NAVY}")
        r += 1
        for ci, v in enumerate(("Figure", "Value", "Note"), 1):
            s.cell(r, ci, v)
        _header(s, r, 3)
        r += 1
        for k in d["kpis"]:
            s.cell(r, 1, k["label"])
            value = s.cell(r, 2, excel_value(k["value"], k.get("format")))
            if k.get("note"):
                s.cell(r, 3, k["note"])
            fmt = excel_format(k.get("format"), d["currency"])
            if fmt:
                value.number_format = fmt
            value.font = Font(bold=True, color=f"FF{TONE_COLOUR[k.get('tone') or 'neutral']}")
            value.alignment = Alignment(horizontal="right")
            r += 1
        r += 1
    tone_word = {"neutral": "Note", "good": "Good", "bad": "Problem"}
    sections = [
        ("Findings", [[tone_word.get(f["tone"], "Watch"), f["title"], f.get("detail", "")] for f in d["findings"]]),
        ("Next actions", [[f"{i + 1}.", a["text"], a.get("owner", "")] for i, a in enumerate(d["actions"])]),
    ]
    for title, items in sections:
        if not items:
            continue
        s[f"A{r}"].value = title
        s[f"A{r}"].font = Font(bold=True, size=12, color=f"FF{NAVY}")
        r += 1
        for it in items:
            for ci, v in enumerate(it, 1):
                s.cell(r, ci, v)
            for ci in (2, 3):
                s.cell(r, ci).alignment = Alignment(wrap_text=True, vertical="top")
            r += 1
        r += 1

    # One sheet per table
    for t, name in zip(d["tables"], _sheet_names([t["title"] for t in d["tables"]]), strict=True):
        ws = wb.create_sheet(name)
        ws.freeze_panes = "A2"
        cols, rows = t["columns"], t["rows"]
        for ci, c in enumerate(cols, 1):
            longest = max(
                [
                    len16(c["label"]),
                    *(
                        len16(format_value(cell_of(row, c["key"]), c.get("format"), d["currency"]))
                        for row in rows[:200]
                    ),
                ]
            )
            ws.column_dimensions[get_column_letter(ci)].width = min(max(longest + 2, 10), 50)
            ws.cell(1, ci, c["label"])
        _header(ws, 1, len(cols))
        filled: set[int] = set()  # rows holding at least one value
        for ri, row in enumerate(rows, 2):
            for ci, c in enumerate(cols, 1):
                v = excel_value(cell_of(row, c["key"]), c.get("format"))
                if v is not None:
                    ws.cell(ri, ci, v)
                    filled.add(ri)
        money = [i for i, c in enumerate(cols) if c.get("format") == "currency"]
        last_row = len(rows) + 1
        totals_row = last_row + 1 if money and len(rows) > 1 else None
        if totals_row:
            if 0 not in money:
                ws.cell(totals_row, 1, "Total")
            for i in money:
                letter = get_column_letter(i + 1)
                ws.cell(totals_row, i + 1, f"=SUM({letter}2:{letter}{last_row})")
            for ci in range(1, len(cols) + 1):
                cell = ws.cell(totals_row, ci)
                cell.font = Font(bold=True)
                cell.border = Border(top=Side(style="thin", color=f"FF{NAVY}"))
        # A column's format and alignment reach every cell of each row holding a value (exceljs
        # styles a column row by row, skipping rows with nothing in them), and every cell of
        # the total, added after.
        for ci, c in enumerate(cols, 1):
            fmt = excel_format(c.get("format"), d["currency"])
            for ri in range(1, (totals_row or last_row) + 1):
                if ri not in (1, totals_row) and ri not in filled:
                    continue
                cell = ws.cell(ri, ci)
                if fmt:
                    cell.number_format = fmt
                if is_numeric(c.get("format")):
                    cell.alignment = Alignment(horizontal="right")
        for ri in range(3, last_row + 1, 2):
            for ci in range(1, len(cols) + 1):
                ws.cell(ri, ci).fill = _fill(ZEBRA)
        if cols:
            ws.auto_filter.ref = f"A1:{get_column_letter(len(cols))}1"
        if t.get("note") or t.get("truncated"):
            note_row = (totals_row or last_row) + 2
            note = f"First {len(rows)} of {t['truncated']}+ rows." if t.get("truncated") else t["note"]
            cell = ws.cell(note_row, 1, note)
            cell.font = Font(italic=True, color=f"FF{MUTED}")
            # A new row takes its columns' styles (exceljs): the first column's format and alignment.
            first = cols[0].get("format") if cols else None
            fmt = excel_format(first, d["currency"])
            if fmt:
                cell.number_format = fmt
            if is_numeric(first):
                cell.alignment = Alignment(horizontal="right")

    # Chart data, for anyone who wants to chart it their own way
    if d["charts"]:
        cs = wb.create_sheet("Chart data")
        cr = 1
        for c in d["charts"]:
            cs.cell(cr, 1, c["title"]).font = Font(bold=True, size=12, color=f"FF{NAVY}")
            cr += 1
            cs.cell(cr, 1, "")
            for j, sr in enumerate(c["series"]):
                cs.cell(cr, j + 2, sr["name"])
            _header(cs, cr, len(c["series"]) + 1)
            cs.cell(cr, 1).value = ""
            cr += 1
            fmt = excel_format(c.get("format"), d["currency"])
            for i, cat in enumerate(c["categories"]):
                cs.cell(cr, 1, cat)
                for j, sr in enumerate(c["series"]):
                    cell = cs.cell(cr, j + 2, sr["values"][i])
                    if fmt:
                        cell.number_format = fmt
                cr += 1
            cr += 2
        cs.column_dimensions["A"].width = 34
        for j in range(2, 8):
            cs.column_dimensions[get_column_letter(j)].width = 20

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


# ── PDF ────────────────────────────────────────────────────────────────────────────


def pdf_text(s: Any) -> str:
    """The PDF's built-in fonts cover Latin-1 (and a few marks) only; ₹ becomes INR."""
    s = js_text("" if s is None or s is UNDEFINED else s)
    s = js_replace(r"₹\s?", s, "INR ", "g")
    s = js_replace(r"[→⟶]", s, "->", "g").replace("≥", ">=").replace("≤", "<=")
    s = js_replace(r"[✓✔]", s, "", "g")
    return "".join(c for c in s if c in _PDF_CHARS)


_PDF_CHARS = frozenset(
    "\t\n\r" + "".join(map(chr, range(0x20, 0x7F))) + "".join(map(chr, range(0xA0, 0x100))) + "€‚ƒ„…†‡ˆ‰‹Œ‘’“”•–—˜™›œŸ"
)


def hex_(c: str) -> str:
    return f"#{c}"


def to_pdf(d: dict[str, Any], tz: str = "UTC") -> bytes:
    from app.deliverables.model import format_compact
    from app.deliverables.pdf import Document

    W, H, M = 841.89, 595.28, 36
    doc = Document(W, H, M, {"Title": d["title"], "Producer": "Agent Studio", "Creator": "Agent Studio"})
    CW = W - 2 * M
    cur = d["currency"]

    def bottom() -> float:
        return H - M - 18

    def ensure(h: float) -> None:
        if doc.y + h > bottom():
            doc.add_page()

    def heading(t: str) -> None:
        ensure(40)
        doc.move_down(0.6)
        doc.font("Helvetica-Bold").size(13).fill_color(hex_(NAVY)).text(pdf_text(t), M, doc.y)
        doc.move_down(0.3)

    # Cover band
    doc.rect(0, 0, W, 108).fill(hex_(NAVY))
    doc.rect(0, 104, W, 4).fill(hex_(SKY))
    doc.fill_color("#9FD5F2").font("Helvetica").size(9).text("AGENT RESULT", M, 26, characterSpacing=1.5)
    doc.fill_color("#FFFFFF").font("Helvetica-Bold").size(22).text(pdf_text(d["title"]), M, 40, width=CW)
    if d.get("subtitle"):
        doc.fill_color("#CFE2FF").font("Helvetica").size(11).text(pdf_text(d["subtitle"]), M, doc.y + 2, width=CW)
    sources = "   ·   " + "   ·   ".join(d["sources"]) if d["sources"] else ""
    doc.fill_color("#B9CDF0").size(9).text(pdf_text(f"{generated_at(d, tz)}{sources}"), M, 88, width=CW)
    doc.y = 126

    if d.get("summary"):
        doc.font("Helvetica").size(10.5).fill_color("#2C4372").text(
            pdf_text(d["summary"]), M, doc.y, width=CW, lineGap=2
        )
        doc.move_down(0.8)

    # Headline figures
    kpis = d["kpis"]
    if kpis:
        per = min(len(kpis), 4)
        gap, th = 10, 62
        tw = (CW - gap * (per - 1)) / per
        for i in range(0, len(kpis), per):
            ensure(th + 10)
            y = doc.y
            for j, k in enumerate(kpis[i : i + per]):
                x = M + j * (tw + gap)
                doc.rounded_rect(x, y, tw, th, 6).line_width(0.8).stroke_color(hex_(LINE)).fill_and_stroke(
                    "#FFFFFF", hex_(LINE)
                )
                doc.rect(x, y, 4, th).fill(hex_(TONE_COLOUR[k.get("tone") or "neutral"]))
                doc.fill_color(hex_(MUTED)).font("Helvetica").size(8).text(
                    pdf_text(k["label"].upper()), x + 12, y + 9, width=tw - 20, characterSpacing=0.4
                )
                value_colour = {"bad": "A3243F", "good": "007B79", "warn": "9A5B00"}.get(k.get("tone"), NAVY_DARK)
                doc.fill_color(hex_(value_colour)).font("Helvetica-Bold").size(16).text(
                    pdf_text(format_value(k["value"], k.get("format"), cur)), x + 12, y + 22, width=tw - 20
                )
                if k.get("note"):
                    doc.fill_color(hex_(MUTED)).font("Helvetica").size(7.5).text(
                        pdf_text(k["note"]), x + 12, y + 44, width=tw - 20, height=14, ellipsis=True
                    )
            doc.y = y + th + 10

    # Charts, two to a row
    charts = d["charts"]
    if charts:
        heading("Charts")
        gap, ch = 14, 200
        cw = CW if len(charts) == 1 else (CW - gap) / 2
        for i in range(0, len(charts), 2):
            ensure(ch + 24)
            y = doc.y
            for j, c in enumerate(charts[i : i + 2]):
                _pdf_chart(doc, c, cur, M + j * (cw + gap), y, CW if len(charts) == 1 else cw, ch, format_compact)
            doc.y = y + ch + 14

    # Findings and actions
    sections = [
        ("Findings", [(TONE_COLOUR[f["tone"]], f["title"], f.get("detail")) for f in d["findings"]]),
        ("Next actions", [(NAVY, f"{i + 1}. {a['text']}", f"Owner: {a['owner']}" if a.get("owner") else None)
                          for i, a in enumerate(d["actions"])]),
    ]  # fmt: skip
    for title, items in sections:
        if not items:
            continue
        heading(title)
        for colour, head, body in items:
            ensure(30)
            y = doc.y
            doc.circle(M + 4, y + 5, 3).fill(hex_(colour))
            doc.fill_color("#0A1B3D").font("Helvetica-Bold").size(10).text(pdf_text(head), M + 14, y, width=CW - 14)
            if body:
                doc.fill_color(hex_(MUTED)).font("Helvetica").size(9).text(
                    pdf_text(body), M + 14, doc.y + 1, width=CW - 14
                )
            doc.move_down(0.4)

    # Tables
    for t in d["tables"]:
        # A table's heading travels with its first few rows.
        ensure(40 + 18 * min(max(len(t["rows"]), 1) + 1, 4))
        heading(f"{t['title']} ({len(t['rows'])}{'+' if t.get('truncated') else ''})")
        _pdf_table(doc, t, cur, M, CW, bottom)
        if t.get("note"):
            doc.fill_color(hex_(MUTED)).font("Helvetica-Oblique").size(8.5).text(
                pdf_text(t["note"]), M, doc.y + 4, width=CW
            )

    # Footer on every page
    count = len(doc.pages)
    for i in range(count):
        doc.switch_to_page(i)
        # The footer sits in the bottom margin; with the margin in force a new page would start.
        keep = doc.page.margins["bottom"]
        doc.page.margins["bottom"] = 0
        doc.fill_color(hex_(MUTED)).font("Helvetica").size(8)
        doc.text(pdf_text(f"{d['title']}  ·  Agent Studio"), M, H - M + 6, width=CW / 2, lineBreak=False)
        doc.text(f"Page {i + 1} of {count}", M + CW / 2, H - M + 6, width=CW / 2, align="right", lineBreak=False)
        doc.page.margins["bottom"] = keep
    return doc.output()


def _to_fixed(x: float, digits: int) -> str:
    from decimal import ROUND_HALF_UP, Decimal

    return format(Decimal(x).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP), "f")


def _pdf_chart(doc: Any, c: dict[str, Any], cur: str, x: float, y: float, w: float, h: float, compact: Any) -> None:
    doc.rounded_rect(x, y, w, h, 6).line_width(0.8).stroke_color(hex_(LINE)).stroke()
    doc.fill_color("#0A1B3D").font("Helvetica-Bold").size(10).text(
        pdf_text(c["title"]), x + 10, y + 8, width=w - 20, height=14, ellipsis=True
    )
    top = y + 28
    fmt = c.get("format")
    if c["kind"] == "donut":
        values = [max(v, 0) for v in (c["series"][0]["values"] if c["series"] else [])]
        total = sum(values) or 1
        R = min(h - 50, 140) / 2
        r = R * 0.62
        cx, cy = x + 14 + R, top + 8 + R
        a0 = -math.pi / 2
        for i, v in enumerate(values):
            sweep = (v / total) * math.pi * 2
            if sweep <= 0:
                continue
            a1 = a0 + min(sweep, math.pi * 2 - 1e-4)
            large = 1 if sweep > math.pi else 0

            def p(rad: float, a: float) -> str:
                return f"{_to_fixed(cx + rad * math.cos(a), 2)} {_to_fixed(cy + rad * math.sin(a), 2)}"

            doc.path(
                f"M {p(R, a0)} A {num_str(R)} {num_str(R)} 0 {large} 1 {p(R, a1)} L {p(r, a1)} "
                f"A {num_str(r)} {num_str(r)} 0 {large} 0 {p(r, a0)} Z"
            ).fill(hex_(COLOURS[i % len(COLOURS)]))
            a0 += sweep
        doc.fill_color(hex_(NAVY_DARK)).font("Helvetica-Bold").size(11).text(
            pdf_text(compact(total, fmt, cur)), cx - R, cy - 6, width=2 * R, align="center"
        )
        ly = top + 6
        lx = cx + R + 18
        lw = x + w - lx - 10
        for i, cat in enumerate(c["categories"]):
            if ly > y + h - 14:
                continue
            doc.rect(lx, ly + 2, 7, 7).fill(hex_(COLOURS[i % len(COLOURS)]))
            share = num_str(math.floor(values[i] / total * 1000 + 0.5) / 10)
            doc.fill_color("#2C4372").font("Helvetica").size(8).text(
                pdf_text(f"{cat}  {format_value(values[i], fmt, cur)}  ({share}%)"),
                lx + 12, ly, width=lw, height=11, ellipsis=True,
            )  # fmt: skip
            ly += 14
        return
    cats, series = c["categories"], c["series"]
    L, Rx, T = x + 52, x + w - 12, top + 4
    B = y + h - (40 if len(cats) > 6 else 24)
    every = [v for s in series for v in s["values"]]
    lo, hi = min([0, *every]), max([0, *every])
    if hi == lo:
        hi = lo + 1
    span = hi - lo
    raw = span / 4
    power = 10 ** math.floor(math.log10(raw))
    step = next((m * power for m in (1, 2, 2.5, 5, 10) if m * power >= raw), raw)
    lo = math.floor(lo / step) * step
    hi = math.ceil(hi / step) * step

    def y_of(v: float) -> float:
        return B - ((v - lo) / ((hi - lo) or 1)) * (B - T)

    v = lo
    while v <= hi + step * 1e-3:
        doc.move_to(L, y_of(v)).line_to(Rx, y_of(v)).line_width(0.5).stroke_color(
            "#B8C4D8" if v == 0 else "#E8EDF5"
        ).stroke()
        doc.fill_color("#6A7FA6").font("Helvetica").size(7).text(
            pdf_text(compact(v, fmt, cur)), x + 4, y_of(v) - 4, width=L - x - 8, align="right"
        )
        v += step
    n = max(len(cats), 1)
    band = (Rx - L) / n
    if c["kind"] == "bar":
        m = len(series)
        gw = band * 0.72
        bw = gw / m
        for i in range(len(cats)):
            for j, s in enumerate(series):
                val = s["values"][i] if i < len(s["values"]) else 0
                bx = L + i * band + (band - gw) / 2 + j * bw
                y1, y2 = y_of(max(val, 0)), y_of(min(val, 0))
                doc.rect(bx + 0.5, y1, max(bw - 1, 1), max(y2 - y1, 0.5)).fill(hex_(COLOURS[j % len(COLOURS)]))
    else:
        for j, s in enumerate(series):
            for i, val in enumerate(s["values"]):
                px, py = L + i * band + band / 2, y_of(val)
                if i == 0:
                    doc.move_to(px, py)
                else:
                    doc.line_to(px, py)
            doc.line_width(1.6).stroke_color(hex_(COLOURS[j % len(COLOURS)])).stroke()
            for i, val in enumerate(s["values"]):
                doc.circle(L + i * band + band / 2, y_of(val), 2).fill(hex_(COLOURS[j % len(COLOURS)]))
    rotate = len(cats) > 6
    for i, cat in enumerate(cats):
        cx = L + i * band + band / 2
        label = pdf_text(cat[:13] + "…" if len16(cat) > 14 else cat)
        if rotate:
            doc.save().rotate(-35, (cx, B + 6))
            doc.fill_color("#6A7FA6").font("Helvetica").size(6.5).text(
                label, cx - 60, B + 3, width=60, align="right", lineBreak=False
            )
            doc.restore()
        else:
            doc.fill_color("#6A7FA6").font("Helvetica").size(7).text(
                label, cx - band / 2, B + 5, width=band, align="center", lineBreak=False
            )


def _pdf_table(doc: Any, t: dict[str, Any], cur: str, x: float, width: float, bottom: Any) -> None:
    rows, cols = t["rows"], t["columns"]
    if not rows:
        doc.fill_color(hex_(MUTED)).font("Helvetica").size(9).text("Nothing to show.", x, doc.y)
        return
    size, pad, row_h = 8, 5, 16

    def cell(row: Any, c: dict[str, Any]) -> str:
        return pdf_text(format_value(cell_of(row, c["key"]), c.get("format"), cur))

    # Widths from the content, scaled to the page.
    doc.font("Helvetica").size(size)
    natural = []
    for c in cols:
        sample = [doc.width_of_string(cell(row, c)) for row in rows[:60]]
        doc.font("Helvetica-Bold")
        head = doc.width_of_string(pdf_text(c["label"].upper()))
        doc.font("Helvetica")
        natural.append(min(max([head, *sample]) + pad * 2, 220))
    total = sum(natural)
    widths = [w / total * width for w in natural]

    def fit(s: str, w: float) -> str:
        if doc.width_of_string(s) <= w:
            return s
        lo, hi = 0, len(s)
        while lo < hi:
            mid = math.ceil((lo + hi) / 2)
            if doc.width_of_string(s[:mid] + "…") <= w:
                lo = mid
            else:
                hi = mid - 1
        return s[:lo] + "…"

    def draw_header() -> None:
        y = doc.y
        doc.rect(x, y, width, row_h + 2).fill(hex_(NAVY))
        cx = x
        doc.font("Helvetica-Bold").size(7.5).fill_color("#FFFFFF")
        for i, c in enumerate(cols):
            doc.text(
                fit(pdf_text(c["label"].upper()), widths[i] - pad * 2), cx + pad, y + 5,
                width=widths[i] - pad * 2, align="right" if is_numeric(c.get("format")) else "left", lineBreak=False,
            )  # fmt: skip
            cx += widths[i]
        doc.y = y + row_h + 2

    if doc.y + row_h * 3 > bottom():
        doc.add_page()
    draw_header()
    for ri, row in enumerate(rows):
        if doc.y + row_h > bottom():
            doc.add_page()
            draw_header()
        y = doc.y
        if ri % 2 == 1:
            doc.rect(x, y, width, row_h).fill(hex_(ZEBRA))
        cx = x
        doc.font("Helvetica").size(size).fill_color("#0A1B3D")
        for i, c in enumerate(cols):
            doc.text(
                fit(cell(row, c), widths[i] - pad * 2), cx + pad, y + 4.5,
                width=widths[i] - pad * 2, align="right" if is_numeric(c.get("format")) else "left", lineBreak=False,
            )  # fmt: skip
            cx += widths[i]
        doc.move_to(x, y + row_h).line_to(x + width, y + row_h).line_width(0.4).stroke_color("#EDF1F7").stroke()
        doc.y = y + row_h
    if t.get("truncated"):
        doc.fill_color(hex_(MUTED)).font("Helvetica-Oblique").size(8).text(
            f"First {len(rows)} of {t['truncated']}+ rows. The full list is in the Excel download.",
            x,
            doc.y + 4,
            width=width,
        )
    doc.move_down(0.6)


# ── PowerPoint ─────────────────────────────────────────────────────────────────────
#
# python-pptx builds the deck and the charts' data; each shape, text box and table is
# written as pptxgenjs writes it, so the slides hold the same shapes, text and styles.

EMU = 914400
FONT = "Calibri"
_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_P = "http://schemas.openxmlformats.org/presentationml/2006/main"
_C = "http://schemas.openxmlformats.org/drawingml/2006/chart"


def _emu(inches: float) -> int:
    return math.floor(inches * EMU + 0.5)


def _esc(s: str) -> str:
    from xml.sax.saxutils import escape

    return escape(s, {'"': "&quot;", "'": "&apos;"})


def _run_props(o: dict[str, Any], tag: str = "a:rPr") -> str:
    xml = f'<{tag} lang="en-US"'
    if o.get("fontSize"):
        xml += f' sz="{math.floor(o["fontSize"] * 100 + 0.5)}"'
    if o.get("bold"):
        xml += ' b="1"'
    if o.get("charSpacing"):
        xml += f' spc="{math.floor(o["charSpacing"] * 100 + 0.5)}" kern="0"'
    xml += ' dirty="0">'
    if o.get("color"):
        xml += f'<a:solidFill><a:srgbClr val="{o["color"]}"/></a:solidFill>'
    if o.get("fontFace"):
        f = o["fontFace"]
        xml += (f'<a:latin typeface="{f}" pitchFamily="34" charset="0"/><a:ea typeface="{f}" pitchFamily="34" '
                f'charset="-122"/><a:cs typeface="{f}" pitchFamily="34" charset="-120"/>')  # fmt: skip
    return xml + f"</{tag}>"


_BULLET_MARGIN = 27 * 12700


def _para_props(o: dict[str, Any]) -> str:
    xml = "<a:pPr"
    xml += {"left": ' algn="l"', "right": ' algn="r"', "center": ' algn="ctr"'}.get(o.get("align") or "", "")
    level = o.get("indentLevel") or 0
    if level > 0:
        xml += f' lvl="{level}"'
    space = ""
    if o.get("paraSpaceAfter"):
        space = f'<a:spcAft><a:spcPts val="{math.floor(o["paraSpaceAfter"] * 100 + 0.5)}"/></a:spcAft>'
    bullet = o.get("bullet")
    margin = _BULLET_MARGIN + _BULLET_MARGIN * level if level > 0 else _BULLET_MARGIN
    if isinstance(bullet, dict) and bullet.get("type") == "number":
        xml += f' marL="{margin}" indent="-{_BULLET_MARGIN}"'
        marker = '<a:buSzPct val="100000"/><a:buFont typeface="+mj-lt"/><a:buAutoNum type="arabicPeriod" startAt="1"/>'
    elif isinstance(bullet, dict) and bullet.get("code"):
        xml += f' marL="{margin}" indent="-{_BULLET_MARGIN}"'
        marker = f'<a:buSzPct val="100000"/><a:buChar char="&#x{bullet["code"]};"/>'
    else:
        xml += ' indent="0" marL="0"'
        marker = "<a:buNone/>"
    return xml + ">" + space + marker + "</a:pPr>"


def _lines(items: list[tuple[str, dict[str, Any]]]) -> list[tuple[str, dict[str, Any]]]:
    """Each line of each text its own paragraph, as pptxgenjs splits them (a text that
    ends with a line break is kept whole)."""
    crlf = "\r\n"
    out: list[tuple[str, dict[str, Any]]] = []
    for text, own in items:
        text = re.sub(r"\r*\n", crlf, text)
        if crlf in text and not text.endswith("\n"):
            out.extend((line, own) for line in text.split(crlf))
        else:
            out.append((text, own))
    return out


def _paragraphs(items: list[tuple[str, dict[str, Any]]], base: dict[str, Any]) -> str:
    """Text runs, a paragraph each (every run here ends its line)."""
    xml = ""
    for text, own in _lines(items):
        o = {**base, **own}
        run = f"<a:r>{_run_props(o)}<a:t>{_esc(text)}</a:t></a:r>" if text else ""
        size = f' sz="{math.floor(o["fontSize"] * 100 + 0.5)}"' if o.get("fontSize") else ""
        end = f'<a:endParaRPr lang="en-US"{size} dirty="0"/>'
        xml += f"<a:p>{_para_props(o)}{run}{end}</a:p>"
    return xml


class _Slide:
    def __init__(self, tree: Any) -> None:
        self.tree = tree
        self.n = {"Text": 0, "Shape": 0}

    def _id(self) -> int:
        return len(self.tree) + 10

    def add(self, xml: str) -> None:
        from lxml import etree

        self.tree.append(etree.fromstring(f'<root xmlns:a="{_A}" xmlns:p="{_P}">{xml}</root>')[0])

    def shape(self, prst: str, x: float, y: float, w: float, h: float, fill: str, line: str | None = None,
              radius: float | None = None) -> None:  # fmt: skip
        name = f"Shape {self.n['Shape']}"
        self.n["Shape"] += 1
        cx, cy = _emu(w), _emu(h)
        av = f'<a:gd name="adj" fmla="val {math.floor(_emu(radius) * 100000 / min(cx, cy) + 0.5)}"/>' if radius else ""
        ln = (f'<a:ln w="12700"><a:solidFill><a:srgbClr val="{line}"/></a:solidFill><a:prstDash val="solid"/></a:ln>'
              if line else "<a:ln/>")  # fmt: skip
        self.add(
            f'<p:sp><p:nvSpPr><p:cNvPr id="{self._id()}" name="{name}"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:spPr>'
            f'<a:xfrm><a:off x="{_emu(x)}" y="{_emu(y)}"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
            f'<a:prstGeom prst="{prst}"><a:avLst>{av}</a:avLst></a:prstGeom>'
            f'<a:solidFill><a:srgbClr val="{fill}"/></a:solidFill>{ln}</p:spPr></p:sp>'
        )

    def text(self, items: list[tuple[str, dict[str, Any]]] | str, x: float, y: float, w: float, h: float,
             **o: Any) -> None:  # fmt: skip
        if isinstance(items, str):
            items = [(items, {})]
        name = f"Text {self.n['Text']}"
        self.n["Text"] += 1
        fill = f'<a:solidFill><a:srgbClr val="{o["fill"]}"/></a:solidFill>' if o.get("fill") else "<a:noFill/>"
        insets = ""
        if o.get("margin"):
            m = o["margin"] * 12700
            insets = f' lIns="{m}" tIns="{m}" rIns="{m}" bIns="{m}"'
        anchor = {"top": "t", "middle": "ctr", "bottom": "b"}.get(o.get("valign") or "", "ctr")
        fit = "<a:normAutofit/>" if o.get("fit") == "shrink" else ""
        base: dict[str, Any] = {
            k: o[k]
            for k in ("fontSize", "bold", "color", "fontFace", "charSpacing", "align", "paraSpaceAfter")
            if k in o
        }
        self.add(
            f'<p:sp><p:nvSpPr><p:cNvPr id="{self._id()}" name="{name}"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:spPr>'
            f'<a:xfrm><a:off x="{_emu(x)}" y="{_emu(y)}"/><a:ext cx="{_emu(w)}" cy="{_emu(h)}"/></a:xfrm>'
            f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>{fill}<a:ln/></p:spPr>'
            f'<p:txBody><a:bodyPr wrap="square"{insets} rtlCol="0" anchor="{anchor}">{fit}</a:bodyPr><a:lstStyle/>'
            f"{_paragraphs(items, base)}</p:txBody></p:sp>"
        )

    def slide_number(self) -> None:
        self.add(
            f'<p:sp><p:nvSpPr><p:cNvPr id="{self._id()}" name="Slide Number Placeholder 0"/><p:cNvSpPr>'
            '<a:spLocks noGrp="1"/></p:cNvSpPr><p:nvPr><p:ph type="sldNum" sz="quarter" idx="4294967295"/></p:nvPr>'
            '</p:nvSpPr><p:spPr><a:xfrm><a:off x="11430000" y="6446520"/><a:ext cx="457200" cy="274320"/></a:xfrm>'
            '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr><p:txBody><a:bodyPr/><a:lstStyle><a:lvl1pPr>'
            '<a:defRPr sz="900"><a:solidFill><a:srgbClr val="7C90B3"/></a:solidFill><a:latin typeface="Calibri"/>'
            '<a:ea typeface="Calibri"/><a:cs typeface="Calibri"/></a:defRPr></a:lvl1pPr></a:lstStyle><a:p>'
            '<a:pPr algn="l"/><a:fld id="{F7021451-1387-4CA6-816F-3879F97B5CBC}" type="slidenum">'
            '<a:rPr b="0" lang="en-US"/>'
            '<a:t>‹#›</a:t></a:fld><a:endParaRPr lang="en-US"/></a:p></p:txBody></p:sp>'
        )

    def table(self, rows: list[list[dict[str, Any]]], x: float, y: float, w: float, row_h: float, font_size: float,
              cols: int) -> None:  # fmt: skip
        col_w = _emu(w) // cols if cols else _emu(w)
        grid = "".join(f'<a:gridCol w="{col_w}"/>' for _ in range(cols))
        border = "".join(
            f'<a:{side} w="6350" cap="flat" cmpd="sng" algn="ctr"><a:solidFill><a:srgbClr val="{LINE}"/></a:solidFill>'
            '<a:prstDash val="solid"/><a:round/><a:headEnd type="none" w="med" len="med"/><a:tailEnd type="none" '
            f'w="med" len="med"/></a:{side}>'
            for side in ("lnL", "lnR", "lnT", "lnB")
        )
        body = ""
        for row in rows:
            body += f'<a:tr h="{_emu(row_h)}">'
            for cell in row:
                o = {"fontSize": font_size, "fontFace": FONT, "color": "0A1B3D", **cell.get("options", {})}
                span = f' gridSpan="{cell["span"]}"' if (cell.get("span") or 1) > 1 else ""
                para = _paragraphs([(cell["text"], {})], o).replace(
                    '<a:endParaRPr lang="en-US"', '<a:endParaRPr lang="en-US"', 1
                )
                fill = o.get("fill")
                fill_xml = f'<a:solidFill><a:srgbClr val="{fill}"/></a:solidFill>' if fill else ""
                body += (
                    f"<a:tc{span}><a:txBody><a:bodyPr/><a:lstStyle/>{para}</a:txBody>"
                    f'<a:tcPr marL="91440" marR="91440" marT="45720" marB="45720">{border}{fill_xml}</a:tcPr></a:tc>'
                )
                for _ in range(1, cell.get("span") or 1):
                    body += '<a:tc hMerge="1"><a:tcPr/></a:tc>'
            body += "</a:tr>"
        self.add(
            f'<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="{self._id()}" name="Table 0"/><p:cNvGraphicFramePr>'
            '<a:graphicFrameLocks noGrp="1"/></p:cNvGraphicFramePr><p:nvPr/></p:nvGraphicFramePr>'
            f'<p:xfrm><a:off x="{_emu(x)}" y="{_emu(y)}"/><a:ext cx="{_emu(w)}" cy="{EMU}"/></p:xfrm>'
            '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/table"><a:tbl><a:tblPr/>'
            f"<a:tblGrid>{grid}</a:tblGrid>{body}</a:tbl></a:graphicData></a:graphic></p:graphicFrame>"
        )


def _background(part_element: Any, colour: str) -> None:
    from lxml import etree

    c_sld = part_element.find(f"{{{_P}}}cSld")
    old = c_sld.find(f"{{{_P}}}bg")
    if old is not None:
        c_sld.remove(old)
    bg = etree.fromstring(
        f'<p:bg xmlns:p="{_P}" xmlns:a="{_A}"><p:bgPr><a:solidFill><a:srgbClr val="{colour}"/></a:solidFill>'
        "<a:effectLst/></p:bgPr></p:bg>"
    )
    c_sld.insert(0, bg)


def to_pptx(d: dict[str, Any], tz: str = "UTC") -> bytes:
    from pptx import Presentation
    from pptx.util import Emu

    prs = Presentation()
    prs.slide_width, prs.slide_height = Emu(12192000), Emu(6858000)
    plain = prs.slide_layouts[6]  # blank: placeholders only, none of them shown
    master = prs.slide_layouts[5]  # becomes "AS": the bar and footer every slide after the cover shows
    master.name = "AS"
    _background(master._element, "FFFFFF")
    tree = master.shapes._spTree
    for ph in [sp for sp in tree if sp.tag.endswith("}sp")]:
        tree.remove(ph)
    layout = _Slide(tree)
    layout.shape("rect", 0, 0, 13.33, 0.1, NAVY)
    layout.text(f"{d['title']}  ·  Agent Studio", 0.4, 7.05, 9, 0.3, fontSize=9, color="7C90B3", fontFace=FONT)
    prs.core_properties.title = d["title"]

    def new_slide(cover: bool = False) -> _Slide:
        s = prs.slides.add_slide(plain if cover else master)
        out = _Slide(s.shapes._spTree)
        out.pptx = s  # type: ignore[attr-defined]
        return out

    def title(s: _Slide, text: str, sub: str | None = None) -> None:
        s.text(text, 0.5, 0.3, 12.3, 0.6, fontSize=24, bold=True, color=NAVY_DARK, fontFace=FONT)
        if sub:
            s.text(sub, 0.5, 0.85, 12.3, 0.35, fontSize=12, color=MUTED, fontFace=FONT)

    # Title slide
    cover = new_slide(cover=True)
    _background(cover.pptx._element, NAVY)  # type: ignore[attr-defined]
    cover.shape("rect", 0, 5.6, 13.33, 0.08, SKY, line=SKY)
    cover.text("AGENT RESULT", 0.8, 1.9, 11, 0.4, fontSize=12, color="9FD5F2", charSpacing=4, fontFace=FONT)
    cover.text(d["title"], 0.8, 2.3, 11.7, 1.4, fontSize=40, bold=True, color="FFFFFF", fontFace=FONT, valign="top")
    if d.get("subtitle"):
        cover.text(d["subtitle"], 0.8, 3.8, 11.7, 0.6, fontSize=18, color="CFE2FF", fontFace=FONT)
    at = _generated(d, tz)
    when = f"{at.day:02d} {_LONG_MONTHS[at.month - 1]} {at.year}" if at else "Invalid Date"
    sources = "   ·   " + "   ·   ".join(d["sources"]) if d["sources"] else ""
    cover.text(f"{when}{sources}", 0.8, 5.85, 11.7, 0.4, fontSize=12, color="B9CDF0", fontFace=FONT)

    # Headline figures (and the summary)
    kpis = d["kpis"]
    if kpis or d.get("summary"):
        s = new_slide()
        title(s, "At a glance")
        per = min(max(len(kpis), 1), 4)
        gap, th = 0.25, 1.5
        tw = (12.3 - gap * (per - 1)) / per
        for i, k in enumerate(kpis):
            row, col = divmod(i, per)
            x, y = 0.5 + col * (tw + gap), 1.35 + row * (th + 0.25)
            tone = TONE_COLOUR[k.get("tone") or "neutral"]
            s.shape("roundRect", x, y, tw, th, "FFFFFF", line=LINE, radius=0.08)
            s.shape("rect", x, y, 0.08, th, tone, line=tone)
            s.text(k["label"].upper(), x + 0.25, y + 0.12, tw - 0.4, 0.35, fontSize=11, color=MUTED, fontFace=FONT)
            colour = {"bad": "A3243F", "good": "007B79"}.get(k.get("tone"), NAVY_DARK)
            s.text(format_value(k["value"], k.get("format"), d["currency"]), x + 0.25, y + 0.45, tw - 0.4, 0.6,
                   fontSize=24, bold=True, color=colour, fontFace=FONT, fit="shrink")  # fmt: skip
            if k.get("note"):
                s.text(k["note"], x + 0.25, y + 1.05, tw - 0.4, 0.35, fontSize=10, color=MUTED, fontFace=FONT)
        if d.get("summary"):
            rows = math.ceil(len(kpis) / per)
            s.text(d["summary"], 0.5, 1.4 + rows * 1.75, 12.3, 1.6, fontSize=14, color="2C4372", fontFace=FONT,
                   valign="top", fill="F3F7FD", margin=12)  # fmt: skip
        s.slide_number()

    # One native chart per slide
    for c in d["charts"]:
        s = new_slide()
        title(s, c["title"], c.get("note"))
        _chart(s, c, d["currency"])
        s.slide_number()

    # Findings and actions
    if d["findings"] or d["actions"]:
        s = new_slide()
        title(s, "Findings and next actions")
        both = bool(d["findings"] and d["actions"])
        if d["findings"]:
            items: list[tuple[str, dict[str, Any]]] = []
            for f in d["findings"]:
                items.append((f["title"], {"bold": True, "color": TONE_COLOUR[f["tone"]], "bullet": {"code": "25CF"}}))
                if f.get("detail"):
                    items.append((f["detail"], {"color": "2C4372", "fontSize": 12, "indentLevel": 1}))
            s.text(
                items, 0.5, 1.3, 6 if both else 12.3, 5.6, fontSize=14, fontFace=FONT, valign="top", paraSpaceAfter=6
            )
        if d["actions"]:
            items = []
            for a in d["actions"]:
                owner = f"  ({a['owner']})" if a.get("owner") else ""
                items.append((f"{a['text']}{owner}", {"bullet": {"type": "number"}, "color": "0A1B3D"}))
            s.text(items, 6.8 if both else 0.5, 1.3, 6 if both else 12.3, 5.6, fontSize=14, fontFace=FONT, valign="top",
                   paraSpaceAfter=8)  # fmt: skip
        s.slide_number()

    # Tables, a page of rows per slide (a few slides at most; Excel has the rest)
    per_slide, max_slides = 12, 4
    for tbl in d["tables"]:
        rows_ = tbl["rows"]
        pages = max(1, min(math.ceil(len(rows_) / per_slide), max_slides))
        for p in range(pages):
            s = new_slide()
            more = " · the full list is in the Excel download" if len(rows_) > per_slide * max_slides else ""
            title(s, f"{tbl['title']} ({p + 1}/{pages})" if pages > 1 else tbl["title"],
                  f"{len(rows_)}{'+' if tbl.get('truncated') else ''} rows{more}")  # fmt: skip
            cols = tbl["columns"]
            head = [{"text": c["label"], "options": {"bold": True, "color": "FFFFFF", "fill": NAVY,
                                                     "align": "right" if is_numeric(c.get("format")) else "left"}}
                    for c in cols]  # fmt: skip
            body = [
                [{"text": format_value(cell_of(row, c["key"]), c.get("format"), d["currency"]),
                  "options": {"align": "right" if is_numeric(c.get("format")) else "left",
                              "fill": ZEBRA if ri % 2 else "FFFFFF"}} for c in cols]
                for ri, row in enumerate(rows_[p * per_slide : (p + 1) * per_slide])
            ]  # fmt: skip
            grid = [head, *body] if rows_ else [head, [{"text": "Nothing to show.", "span": len(cols) or 1}]]
            s.table(grid, 0.5, 1.35, 12.3, 0.36, 9 if len(cols) > 8 else 11, len(cols))
            s.slide_number()

    out = io.BytesIO()
    prs.save(out)
    return out.getvalue()


def _chart(s: _Slide, c: dict[str, Any], currency: str) -> None:
    from lxml import etree
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE

    kind = c["kind"]
    data = CategoryChartData()
    data.categories = c["categories"]
    # A doughnut shows its first series only, as pptxgenjs draws it.
    for sr in c["series"][:1] if kind == "donut" else c["series"]:
        data.add_series(sr["name"], sr["values"])
    chart_type = {"donut": XL_CHART_TYPE.DOUGHNUT, "line": XL_CHART_TYPE.LINE_MARKERS}.get(
        kind, XL_CHART_TYPE.COLUMN_CLUSTERED
    )
    frame = s.pptx.shapes.add_chart(chart_type, _emu(0.5), _emu(1.3), _emu(12.3), _emu(5.5), data)  # type: ignore[attr-defined]
    cs = frame.chart._chartSpace
    fmt = (
        ('"₹"#,##0' if currency == "INR" else "#,##0")
        if c.get("format") == "currency"
        else "0%"
        if c.get("format") == "percent"
        else "#,##0"
    )
    show_legend = kind == "donut" or len(c["series"]) > 1
    show_value = kind != "donut" and len(c["categories"]) * len(c["series"]) <= 12

    def el(xml: str) -> Any:
        return etree.fromstring(f'<root xmlns:c="{_C}" xmlns:a="{_A}">{xml}</root>')[0]

    def txpr(sz: int) -> str:
        return (f'<c:txPr><a:bodyPr/><a:lstStyle/><a:p><a:pPr><a:defRPr sz="{sz}"/></a:pPr>'
                '<a:endParaRPr lang="en-US"/></a:p></c:txPr>')  # fmt: skip

    def labels() -> str:
        return (f'<c:dLbls><c:numFmt formatCode="{_esc(fmt)}" sourceLinked="0"/>'
                '<c:spPr><a:noFill/><a:ln><a:noFill/></a:ln>'
                f'</c:spPr>{txpr(1000)}<c:showLegendKey val="0"/><c:showVal val="{1 if show_value else 0}"/>'
                f'<c:showCatName val="0"/><c:showSerName val="0"/><c:showPercent val="{1 if kind == "donut" else 0}"/>'
                '<c:showBubbleSize val="0"/></c:dLbls>')  # fmt: skip

    c_ns = f"{{{_C}}}"
    chart = cs.find(f"{c_ns}chart")
    plot = chart.find(f"{c_ns}plotArea")
    group = next(e for e in plot if e.tag.endswith("Chart"))
    for i, ser in enumerate(group.findall(f"{c_ns}ser")):
        colour = COLOURS[i % len(COLOURS)]
        for old in (
            ser.findall(f"{c_ns}spPr")
            + ser.findall(f"{c_ns}dLbls")
            + ser.findall(f"{c_ns}marker")
            + ser.findall(f"{c_ns}dPt")
        ):
            ser.remove(old)
        anchor = ser.find(f"{c_ns}tx")
        at = list(ser).index(anchor) + 1
        if kind == "donut":
            sp = '<c:spPr><a:ln w="9525"><a:solidFill><a:srgbClr val="F9F9F9"/></a:solidFill></a:ln></c:spPr>'
            points = "".join(
                f'<c:dPt><c:idx val="{p}"/><c:bubble3D val="0"/><c:spPr><a:solidFill>'
                f'<a:srgbClr val="{COLOURS[p % len(COLOURS)]}"/>'
                "</a:solidFill></c:spPr></c:dPt>"
                for p in range(len(c["categories"]))
            )
            parts = [sp, *([points] if points else []), labels()]
        elif kind == "line":
            sp = (f'<c:spPr><a:solidFill><a:srgbClr val="{colour}"/></a:solidFill><a:ln w="25400" cap="flat">'
                  f'<a:solidFill><a:srgbClr val="{colour}"/></a:solidFill></a:ln></c:spPr>')  # fmt: skip
            marker = ('<c:marker><c:symbol val="circle"/><c:size val="6"/><c:spPr><a:solidFill>'
                      f'<a:srgbClr val="{colour}"/>'
                      f'</a:solidFill></c:spPr></c:marker>')  # fmt: skip
            parts = [sp, marker, labels()]
        else:
            parts = [f'<c:spPr><a:solidFill><a:srgbClr val="{colour}"/></a:solidFill></c:spPr>']
            if len(c["series"]) == 1:
                # One series: each bar takes the next colour, as pptxgenjs colours them.
                parts.append(
                    "".join(
                        f'<c:dPt><c:idx val="{p}"/><c:invertIfNegative val="0"/><c:bubble3D val="0"/>'
                        "<c:spPr><a:solidFill>"
                        f'<a:srgbClr val="{COLOURS[p % len(COLOURS)]}"/></a:solidFill></c:spPr></c:dPt>'
                        for p in range(len(c["categories"]))
                    )
                )
            parts.append(labels())
        for j, xml in enumerate(p for p in parts if p):
            if xml.startswith("<c:dPt>"):
                for k, pt in enumerate(etree.fromstring(f'<root xmlns:c="{_C}" xmlns:a="{_A}">{xml}</root>')):
                    ser.insert(at + j + k, pt)
                at += len(c["categories"]) - 1
            else:
                ser.insert(at + j, el(xml))
    vary = group.find(f"{c_ns}varyColors")
    if vary is None:
        vary = el('<c:varyColors val="0"/>')
        (
            group.find(f"{c_ns}grouping") if group.find(f"{c_ns}grouping") is not None else group.find(f"{c_ns}barDir")
        ).addnext(vary)
    vary.set("val", "1" if kind == "donut" else "0")
    if kind == "line":
        grouping = group.find(f"{c_ns}grouping")
        if grouping is not None:
            group.remove(grouping)
    if kind == "bar":
        for tag in ("gapWidth", "overlap"):
            old = group.find(f"{c_ns}{tag}")
            if old is not None:
                group.remove(old)
        ax_id = group.find(f"{c_ns}axId")
        ax_id.addprevious(el('<c:gapWidth val="150"/>'))
        ax_id.addprevious(el('<c:overlap val="0"/>'))
    if kind == "donut":
        hole = group.find(f"{c_ns}holeSize")
        if hole is None:
            group.append(el('<c:holeSize val="58"/>'))
        else:
            hole.set("val", "58")
    for ax in [e for e in plot if e.tag.endswith("Ax")]:
        for old in ax.findall(f"{c_ns}numFmt") + ax.findall(f"{c_ns}txPr") + ax.findall(f"{c_ns}majorGridlines"):
            ax.remove(old)
        is_value = ax.tag.endswith("valAx")
        ax_pos = ax.find(f"{c_ns}axPos")
        if is_value:
            ax_pos.addnext(el('<c:majorGridlines><c:spPr><a:ln w="9525"><a:solidFill>'
                              '<a:srgbClr val="E8EDF5"/></a:solidFill>'
                              "</a:ln></c:spPr></c:majorGridlines>"))  # fmt: skip
        nf = el(f'<c:numFmt formatCode="{_esc(fmt if is_value else "General")}" sourceLinked="0"/>')
        (ax.find(f"{c_ns}majorGridlines") if is_value else ax_pos).addnext(nf)
        tick = ax.find(f"{c_ns}tickLblPos")
        (tick if tick is not None else nf).addnext(el(txpr(1000)))
        delete = ax.find(f"{c_ns}delete")
        if delete is not None:
            delete.set("val", "0")
    legend = chart.find(f"{c_ns}legend")
    if legend is not None:
        chart.remove(legend)
    if show_legend:
        plot.addnext(
            el(
                f'<c:legend><c:legendPos val="{"r" if kind == "donut" else "b"}"/><c:overlay val="0"/>'
                f"{txpr(1100)}</c:legend>"
            )
        )
