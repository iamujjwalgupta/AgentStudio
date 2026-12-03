"""Reading and writing CSV exactly as the Next.js app does with PapaParse 5.7
(Papa.parse on a string, and Papa.unparse): the same guess at the delimiter and the
line endings, the same handling of quotes, blank lines and repeated headings. Only
the options the app uses are ported. Uploaded files are read through here, so an
agent sees the same rows and columns it saw before."""

import re
from typing import Any

from app.export.js import trim

RECORD_SEP = chr(30)
UNIT_SEP = chr(31)
BOM = "﻿"
BAD_DELIMITERS = ("\r", "\n", '"', BOM)
GUESSES = (",", "\t", "|", ";", RECORD_SEP, UNIT_SEP)


def _is_empty(row: list[str], skip: Any) -> bool:
    if skip == "greedy":
        return trim("".join(row)) == ""
    return len(row) == 1 and len(row[0]) == 0


def _index(s: str, sub: str, start: int) -> int:
    """String.indexOf, which treats a start past the end as the end."""
    return s.find(sub, min(max(start, 0), len(s)))


def _parse_rows(text: str, delim: str, newline: str, preview: int = 0) -> list[list[str]]:
    """Papa's Parser: rows of fields. `preview` stops after that many rows."""
    if not isinstance(delim, str) or not delim or delim in BAD_DELIMITERS:
        delim = ","
    if newline not in ("\n", "\r", "\r\n"):
        newline = "\n"
    quote = '"'
    if not text:
        return []
    data: list[list[str]] = []

    if quote not in text:
        lines = text.split(newline)
        for i, line in enumerate(lines):
            data.append(line.split(delim))
            if preview and i >= preview:
                return data[:preview]
        return data

    n = len(text)
    cursor = 0
    row: list[str] = []
    next_delim = _index(text, delim, cursor)
    next_newline = _index(text, newline, cursor)
    quote_search = _index(text, quote, cursor)

    def unescape(s: str) -> str:
        return s.replace('""', '"')

    def extra_spaces(index: int) -> int:
        if index != -1:
            between = text[quote_search + 1 : index]
            if between and trim(between) == "":
                return len(between)
        return 0

    while True:
        if cursor < n and text[cursor] == quote:
            quote_search = cursor
            cursor += 1
            while True:
                quote_search = _index(text, quote, quote_search + 1)
                if quote_search == -1:
                    # No closing quote: the rest is the field.
                    row.append(text[cursor:])
                    data.append(row)
                    return data
                if quote_search == n - 1:
                    row.append(unescape(text[cursor:quote_search]))
                    data.append(row)
                    return data
                if quote_search + 1 < n and text[quote_search + 1] == quote:
                    quote_search += 1
                    continue
                if next_delim != -1 and next_delim < quote_search + 1:
                    next_delim = _index(text, delim, quote_search + 1)
                if next_newline != -1 and next_newline < quote_search + 1:
                    next_newline = _index(text, newline, quote_search + 1)
                check_up_to = next_delim if next_newline == -1 else min(next_delim, next_newline)
                spaces = extra_spaces(check_up_to)
                if text[quote_search + 1 + spaces : quote_search + 1 + spaces + len(delim)] == delim:
                    row.append(unescape(text[cursor:quote_search]))
                    cursor = quote_search + 1 + spaces + len(delim)
                    at = quote_search + 1 + spaces + len(delim)
                    if not (at < n and text[at] == quote):
                        quote_search = _index(text, quote, cursor)
                    next_delim = _index(text, delim, cursor)
                    next_newline = _index(text, newline, cursor)
                    break
                spaces_nl = extra_spaces(next_newline)
                start = quote_search + 1 + spaces_nl
                if text[start : start + len(newline)] == newline:
                    row.append(unescape(text[cursor:quote_search]))
                    cursor = start + len(newline)
                    data.append(row)
                    row = []
                    next_newline = _index(text, newline, cursor)
                    next_delim = _index(text, delim, cursor)
                    quote_search = _index(text, quote, cursor)
                    if preview and len(data) >= preview:
                        return data
                    break
                # A stray quote inside a quoted field: part of the text.
                quote_search += 1
            continue

        if next_delim != -1 and (next_delim < next_newline or next_newline == -1):
            row.append(text[cursor:next_delim])
            cursor = next_delim + len(delim)
            next_delim = _index(text, delim, cursor)
            continue

        if next_newline != -1:
            row.append(text[cursor:next_newline])
            cursor = next_newline + len(newline)
            data.append(row)
            row = []
            next_newline = _index(text, newline, cursor)
            if preview and len(data) >= preview:
                return data
            continue
        break

    row.append(text[cursor:])
    data.append(row)
    return data


