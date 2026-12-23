"""Checks that workspaces are kept apart in the database. It reports; it enforces nothing.

Two checks:

**The statements** (RLS_AUDIT=true; tests, CI and staging, refused in production). Each statement
made for a workspace is run first inside a savepoint against views that hold only that
workspace's rows (app/db/tenancy.ROWS), and undone. Then it runs as it always did, and the two
are compared. A difference is what row-level security would have hidden or refused: a query that
forgot its workspace, or one that reaches across on purpose and has to say so
(tenancy.cross_workspace). It is logged (`tenancy.violation`) and kept in `violations`; the
answer is never changed. Every statement runs twice, so not where people wait for it.

**The data** (`python -m app.db.rls_audit`), on any database, read only: every table has a rule or
a reason not to, and no row refers to another workspace's. Exit code 0 when all is well, 1 when
something was found. Only counts and ids are printed, never contents.
"""

import argparse
import asyncio
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

import structlog
from sqlalchemy import Engine, event, text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.db.tenancy import REFERENCES, ROWS, SHARED, Scope, scope

log = structlog.get_logger(__name__)

_DATA = re.compile(r"^\s*(?:select|with|insert|update|delete)\b", re.I)
_READS = re.compile(r"^\s*(?:select|with)\b", re.I)
_WRITES = re.compile(r"\b(?:insert\s+into|update|delete\s+from)\b", re.I)
_TABLES = re.compile(rf"\b(?:{'|'.join(ROWS)})\b")
CHECK_OPTION = "44000"  # a row written that its writer could not see


@dataclass(frozen=True)
class Violation:
    kind: str  # "read": other workspaces' rows; "write": a row put or changed elsewhere; "unchecked"
    org_id: str
    statement: str
    detail: str


violations: list[Violation] = []
# How many statements were checked, reached across with a reason, or had no workspace.
counts: Counter[str] = Counter()


def _views(cur: Any) -> None:
    cur.execute("select table_name from information_schema.tables where table_schema = 'public'")
    there = {r[0] for r in cur.fetchall()}
    # A temporary view is found before the table it is named after, unless told otherwise.
    cur.execute("set search_path = public, pg_temp")
    for table, rule in ROWS.items():
        if table in there:
            cur.execute(
                f"create temp view {table} as select * from public.{table} where {rule} with local check option"
            )


def install(engine: Engine) -> None:
    """Audits every statement made through this engine."""

    @event.listens_for(engine, "connect")
    def connected(dbapi_connection: Any, _record: Any) -> None:
        cur = dbapi_connection.cursor()
        _views(cur)
        cur.close()
        dbapi_connection.commit()

    @event.listens_for(engine, "before_cursor_execute")
    def before(conn: Any, _cursor: Any, statement: str, parameters: Any, context: Any, executemany: bool) -> None:
        s = scope()
        if context is None or not _DATA.match(statement) or not _TABLES.search(statement):
            return
        if s.across or not s.org_id:
            counts["across" if s.across else "no workspace"] += 1
            return
        counts["checked"] += 1
        given = parameters if executemany else [parameters]
        context.rls_audit = (s, _shadow(conn, s, statement, given))

    @event.listens_for(engine, "after_cursor_execute")
    def after(conn: Any, cursor: Any, statement: str, parameters: Any, context: Any, executemany: bool) -> None:
        audited = getattr(context, "rls_audit", None)
        if audited is None:
            return
        s, shadow = audited
        del context.rls_audit
        rows, count, error = shadow
        if error is not None:
            code, message = error
            _found("write" if code == CHECK_OPTION else "unchecked", s, statement, f"{code}: {message}")
        elif not executemany and _READS.match(statement) and not _WRITES.search(statement):
            real = _bag(cursor._rows)
            if _bag(rows) != real:
                # Another connection may have committed between the two: looked at once more.
                rows, _, error = _shadow(conn, s, statement, [parameters])
                if error is None and _bag(rows) != real:
                    _found("read", s, statement, f"{len(cursor._rows)} rows, {len(rows)} of them this workspace's")
        elif not executemany and count != cursor.rowcount:
            _found("write", s, statement, f"{cursor.rowcount} rows, {count} of them this workspace's")


def _bag(rows: Any) -> Counter[str]:
    return Counter(repr(tuple(r)) for r in rows)


def _shadow(conn: Any, s: Scope, statement: str, given: Any) -> tuple[list[Any], int, tuple[str, str] | None]:
    """The statement against the workspace's own rows, undone: its rows and count, or its error."""
    cur = conn.connection.cursor()
    rows: list[Any] = []
    count = 0
    error = None
    cur.execute("savepoint rls_audit")
    try:
        cur.execute(
            "select set_config('app.org_id', $1, true), set_config('app.user_id', $2, true),"
            " set_config('search_path', 'pg_temp, ' || current_setting('search_path'), true)",
            (s.org_id, s.user_id or ""),
        )
        for parameters in given:
            cur.execute(f"/* rls_audit */ {statement}", parameters)
            rows += cur._rows
            count += max(0, cur.rowcount)
    except Exception as e:  # noqa: BLE001 - told apart after the real statement has run
        error = (str(getattr(e, "sqlstate", None) or getattr(e, "pgcode", None) or "?"), str(e).split("\n")[0][:200])
    finally:
        cur.execute("rollback to savepoint rls_audit")
        cur.execute("release savepoint rls_audit")
        cur.close()
    return rows, count, error


def _found(kind: str, s: Scope, statement: str, detail: str) -> None:
    v = Violation(kind, str(s.org_id), re.sub(r"\s+", " ", statement).strip()[:400], detail)
    violations.append(v)
    del violations[:-1000]  # a long-lived staging process keeps the latest
    log.warning("tenancy.violation", kind=kind, org_id=v.org_id, statement=v.statement, detail=detail)


# ── the data ──


async def audit_data(engine: AsyncEngine) -> list[str]:
    """What is wrong, in words; [] when nothing is."""
    problems: list[str] = []
    async with engine.connect() as c:
        await c.execute(text("set transaction read only"))
        tables = {
            r[0]
            for r in await c.execute(
                text(
                    """select table_name from information_schema.tables
                        where table_schema = current_schema() and table_type = 'BASE TABLE'"""
                )
            )
        }
        for t in sorted(tables - ROWS.keys() - SHARED.keys()):
            problems.append(f"The table {t} has no rule for whose its rows are (app/db/tenancy.py).")
        for what, query in REFERENCES.items():
            found = (await c.execute(text(f"select id::text, count(*) over () from ({query}) q limit 3"))).all()
            if found:
                problems.append(f"{found[0][1]} {what}, for example {', '.join(r[0] for r in found)}.")
    return problems


async def _main(url: str) -> int:
    from app.db.session import build_engine

    engine = build_engine(url)
    try:
        problems = await audit_data(engine)
    finally:
        await engine.dispose()
    for p in problems:
        print(p)
    print(
        f"{len(problems)} problem(s) found." if problems else "Every table has a rule, and nothing crosses workspaces."
    )
    return 1 if problems else 0


if __name__ == "__main__":
    from app.core.config import get_settings

    argparse.ArgumentParser(description="Checks that no row refers to another workspace's. Read only.").parse_args()
    raise SystemExit(asyncio.run(_main(get_settings().database_url)))
