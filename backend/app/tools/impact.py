"""What a held database change would do, worked out by the platform before anyone is
asked to approve it.

Phase 0 found people approving payment holds shown only as SQL: one approved hold
named an invoice whose amount merely differed (the skill says to remove it from the
run, not hold it), another a pair the skill says only to review. The reason was in the
statement, but nobody reads a CASE expression in an approval inbox.

`preview_write` runs the statement inside a transaction that is always rolled back,
with RETURNING, and reads the same records' current values from a second connection
(which sees them as committed, unchanged). From that it describes the change in the
terms of the data, never the model's: how many records, which ones, each changed value
before and after, a total of their amounts, and a headline ("Set payment hold on 10
invoices"). A statement that would fail, or change nothing, is refused there and then.

When the approved change runs, `changed_keys` lets it check it changes exactly the
records that were previewed.
"""

import re
from collections.abc import Awaitable, Callable
from decimal import Decimal, InvalidOperation
from typing import Any

import asyncpg

Select = Callable[..., Awaitable[dict[str, Any]]]  # (conn, sql, *args) -> {fields, rows, status}

_NAME = r"(?:\"[^\"]+\"|[\w$]+)"
_TARGET = re.compile(rf"^\s*(update|delete\s+from|insert\s+into)\s+({_NAME}(?:\.{_NAME})?)", re.I)
_AMOUNT = re.compile(r"amount|total|value|price|net|gross", re.I)
_TIMESTAMP = re.compile(r"(_at|_on|_time|updated|modified)$", re.I)
ROW_CAP = 50


class ImpactError(RuntimeError):
    """The change cannot be put to a person: it would fail, or change nothing."""


def target_of(statement: str) -> tuple[str, str]:
    """The kind of change (update, delete, insert) and the table it changes."""
    m = _TARGET.match(statement)
    if not m:
        raise ImpactError("Only an INSERT, UPDATE or DELETE on one table can be previewed.")
    return m.group(1).split()[0].lower(), m.group(2)


def humanize(name: str) -> str:
    return name.replace('"', "").split(".")[-1].replace("_", " ").strip()


def noun(table: str, n: int) -> str:
    """invoices → "invoice" for one record, "invoices" for several."""
    word = humanize(table)
    if n == 1 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


# Which columns tell a person which record it is, most telling first: its number or
# name, who it is for, its amount, its status; dates only when nothing else does.
_RANKS = [
    re.compile(r"number|_no$|^no$|ref|title|name", re.I),
    re.compile(r"vendor|customer|supplier|email|party", re.I),
    re.compile(r"amount|total|value|price", re.I),
    re.compile(r"status", re.I),
    re.compile(r"date", re.I),
]


def _identifying(fields: list[str], limit: int = 4) -> list[str]:
    """At most one column of each kind, in the table's own order."""
    chosen: list[str] = []
    for p in _RANKS:
        f = next((f for f in fields if p.search(f) and f not in chosen), None)
        if f:
            chosen.append(f)
    return [f for f in fields if f in chosen[:limit]]


def _decimal(v: Any) -> Decimal | None:
    if isinstance(v, bool) or v is None:
        return None
    try:
        return Decimal(str(v))
    except InvalidOperation:
        return None


def describe(
    kind: str,
    table: str,
    key: list[str],
    fields: list[str],
    before: dict[Any, dict[str, Any]],
    after: list[dict[str, Any]],
) -> dict[str, Any]:
    """The impact of a change from its rows: `after` as RETURNING gave them, `before` the
    same records' current values by key (empty for an insert, or a table with no key)."""
    n = len(after)
    keyed = [(tuple(r.get(k) for k in key), r) for r in after] if key else [((), r) for r in after]
    if kind == "update" and before:
        changed = [f for f in fields if any(before.get(k, {}).get(f) != r.get(f) for k, r in keyed if k in before)]
    elif kind == "update":
        changed = [f for f in fields if f not in key]
    else:
        changed = []
    identify = [*key, *_identifying([f for f in fields if f not in key and f not in changed])]

    rows = []
    for k, r in keyed[:ROW_CAP]:
        old = before.get(k, {}) if kind == "update" else r
        row: dict[str, Any] = {"fields": {f: (old or r).get(f) for f in identify}}
        if changed:
            row["before"] = {f: old.get(f) for f in changed}
            row["after"] = {f: r.get(f) for f in changed}
        rows.append(row)

    # A total of the records' amounts, as they stand (before the change).
    total = None
    amount = next((f for f in fields if _AMOUNT.search(f) and f not in changed), None)
    if amount:
        values = [_decimal((before.get(k) or r).get(amount)) for k, r in keyed]
        if values and all(v is not None for v in values):
            total = {"column": amount, "value": str(sum((v for v in values if v is not None), Decimal(0)))}

    return {
        "kind": kind,
        "table": table,
        "count": n,
        "key": key,
        # Every record's key (not only the rows shown), for the check when the change runs.
        "keys": [[str(v) for v in k] for k, _ in keyed] if key else [],
        "identify": identify,
        "changes": [
            {
                "column": f,
                "from": sorted({_shown(before.get(k, {}).get(f)) for k, _ in keyed if k in before})[:3],
                "to": sorted({_shown(r.get(f)) for _, r in keyed})[:3],
            }
            for f in changed
        ],
        "rows": rows,
        "truncated": n > ROW_CAP,
        "total": total,
        "summary": summary(kind, table, n, changed, before, keyed),
    }