def guess_line_endings(text: str) -> str:
    s = re.sub(r'"[\s\S]*?"', "", text[: 1024 * 1024])
    r = s.split("\r")
    n = s.split("\n")
    n_first = len(n) > 1 and len(n[0]) < len(r[0])
    if len(r) == 1 or n_first:
        return "\n"
    with_n = sum(1 for part in r if part[:1] == "\n")
    return "\r\n" if with_n >= len(r) / 2 else "\r"


def guess_delimiter(text: str, newline: str, skip: Any) -> str | None:
    best: str | None = None
    best_delta: float | None = None
    max_fields = 0.0
    for delim in GUESSES:
        delta = 0
        avg = 0.0
        empty = 0
        prev: int | None = None
        preview = _parse_rows(text, delim, newline, preview=10)
        for row in preview:
            if skip and _is_empty(row, skip):
                empty += 1
                continue
            count = len(row)
            avg += count
            if prev is None:
                prev = count
                continue
            if count > 0:
                delta += abs(count - prev)
                prev = count
        if preview:
            rows = len(preview) - empty
            avg = avg / rows if rows else (float("nan") if avg == 0 else float("inf"))
        if avg > 1.99 and (best_delta is None or delta < best_delta or (delta == best_delta and avg > max_fields)):
            best_delta, best, max_fields = delta, delim, avg
    return best


def parse(text: str, *, header: bool = False, skip_empty_lines: Any = False, delimiter: str = "") -> dict[str, Any]:
    """Papa.parse(text, {header, skipEmptyLines, delimiter}): {data, fields}. With a
    header, rows are dicts by heading (repeated headings renamed "a_1"…, extra fields
    under "__parsed_extra"); without, lists."""
    if text.startswith(BOM):
        text = text[1:]
    newline = guess_line_endings(text)
    delim = delimiter or guess_delimiter(text, newline, skip_empty_lines) or ","
    rows = _parse_rows(text, delim, newline)
    if header and rows:
        rows[0] = _rename_headers(rows[0])
    if skip_empty_lines:
        rows = [r for r in rows if not _is_empty(r, skip_empty_lines)]
    if not header:
        return {"data": rows, "fields": None, "delimiter": delim}
    fields: list[str] = rows[0] if rows else []
    out = []
    for r in rows[1:]:
        obj: dict[str, Any] = {}
        for j, value in enumerate(r):
            if j >= len(fields):
                obj.setdefault("__parsed_extra", []).append(value)
            else:
                obj[fields[j]] = value
        out.append(obj)
    return {"data": out, "fields": fields, "delimiter": delim}


def _rename_headers(result: list[str]) -> list[str]:
    result = list(result)
    counts: dict[str, int] = {}
    used = set(result)
    for i, h in enumerate(result):
        header = h[1:] if h.startswith(BOM) else h
        if not counts.get(header):
            counts[header] = 1
            result[i] = header
        else:
            suffix = counts[header]
            while True:
                new = f"{header}_{suffix}"
                suffix += 1
                if new not in used:
                    break
            used.add(new)
            result[i] = new
            counts[header] += 1
        used.add(header)
    return result


def _safe(v: Any, delimiter: str) -> str:
    if v is None:
        return ""
    s = v if isinstance(v, str) else str(v)
    escaped = s.replace('"', '""')
    needs = (
        any(b in escaped for b in BAD_DELIMITERS)
        or delimiter in escaped
        or '"' in s
        or escaped[:1] == " "
        or escaped[-1:] == " "
    )
    return f'"{escaped}"' if needs else escaped


def unparse(fields: list[str], data: list[list[Any]], newline: str = "\r\n", delimiter: str = ",") -> str:
    """Papa.unparse({fields, data}, {newline}): a heading row, then the rows. With no
    rows at all it writes one empty row, as PapaParse does."""
    if not data:
        data = [[]]
    out = delimiter.join(_safe(f, delimiter) for f in fields) if fields else ""
    if fields and data:
        out += newline
    for i, row in enumerate(data):
        width = len(fields) if fields else len(row)
        # An empty row is written without its delimiters.
        sep = "" if not row else delimiter
        out += sep.join(_safe(row[c] if c < len(row) else None, delimiter) for c in range(width))
        if i < len(data) - 1:
            out += newline
    return out
