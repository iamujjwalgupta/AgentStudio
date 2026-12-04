"""An agent's result as structured content rather than prose: headline numbers, charts,
tables, findings and actions. One shape, rendered four ways — the page in the app, an
Excel workbook, a PDF report and a PowerPoint deck — so every form shows the same
figures. A port of src/lib/deliverable.ts; tests/test_deliverable_vectors.py checks it
against that code on recorded answers.

Numbers are written as the browser's Intl.NumberFormat writes them: Indian grouping for
INR (₹26,20,731.13), international otherwise, rounding half away from zero on the
shortest decimal form of the number. Dates as en-GB in UTC ("07 Oct 2026", "Sept")."""

import math
import re
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from babel.numbers import get_currency_symbol

from app.export.js import UNDEFINED, num_str, slice16, trim
from app.export.js import number as js_number_of
from app.export.js import text as js_text
from app.sandbox.js import len16, rx
from app.sandbox.js import replace as js_replace

TABLE_ROW_CAP = 500
CHART_CATEGORY_CAP = 40
FMTS = ("currency", "number", "integer", "percent", "date", "text")
TONES = ("good", "bad", "warn", "neutral")


def as_fmt(f: Any) -> str | None:
    return f if isinstance(f, str) and f in FMTS else None


def as_tone(t: Any) -> str:
    return t if isinstance(t, str) and t in TONES else "neutral"


def _is_number(v: Any) -> bool:
    """typeof v === "number"."""
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def js_number(v: Any) -> float:
    """Number(v)."""
    return js_number_of(js_text(v)) if isinstance(v, list) else js_number_of(v)


def to_number(v: Any) -> float | int | None:
    if v is None or v is UNDEFINED or v == "":
        return None
    if _is_number(v):
        n: Any = v
    else:
        n = js_number_of(js_replace(r"[,₹$\s]", js_text(v), "", "g"))
    return n if isinstance(n, int) or math.isfinite(n) else None


def humanize(key: Any) -> Any:
    """ "vendor_bank_last_4" → "Vendor bank last 4"."""
    s = trim(js_replace(r"\s+", js_replace(r"[_\-]+", js_text(key), " ", "g"), " ", "g"))
    if not s:
        return key
    return s[0].upper() + s[1:] if not 0xD800 <= ord(s[0]) <= 0xDFFF else s


_DATE_LIKE = r"^\d{4}-\d{2}-\d{2}(T|$)"


def guess_format(key: str, values: list[Any]) -> str:
    """A sensible format for a column from its name and values, when none is given."""
    k = js_replace(r"^_+|_+$", js_replace(r"[^a-z0-9]+", key.lower(), "_", "g"), "", "g")
    sample = [v for v in values if v is not None and v is not UNDEFINED and v != ""][:25]
    numeric = bool(sample) and all(
        _is_number(v) or (isinstance(v, str) and rx(r"^-?\d+(\.\d+)?$").search(trim(v)) is not None) for v in sample
    )
    if rx(r"(^|_)(id|no|number|code|ref|reference)$").search(k) or rx(r"(^|_)(gstin|pan|iban)").search(k):
        return "text"
    if sample and all(isinstance(v, datetime) or (isinstance(v, str) and rx(_DATE_LIKE).search(v)) for v in sample):
        return "date"
    if not numeric:
        return "text"
    if rx(r"(amount|value|total|inr|usd|cost|price|balance|paid|held|outstanding|spend|revenue|tax|gst)").search(k):
        return "currency"
    if rx(r"(percent|pct|rate|ratio|share)").search(k):
        return "percent"
    return "integer" if all(float(js_number(v)).is_integer() for v in sample) else "number"


# ── numbers as Intl.NumberFormat writes them ─────────────────────────────────────────


def _rounded(n: float | int, digits: int) -> Decimal:
    """n rounded half away from zero, on its shortest decimal form (as ECMA-402 does)."""
    d = Decimal(repr(float(n))) if isinstance(n, float) else Decimal(n)
    return d.quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)


def _group(int_digits: str, indian: bool) -> str:
    if len(int_digits) <= 3:
        return int_digits
    head, tail = int_digits[:-3], int_digits[-3:]
    if not indian:
        groups: list[str] = []
        while head:
            groups.insert(0, head[-3:])
            head = head[:-3]
        return ",".join([*groups, tail])
    groups = []
    while head:
        groups.insert(0, head[-2:])
        head = head[:-2]
    return ",".join([*groups, tail])


