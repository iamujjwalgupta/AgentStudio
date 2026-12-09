"""Figures a run may state: only those its own data produced.

An agent that can query data (a database, or files it is given) must not type figures
in. Every amount, percentage or large number in what it shows (the dashboard, a report
it writes, its final answer) has to be one that a query, a document it read or another
tool returned in this run, as written or rounded (₹4,55,73,702.91 may be shown as
₹4.56 crore). Phase 0 found an agent reporting a total ₹1.28 crore away from the file's
own, typed into the dashboard and copied into its report and answer.

`untraced(text, known)` lists the figures in a text that the run's data does not
support. What counts as a figure, so that ordinary words and identifiers are left alone:
- a number with a currency (₹, Rs, INR, $, €, £) or a unit (lakh, crore, k, m, bn, %);
- a number with thousands separators or decimals (1,25,000 or 966191.80);
- a bare number of five digits or more (an amount typed without separators).
Numbers inside identifiers, dates and times (PR-20261007-01, 2026-10-07, 16:45) and
small bare counts (row 13, 145 lines) are not figures here; counts are checked against
the run's records by the consistency checks instead.
"""

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from app.export.prompt import normalise_inputs

_CURRENCY = r"(?:₹|rs\.?|inr|usd|us\$|\$|€|eur|£|gbp)"
_UNIT = r"(?:lakhs?|lacs?|crores?|cr|bn|billion|mn|million|k|m|%)"
_FIGURE = re.compile(
    rf"(?<![\w./\-:])(?P<cur>{_CURRENCY}\s?)?[-−]?"
    r"(?P<num>\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    rf"(?:\s?(?P<unit>{_UNIT}))?(?![\w/\-:]|\.\d|,\d)",
    re.IGNORECASE,
)
# Every number in data, as data writes it: JSON numbers, 1,25,000.50, 957191.80. Only
# numbers that stand on their own: a hex id's "3e5" or "a300000b" is not a figure the
# data gave (read as 300000, it once let an invented ₹3,00,000.00 through). Exponent
# notation is not read: databases and JSON write amounts in full.
_ANY_NUMBER = re.compile(r"(?<![A-Za-z0-9_.])\d+(?:,\d+)*(?:\.\d+)?(?![A-Za-z0-9_])")
_SCALE = {
    "lakh": Decimal(10) ** 5, "lakhs": Decimal(10) ** 5, "lac": Decimal(10) ** 5, "lacs": Decimal(10) ** 5,
    "crore": Decimal(10) ** 7, "crores": Decimal(10) ** 7, "cr": Decimal(10) ** 7,
    "k": Decimal(10) ** 3, "m": Decimal(10) ** 6, "mn": Decimal(10) ** 6, "million": Decimal(10) ** 6,
    "bn": Decimal(10) ** 9, "billion": Decimal(10) ** 9,
}  # fmt: skip
# Tools whose output is data the run retrieved (or computed from it). A file the agent
# wrote is not: what it typed into it must not vouch for itself.
NOT_DATA = frozenset({"write_file"})


@dataclass(frozen=True)
class Figure:
    raw: str
    value: Decimal
    decimals: int
    scale: Decimal
    percent: bool
    # "Cr" after an amount is crore (₹4.56 Cr) or, in a ledger, credit (6,24,750.00 Cr,
    # beside Dr): the figure may be read either way.
    or_plain: bool = False


def _decimal(s: str) -> Decimal | None:
    try:
        return abs(Decimal(s.replace(",", "")))
    except InvalidOperation:
        return None


def figures_in(text: str) -> list[Figure]:
    """The figures stated in a text (see the module's description of what counts)."""
    out: list[Figure] = []
    for m in _FIGURE.finditer(text or ""):
        num, cur, unit = m.group("num"), m.group("cur"), (m.group("unit") or "").lower()
        digits = num.replace(",", "").split(".")[0]
        if not (cur or unit or "," in num or "." in num or len(digits) >= 5):
            continue
        value = _decimal(num)
        if value is None:
            continue
        out.append(
            Figure(
                raw=m.group(0).strip(),
                value=value,
                decimals=len(num.split(".")[1]) if "." in num else 0,
                scale=_SCALE.get(unit, Decimal(1)),
                percent=unit == "%",
                or_plain=unit == "cr",
            )
        )
    return out


def _round(v: Decimal, decimals: int) -> Decimal:
    return v.quantize(Decimal(1).scaleb(-decimals), rounding=ROUND_HALF_UP)