def _shown(v: Any) -> str:
    if v is True:
        return "Yes"
    if v is False:
        return "No"
    return "—" if v is None or v == "" else str(v)


def summary(
    kind: str, table: str, n: int, changed: list[str], before: dict[Any, dict[str, Any]], keyed: list[tuple[Any, dict]]
) -> str:
    """The change in a line, from the data: "Set payment hold on 10 invoices"."""
    what = f"{n} {noun(table, n)}"
    if kind == "delete":
        return f"Delete {what}"
    if kind == "insert":
        return f"Add {what}"
    for f in changed:
        new = {r.get(f) for _, r in keyed}
        old = {before.get(k, {}).get(f) for k, _ in keyed if k in before}
        if new == {True} and old <= {False, None}:
            return f"Set {humanize(f)} on {what}"
        if new == {False} and old <= {True}:
            return f"Clear {humanize(f)} on {what}"
    shown = [f for f in changed if not _TIMESTAMP.search(f)] or changed
    if not shown:
        return f"Change {what}"
    labels = ", ".join(humanize(f) for f in shown[:2]) + (" and more" if len(shown) > 2 else "")
    return f"Change {labels} on {what}"


async def primary_key(conn: asyncpg.Connection, table: str) -> list[str]:
    rows = await conn.fetch(
        """select a.attname from pg_index i
             join pg_attribute a on a.attrelid = i.indrelid and a.attnum = any(i.indkey)
            where i.indrelid = cast($1 as regclass) and i.indisprimary
            order by array_position(i.indkey, a.attnum)""",
        table,
    )
    return [r["attname"] for r in rows]


def returning(statement: str) -> str:
    return statement if re.search(r"\breturning\b", statement, re.I) else f"{statement} returning *"


async def preview_write(
    tx: asyncpg.Connection, read: asyncpg.Connection, statement: str, select: Select
) -> dict[str, Any]:
    """Runs the change in a transaction that is rolled back, and describes it. `read` is a
    second connection to the same database, for the records' current values."""
    kind, table = target_of(statement)
    try:
        key = await primary_key(read, table)
    except asyncpg.PostgresError as e:
        raise ImpactError(f"This change would fail: {e}") from e
    t = tx.transaction()
    await t.start()
    try:
        await tx.execute("set local statement_timeout = '15s'")
        try:
            done = await select(tx, returning(statement))
        except asyncpg.PostgresError as e:
            raise ImpactError(f"This change would fail: {e}") from e
    finally:
        await t.rollback()
    after = done["rows"]
    if not after:
        raise ImpactError("This change would change no records. Check which records it selects (its WHERE).")
    before: dict[Any, dict[str, Any]] = {}
    if kind == "update" and len(key) == 1:
        k = key[0]
        old = await select(read, f"select * from {table} where {k} = any($1)", [r[k] for r in after])
        before = {(r[k],): r for r in old["rows"]}
    elif kind == "update" and key:
        for r in after:
            cond = " and ".join(f"{c} = ${i + 1}" for i, c in enumerate(key))
            old = await select(read, f"select * from {table} where {cond}", *[r[c] for c in key])
            if old["rows"]:
                before[tuple(r[c] for c in key)] = old["rows"][0]
    return describe(kind, table, key, done["fields"], before, after)


Keys = set[tuple[str, ...]]


def changed_keys(impact: dict[str, Any], rows: list[dict[str, Any]]) -> tuple[Keys, Keys]:
    """The keys the approved preview named, and the keys a run of the change touched."""
    key = impact.get("key") or []
    approved = {tuple(k) for k in impact.get("keys") or []}
    touched = {tuple(str(r.get(k)) for k in key) for r in rows}
    return approved, touched


def same_records(impact: dict[str, Any], rows: list[dict[str, Any]]) -> bool:
    """Whether a run of the change touched exactly the records that were approved: the
    same keys, or (for a table without a key) the same number of records."""
    if not impact.get("key"):
        return len(rows) == impact.get("count")
    approved, touched = changed_keys(impact, rows)
    return approved == touched


__all__ = [
    "ImpactError",
    "changed_keys",
    "describe",
    "humanize",
    "noun",
    "preview_write",
    "returning",
    "same_records",
    "summary",
    "target_of",
]