def _digits(n: float | int, min_frac: int, max_frac: int, indian: bool) -> tuple[bool, str]:
    """Whether the number reads as negative, and its digits."""
    if isinstance(n, float) and math.isinf(n):
        return n < 0, "∞"
    r = _rounded(n, max_frac)
    negative = n < 0 or (n == 0 and math.copysign(1, n) < 0)
    s = format(abs(r), "f")
    whole, _, frac = s.partition(".")
    frac = frac.rstrip("0")
    if len(frac) < min_frac:
        frac = frac.ljust(min_frac, "0")
    body = _group(whole, indian) + (f".{frac}" if frac else "")
    return negative, body


def number_format(n: float | int, locale: str, max_frac: int) -> str:
    """Intl.NumberFormat(locale, { maximumFractionDigits }).format(n)."""
    negative, body = _digits(n, 0, max_frac, locale == "en-IN")
    return f"-{body}" if negative else body


def currency_format(n: float | int, locale: str, currency: str) -> str:
    """Intl.NumberFormat(locale, { style: "currency", currency, 2 decimals }).format(n)."""
    negative, body = _digits(n, 2, 2, locale == "en-IN")
    symbol = get_currency_symbol(currency, locale.replace("-", "_"))
    # ICU puts a space between a symbol made of letters and the digits.
    out = f"{symbol}\xa0{body}" if symbol[-1:].isalpha() else f"{symbol}{body}"
    return f"-{out}" if negative else out


_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sept", "Oct", "Nov", "Dec"]
_LONG_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
                "November", "December"]  # fmt: skip


MS_PER_DAY = 86_400_000
_MAX_MS = 8.64e15  # the most a JavaScript Date can hold either side of 1970


def days_from_civil(y: int, m: int, d: int) -> int:
    """Days since 1970-01-01 for a proleptic Gregorian date, any year (H. Hinnant)."""
    y -= m <= 2
    era = (y if y >= 0 else y - 399) // 400
    yoe = y - era * 400
    doy = (153 * (m + (-3 if m > 2 else 9)) + 2) // 5 + d - 1
    doe = yoe * 365 + yoe // 4 - yoe // 100 + doy
    return era * 146097 + doe - 719468