@dataclass
class Known:
    """The numbers a run's data produced, and the figures they support."""

    values: set[Decimal] = field(default_factory=set)
    _cache: dict[tuple[Decimal, int, bool], set[Decimal]] = field(default_factory=dict)

    def add_text(self, text: str) -> None:
        for m in _ANY_NUMBER.finditer(text or ""):
            v = _decimal(m.group(0))
            if v is not None:
                self.values.add(v)
                self._cache.clear()

    def add(self, data: Any) -> None:
        """Every number in a value: a tool's output, a query's rows, a document's text."""
        self.add_text(data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, default=str))

    def supports(self, f: Figure) -> bool:
        if f.or_plain and self.supports(Figure(f.raw, f.value, f.decimals, Decimal(1), False)):
            return True
        key = (f.scale, f.decimals, f.percent)
        if key not in self._cache:
            shown: set[Decimal] = set()
            for k in self.values:
                shown.add(_round(k / f.scale, f.decimals))
                if f.percent:  # a ratio (0.083) shown as a percentage (8.3%)
                    shown.add(_round(k * 100, f.decimals))
            self._cache[key] = shown
        return f.value in self._cache[key]


def untraced(text: str, known: Known) -> list[str]:
    """The figures in a text that the run's data does not support, each once, in order."""
    seen: dict[str, None] = {}
    for f in figures_in(text):
        if not known.supports(f):
            seen.setdefault(f.raw, None)
    return list(seen)


_SQL_STRING = re.compile(r"'(?:[^']|'')*'")
_SQL_NUMBER = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)(?![\w.])")


def sql_constants(sql: str) -> set[Decimal]:
    """Figure-like numbers written into a query (decimals, or five digits or more),
    outside quoted strings."""
    out: set[Decimal] = set()
    for m in _SQL_NUMBER.finditer(_SQL_STRING.sub("''", sql or "")):
        num = m.group(1)
        if "." in num or len(num) >= 5:
            out.add(Decimal(num))
    return out


def typed_in_query(sql: str, result: Any, known: Known) -> list[str]:
    """Figures a query returns only because they are written into it as constants
    (select 'Proposed', 58373832.41 union all …): typed figures in a query's clothing.
    A constant the run's earlier data supports (a total read before) is not typed."""
    consts = sql_constants(sql)
    if not consts:
        return []
    returned = Known()
    returned.add(result)
    out = []
    for c in sorted(consts):
        decimals = -c.as_tuple().exponent if c.as_tuple().exponent < 0 else 0  # type: ignore[operator]
        f = Figure(raw=str(c), value=c, decimals=int(decimals), scale=Decimal(1), percent=False)
        if c in returned.values and not known.supports(f):
            out.append(str(c))
    return out


def untraced_in(texts: Iterable[str], known: Known) -> list[str]:
    seen: dict[str, None] = {}
    for t in texts:
        for raw in untraced(t, known):
            seen.setdefault(raw, None)
    return list(seen)


def queries_data(spec: dict[str, Any]) -> bool:
    """Whether the agent can query data: it is granted database queries, or it takes
    files (the runtime then gives it a file query tool). Such an agent's figures must
    come from its queries."""
    granted = {t.get("id") for t in spec.get("tools") or [] if isinstance(t, dict)}
    takes_file = any(i["type"] == "file" for i in normalise_inputs(spec.get("inputs")))
    return "sql_query" in granted or takes_file


async def run_known(deps: Any, run_id: str | None) -> Known:
    """What this run's data has produced so far: every tool result that did not fail,
    the run's opening message (the user's own figures, and earlier turns of a
    conversation, which were checked when they were made) and its input values."""
    known = Known()
    if not run_id:
        return known
    run = await deps.one("select input, inputs from runs where id = cast(:r as uuid)", r=run_id)
    if run:
        known.add_text(run["input"] or "")
        known.add(run["inputs"] or {})
    for s in await deps.q(
        """select tool, output from run_steps
            where run_id = cast(:r as uuid) and kind = 'tool' and coalesce(status, '') <> 'error'""",
        r=run_id,
    ):
        if s["tool"] not in NOT_DATA and s["output"] is not None:
            known.add(s["output"])
    return known


def refusal(untraced_figures: list[str], where: str) -> str:
    """What the agent is told when figures it stated do not come from its data."""
    shown = ", ".join(untraced_figures[:12]) + (" …" if len(untraced_figures) > 12 else "")
    return (
        f"{where} states figures that no query or document in this run returned: {shown}. Figures must come from "
        "the data, never be typed in or worked out by hand. Get each one with a query (for example a total with "
        "select sum(...)) and use the result as it is, or leave it out."
    )


__all__ = [
    "Figure",
    "Known",
    "figures_in",
    "queries_data",
    "refusal",
    "run_known",
    "sql_constants",
    "typed_in_query",
    "untraced",
    "untraced_in",
]