def civil_from_days(z: int) -> tuple[int, int, int]:
    z += 719468
    era = (z if z >= 0 else z - 146096) // 146097
    doe = z - era * 146097
    yoe = (doe - doe // 1460 + doe // 36524 - doe // 146096) // 365
    y = yoe + era * 400
    doy = doe - (365 * yoe + yoe // 4 - yoe // 100)
    mp = (5 * doy + 2) // 153
    d = doy - (153 * mp + 2) // 5 + 1
    m = mp + (3 if mp < 10 else -9)
    return y + (m <= 2), m, d


def _ms(y: int, mo: int, d: int, h: int = 0, mi: int = 0, s: int = 0, ms: float = 0) -> float | None:
    """A UTC time as a JavaScript Date holds it. A day past the month's end rolls into
    the next month ("2026-02-30" is 2 March), as V8 makes it."""
    if not 1 <= mo <= 12 or not 1 <= d <= 31:
        return None
    t = (days_from_civil(y, mo, 1) + d - 1) * MS_PER_DAY + ((h * 60 + mi) * 60 + s) * 1000 + ms
    return t if abs(t) <= _MAX_MS else None


def parse_date(v: Any) -> float | None:
    """new Date(String(v)).getTime(), or None for an invalid date: ISO dates and times
    (UTC when no offset is given, as on the server) and V8's other common forms."""
    s = trim(js_text(v))
    m = re.fullmatch(r"([+-]\d{6}|\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return _ms(int(m[1]), int(m[2]), int(m[3]))
    m = re.fullmatch(
        r"([+-]\d{6}|\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{1,9}))?)?(Z|[+-]\d{2}:\d{2})?", s
    )
    if m:
        if int(m[4]) > 24 or int(m[5]) > 59 or int(m[6] or 0) > 59:
            return None
        t = _ms(
            int(m[1]), int(m[2]), int(m[3]), int(m[4]), int(m[5]), int(m[6] or 0), int((m[7] or "0")[:3].ljust(3, "0"))
        )
        if t is not None and m[8] and m[8] != "Z":
            sign = 1 if m[8][0] == "+" else -1
            t -= sign * (int(m[8][1:3]) * 60 + int(m[8][4:6])) * 60_000
        return t
    m = re.fullmatch(r"([A-Za-z]{3,9})\.? (\d{1,2}),? (\d{4})", s)
    if m:
        month = next((i for i, x in enumerate(_LONG_MONTHS) if x.lower().startswith(m[1].lower()[:3])), None)
        return _ms(int(m[3]), month + 1, int(m[2])) if month is not None else None
    return _legacy_numbers(s)


def _legacy_numbers(s: str) -> float | None:
    """V8's fallback for dates written as up to three numbers ("7/10/2026", "2.5",
    "1234.5", "42"): symbols around them are ignored; missing parts are 1. When the
    first number cannot be a day it is the year (Y-M-D), otherwise M-D-Y. Years 0-49
    are 2000s, 50-99 1900s."""
    m = re.fullmatch(r"[^\w\s]*(\d+)(?:[./\- ](\d+))?(?:[./\- ](\d+))?", s)
    if not m:
        return None
    comp = [int(x) if x is not None else 1 for x in m.groups()]
    if not 1 <= comp[0] <= 31:
        year, month, day = comp
    else:
        month, day, year = comp
    if 0 <= year <= 49:
        year += 2000
    elif 50 <= year <= 99:
        year += 1900
    if year > 300_000:
        return None
    return _ms(year, month, day)


def utc_parts(ms: float) -> tuple[int, int, int, int, int, int]:
    """Year, month, day, hour, minute, second of a JavaScript time, in UTC."""
    days, rest = divmod(int(math.floor(ms)), MS_PER_DAY)
    y, mo, d = civil_from_days(days)
    return y, mo, d, rest // 3_600_000, rest // 60_000 % 60, rest // 1000 % 60


def format_value(v: Any, fmt: str | None, currency: str = "INR") -> str:
    """How a value reads in a result: on the page, in the PDF and on the slides."""
    if v is None or v is UNDEFINED or v == "":
        return "—"
    locale = "en-IN" if currency == "INR" else "en-US"
    if fmt in ("currency", "number", "integer", "percent"):
        n = to_number(v)
        if n is None:
            return js_text(v)
        if fmt == "currency":
            return currency_format(n, locale, currency)
        if fmt == "number":
            return number_format(n, locale, 2)
        if fmt == "integer":
            return number_format(n, locale, 0)
        # A ratio (0.42) and a percentage (42) are both common; values within ±1 read as ratios.
        pct = n * 100 if abs(n) <= 1 else n
        return f"{number_format(pct, locale, 1)}%"
    if fmt == "date":
        t = parse_date(v)
        if t is None:
            return js_text(v)
        y, mo, d, *_ = utc_parts(t)
        return f"{d:02d} {_MONTHS[mo - 1]} {y}"
    if isinstance(v, datetime):
        return v.astimezone(UTC).strftime("%Y-%m-%d")
    return js_text(v)


def _to_fixed(a: float, digits: int) -> str:
    """a.toFixed(digits) for a ≥ 0: the exact value, ties rounding up."""
    return format(Decimal(a).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP), "f")


def format_compact(v: float, fmt: str | None, currency: str = "INR") -> str:
    """Compact form for chart axes and labels: ₹26.2L, ₹4.6Cr, 1.2K."""
    if not math.isfinite(v):
        return ""
    sign = "-" if v < 0 else ""
    a = abs(v)
    sym = ({"INR": "₹", "USD": "$"}.get(currency, "")) if fmt == "currency" else ""
    if fmt == "percent":
        return format_value(v, "percent", currency)
    if currency == "INR" and fmt == "currency":
        if a >= 1e7:
            s = f"{_to_fixed(a / 1e7, 0 if a >= 1e8 else 1)}Cr"
        elif a >= 1e5:
            s = f"{_to_fixed(a / 1e5, 0 if a >= 1e6 else 1)}L"
        elif a >= 1e3:
            s = f"{_to_fixed(a / 1e3, 0)}K"
        else:
            s = _to_fixed(a, 0)
    elif a >= 1e9:
        s = f"{_to_fixed(a / 1e9, 1)}B"
    elif a >= 1e6:
        s = f"{_to_fixed(a / 1e6, 1)}M"
    elif a >= 1e3:
        s = f"{_to_fixed(a / 1e3, 1)}K"
    else:
        s = num_str(round_js(a * 100) / 100)
    return f"{sign}{sym}{js_replace(r'\.0(?=[A-Za-z]|$)', s, '')}"


def round_js(x: float) -> float:
    """Math.round: halves round up."""
    return math.floor(x + 0.5)


# ── tidying stored or model-supplied content ────────────────────────────────────────


def _str(v: Any, max_len: int = 400) -> str:
    return trim(slice16("" if v is None or v is UNDEFINED else js_text(v), max_len))


def _get(obj: Any, key: Any) -> Any:
    """obj?.[key] for the values JSON holds."""
    if isinstance(obj, dict):
        return obj.get(key, UNDEFINED) if isinstance(key, str) else obj.get(str(key), UNDEFINED)
    if isinstance(obj, list):
        if isinstance(key, int):
            return obj[key] if 0 <= key < len(obj) else UNDEFINED
        if isinstance(key, str) and key.isdigit() and str(int(key)) == key:
            i = int(key)
            return obj[i] if i < len(obj) else UNDEFINED
        return UNDEFINED
    if isinstance(obj, str) and isinstance(key, int):
        units = obj.encode("utf-16-le", "surrogatepass")
        return units[key * 2 : key * 2 + 2].decode("utf-16-le", "surrogatepass") if key < len(units) // 2 else UNDEFINED
    return UNDEFINED


def _truthy(v: Any) -> bool:
    from app.export.js import truthy

    return truthy(v)


def js_keys(obj: Any) -> list[str]:
    """Object.keys: array indices first, in order, then the rest as inserted."""
    if isinstance(obj, list):
        return [str(i) for i in range(len(obj))]
    if not isinstance(obj, dict):
        return []
    index = [k for k in obj if k.isdigit() and str(int(k)) == k and int(k) < 2**32 - 1]
    return sorted(index, key=int) + [k for k in obj if k not in index]


def _with(base: dict[str, Any], **optional: Any) -> dict[str, Any]:
    return {**base, **{k: v for k, v in optional.items() if v is not None}}


def normalize(raw: Any, now: datetime | None = None) -> dict[str, Any]:
    """Brings stored or model-supplied content into the shape above: drops empty or
    malformed parts, caps sizes, fills formats. Never fails on odd input."""
    r = raw if isinstance(raw, (dict, list)) else {}

    def arr(key: str) -> list[Any]:
        v = _get(r, key)
        return v if isinstance(v, list) else []

    kpis = []
    for k in [k for k in arr("kpis") if _truthy(k) and _str(_get(k, "label"))][:8]:
        value = _get(k, "value")
        kpis.append(
            _with(
                {
                    "label": _str(_get(k, "label"), 80),
                    "value": None
                    if value is UNDEFINED or value is None
                    else value
                    if _is_number(value)
                    else _str(value, 80),
                    "format": as_fmt(_get(k, "format")) or ("number" if _is_number(value) else "text"),
                    "tone": as_tone(_get(k, "tone")),
                },
                note=_str(_get(k, "note"), 160) if _str(_get(k, "note")) else None,
            )
        )

    charts = []
    for c in [
        c for c in arr("charts")
        if _truthy(c) and isinstance(_get(c, "categories"), list)
        and isinstance(_get(c, "series"), list) and _get(c, "series")
    ][:6]:  # fmt: skip
        categories = [_str(x, 60) for x in _get(c, "categories")[:CHART_CATEGORY_CAP]]
        series = []
        for s in _get(c, "series")[:5]:
            values = _get(s, "values")
            nums = []
            for i in range(len(categories)):
                n = to_number(_get(values, i))
                nums.append(0 if n is None else n)
            series.append({"name": _str(_get(s, "name"), 60) or "Value", "values": nums})
        kind = _get(c, "kind")
        charts.append(
            _with(
                {
                    "title": _str(_get(c, "title"), 120) or "Chart",
                    "kind": kind if kind in ("bar", "line", "donut") else "bar",
                    "categories": categories,
                    "series": series,
                    "format": as_fmt(_get(c, "format")) or "number",
                },
                note=_str(_get(c, "note"), 200) if _str(_get(c, "note")) else None,
            )
        )

    tables = []
    for t in [t for t in arr("tables") if _truthy(t) and isinstance(_get(t, "rows"), list)][:8]:
        all_rows = _get(t, "rows")
        rows = [row if _truthy(row) and isinstance(row, (dict, list)) else {} for row in all_rows[:TABLE_ROW_CAP]]
        cols = _get(t, "columns")

        def key_of(c: Any) -> str:
            k = _get(c, "key")
            return _str(c if k is UNDEFINED or k is None else k, 80)

        if isinstance(cols, list) and cols:
            keys = [k for k in (key_of(c) for c in cols) if k]
        else:
            seen: dict[str, None] = {}
            for row in rows:
                for k in js_keys(row):
                    seen.setdefault(k, None)
            keys = list(seen)
        given = {key_of(c): c for c in (cols if isinstance(cols, list) else [])}
        columns = []
        for key in keys[:16]:
            c = given.get(key)
            c = c if _truthy(c) else {}
            columns.append(
                {
                    "key": key,
                    "label": _str(_get(c, "label"), 80) or humanize(key),
                    "format": as_fmt(_get(c, "format")) or guess_format(key, [_get(row, key) for row in rows]),
                }
            )
        truncated_n = js_number(_get(t, "truncated"))
        truncated = (
            js_number_out(truncated_n) if truncated_n > 0 else len(all_rows) if len(all_rows) > TABLE_ROW_CAP else None
        )
        tables.append(
            _with(
                {"title": _str(_get(t, "title"), 120) or "Table", "columns": columns, "rows": rows},
                note=_str(_get(t, "note"), 300) if _str(_get(t, "note")) else None,
                truncated=truncated,
            )
        )

    def text_of(a: Any) -> Any:
        v = _get(a, "text")
        return a if v is UNDEFINED or v is None else v

    currency = _str(_get(r, "currency"))
    generated = _str(_get(r, "generatedAt"), 40)
    if not generated:
        d = now or datetime.now(UTC)
        generated = d.strftime("%Y-%m-%dT%H:%M:%S.") + f"{d.microsecond // 1000:03d}Z"
    return (
        _with(
            {"title": _str(_get(r, "title"), 140) or "Result"},
            subtitle=_str(_get(r, "subtitle"), 200) if _str(_get(r, "subtitle")) else None,
            summary=_str(_get(r, "summary"), 1500) if _str(_get(r, "summary")) else None,
        )
        | {
            "currency": currency if rx(r"^[A-Z]{3}$").search(currency) else "INR",
            "kpis": kpis,
            "charts": charts,
            "tables": tables,
            "findings": [
                _with(
                    {"tone": as_tone(_get(f, "tone")), "title": _str(_get(f, "title"), 200)},
                    detail=_str(_get(f, "detail"), 600) if _str(_get(f, "detail")) else None,
                )
                for f in arr("findings")
                if _truthy(f) and _str(_get(f, "title"))
            ][:12],
            "actions": [
                _with(
                    {"text": _str(text_of(a), 300)},
                    owner=_str(_get(a, "owner"), 80) if _str(_get(a, "owner")) else None,
                )
                for a in arr("actions")
                if _truthy(a) and _str(text_of(a))
            ][:12],
            "sources": [s for s in (_str(s, 120) for s in arr("sources")) if s][:6],
            "generatedAt": generated,
        }
        | (
            # How it is shown first: a summary card (the default) or the full dashboard (when
            # the agent's output is a dashboard, or the user asked for one). Absent on results
            # made before, which keep showing as dashboards.
            {"view": _get(r, "view")} if _get(r, "view") in ("summary", "dashboard") else {}
        )
    )


def js_number_out(n: float) -> int | float:
    return int(n) if n.is_integer() and abs(n) < 1e21 else n


def file_base(d: dict[str, Any]) -> str:
    """A safe file name from the title: "AP payment run check — 7 Oct" → "AP-payment-run-check-7-Oct"."""
    title = d.get("title") or "result"
    s = js_replace(r"\s+", trim(js_replace(r"[^\w\- ]+", title, " ", "g")), "-", "g")
    return slice16(s, 80) or "result"


__all__ = [
    "CHART_CATEGORY_CAP",
    "TABLE_ROW_CAP",
    "as_fmt",
    "as_tone",
    "file_base",
    "format_compact",
    "format_value",
    "guess_format",
    "humanize",
    "js_keys",
    "len16",
    "normalize",
    "parse_date",
    "to_number",
]
