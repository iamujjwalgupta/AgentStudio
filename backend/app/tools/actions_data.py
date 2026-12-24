"""Actions over data: sql_query, sql_execute, read_document, query_files, write_file
and present_result, as src/lib/tools.ts carries them out.

A granted Postgres database is queried on its own connection; values come back as
node-postgres gives them to JSON (big integers and exact numbers as their digits,
dates and times as ISO strings in UTC), so an agent reads the same figures it read
before.
"""

import asyncio
import contextlib
import json
import math
import re
import time
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import asyncpg

from app.deliverables.model import CHART_CATEGORY_CAP, TABLE_ROW_CAP, format_value, guess_format, humanize, normalize
from app.engine.actions import OutcomeUnknown, retry_since
from app.engine.context import ToolContext, message_of
from app.engine.figures import refusal, run_known, typed_in_query, untraced, untraced_in
from app.evals import session as evals
from app.export.js import UNDEFINED, num_str, number, stringify, text, trim, truthy
from app.sandbox.js import js_number, len16
from app.security.crypto import decrypt
from app.tools import file_sql, impact, sql_safety
from app.tools.call_class import marks_changes
from app.tools.file_sql import clean_select, open_file_session, run_files, save_view, saved_views
from app.tools.file_tables import describe_tables, is_total_row, read_table_file, sql_names
from app.tools.papa import parse as papa_parse
from app.tools.papa import unparse
from app.tools.registry import action, preflight
from app.tools.run_documents import find_document, not_given, run_documents, written_by_call

# ── connections ──────────────────────────────────────────────────────────────────


def conn_of(ctx: ToolContext, kind: str, wanted: Any = None) -> dict[str, Any]:
    """The granted connection an action means. Models name connections loosely, and
    the schemas promise the name is optional with only one granted, so: the only one
    of its kind wins; otherwise id, exact name, name in any case, then a name that
    uniquely contains it."""
    found = [c for c in ctx.connections.values() if c["kind"] == kind]
    if not found:
        raise RuntimeError(
            f"No {kind} connection is available to this agent. Add one under Connections and grant it to the agent."
        )
    if len(found) == 1 or not truthy(wanted):
        return found[0]
    want = trim(text(wanted)).lower()
    match = (
        next((c for c in found if c["id"] == wanted or c["name"] == wanted), None)
        or next((c for c in found if c["name"].lower() == want), None)
        or (lambda p: p[0] if len(p) == 1 else None)([c for c in found if want in c["name"].lower()])
    )
    if match is None:
        names = ", ".join(f'"{c["name"]}"' for c in found)
        raise RuntimeError(
            f'No {kind} connection called "{text(wanted)}" is granted to this agent. Use one of: {names}.'
        )
    return match


def secret_of(ctx: ToolContext, c: dict[str, Any]) -> str:
    return decrypt(c["secret_enc"], ctx.deps.secret) if c.get("secret_enc") else ""


def config_of(c: dict[str, Any]) -> dict[str, Any]:
    cfg = c.get("config")
    return cfg if isinstance(cfg, dict) else {}


def clip(s: str, n: int = 12000) -> str:
    from app.tools.actions_basic import clip as basic_clip

    return basic_clip(s, n)


def slice16_range(s: str, start: int, end: int) -> str:
    """s.slice(start, end), counted in UTF-16 code units."""
    if len16(s) == len(s):
        return s[start:end]
    units = s.encode("utf-16-le")
    return units[2 * start : 2 * end].decode("utf-16-le", errors="surrogatepass")


# ── Postgres values as node-postgres gives them ──────────────────────────────────

# Read as the server writes them, as node-postgres keeps them: exact numbers and the
# types it has no parser for.
TEXT_TYPES = (
    "numeric", "money", "time", "timetz", "interval", "inet", "cidr", "macaddr", "macaddr8", "bit", "varbit",
    "xml", "tsvector", "tsquery", "point", "line", "lseg", "box", "path", "polygon", "circle", "pg_lsn",
)  # fmt: skip


async def _connect(dsn: str, seconds: float) -> asyncpg.Connection:
    conn = await asyncpg.connect(dsn, timeout=seconds)
    for name in TEXT_TYPES:
        with contextlib.suppress(ValueError, asyncpg.PostgresError):
            await conn.set_type_codec(name, schema="pg_catalog", encoder=str, decoder=str, format="text")
    for name in ("json", "jsonb"):
        await conn.set_type_codec(name, schema="pg_catalog", encoder=json.dumps, decoder=json.loads, format="text")
    return conn


def _iso(dt: datetime) -> str:
    """Date.prototype.toISOString: UTC, to the millisecond."""
    if dt.tzinfo is not None:
        dt = dt.astimezone(UTC)
    return f"{dt.year:04d}-{dt.month:02d}-{dt.day:02d}T{dt.hour:02d}:{dt.minute:02d}:{dt.second:02d}.{dt.microsecond // 1000:03d}Z"  # noqa: E501


def pg_value(v: Any, type_name: str) -> Any:
    """A value as node-postgres hands it to JSON. Dates without a zone read as the
    server's local time, which is UTC where the app runs."""
    if v is None:
        return None
    if isinstance(v, list):
        return [pg_value(x, type_name.lstrip("_")) for x in v]
    if type_name in ("int8", "_int8"):
        return str(v)
    if isinstance(v, datetime):
        return _iso(v)
    if isinstance(v, date):
        return f"{v.year:04d}-{v.month:02d}-{v.day:02d}T00:00:00.000Z"
    if isinstance(v, UUID):
        return str(v)
    if isinstance(v, (bytes, bytearray, memoryview)):
        return {"type": "Buffer", "data": list(bytes(v))}
    if isinstance(v, float) and not math.isfinite(v):
        return None
    if isinstance(v, asyncpg.Record):
        return text(tuple(v))
    return v


async def pg_select(conn: asyncpg.Connection, sql: str, *args: Any) -> dict[str, Any]:
    stmt = await conn.prepare(sql)
    attrs = stmt.get_attributes()
    records = await stmt.fetch(*args)
    fields = [a.name for a in attrs]
    rows = [{a.name: pg_value(r[i], a.type.name) for i, a in enumerate(attrs)} for r in records]
    return {"fields": fields, "rows": rows, "status": stmt.get_statusmsg()}


# ── uploaded tables ──────────────────────────────────────────────────────────────


async def _documents(ctx: ToolContext) -> list[dict[str, Any]]:
    """The documents this run may open (app/tools/run_documents.py), newest first."""
    return await run_documents(ctx)


def _find(docs: list[dict[str, Any]], name: Any) -> dict[str, Any] | None:
    return find_document(docs, name)


async def uploaded_table(ctx: ToolContext, name: Any) -> dict[str, Any]:
    """A CSV or Excel file given to this run, parsed. Rows are numbered from 1 in file
    order, the same numbering the document reader uses."""
    docs = await _documents(ctx)
    doc = _find(docs, name)
    if doc is None:
        raise RuntimeError(not_given(name, docs))
    ext = Path(doc["name"]).suffix.lower()
    if ext not in (".csv", ".tsv", ".xlsx"):
        raise RuntimeError(f'"{doc["name"]}" is not a CSV or Excel (.xlsx) file.')
    path = ctx.deps.settings.stored_path(doc["path"])
    if ext == ".xlsx":
        t = await asyncio.to_thread(read_table_file, path, doc["name"], "upload")
        cols = [c["header"] for c in t.columns]
        rows = [{h: ("" if r[j] is None else r[j]) for j, h in enumerate(cols)} for r in t.rows]
    else:
        raw = await asyncio.to_thread(path.read_bytes)
        parsed = papa_parse(trim(raw.decode("utf-8", errors="replace")), header=True, skip_empty_lines=True)
        cols = [c for c in parsed["fields"] or [] if c]
        rows = parsed["data"]
    # The file's own total line is not a row: summed with the rows it doubles every
    # total, and copied into a corrected file it would state the old total.
    totals: list[dict[str, Any]] = []
    while len(rows) > 2 and is_total_row(
        [text(rows[-1].get(c) or "") for c in cols], [[text(r.get(c) or "") for c in cols] for r in rows[:-1]]
    ):
        totals.insert(0, rows[-1])
        rows = rows[:-1]
    return {
        "name": doc["name"],
        "cols": cols,
        "sqlCols": sql_names(cols, ["row_no"]),
        "rows": rows,
        "totalLines": [" | ".join(text(r.get(c)) for c in cols if r.get(c)) for r in totals],
    }


async def load_upload(conn: asyncpg.Connection, t: dict[str, Any]) -> None:
    quoted = [f'"{c}"' for c in t["sqlCols"]]
    await conn.execute(f"create temp table upload (row_no integer, {', '.join(f'{c} text' for c in quoted)})")
    width = len(t["cols"]) + 1
    for start in range(0, len(t["rows"]), 200):
        batch = t["rows"][start : start + 200]
        values: list[Any] = []
        tuples = []
        for k, row in enumerate(batch):
            values += [start + k + 1, *(text(row.get(c) if row.get(c) is not None else "") for c in t["cols"])]
            tuples.append("(" + ", ".join(f"${k * width + j + 1}" for j in range(width)) + ")")
        await conn.execute(f"insert into upload (row_no, {', '.join(quoted)}) values {', '.join(tuples)}", *values)


SELECT_ONLY = "Only a single read-only SELECT (or WITH … SELECT) statement is permitted."


def _select_only(sql: Any) -> str:
    trimmed = re.sub(r";+\s*$", "", file_sql.without_leading_comments(text(sql) if sql else ""))
    if not re.match(r"^(select|with)\b", trimmed, re.I) or ";" in trimmed:
        raise RuntimeError(SELECT_ONLY)
    sql_safety.refuse_outside(trimmed)
    return trimmed


class ReadOnlySession:
    """A connection to a granted Postgres database for read-only queries, with an
    uploaded CSV attached as the temporary table `upload` when one is named."""

    def __init__(self, conn: asyncpg.Connection, connection_name: str, document_name: str | None) -> None:
        self.conn = conn
        self.connection_name = connection_name
        self.document_name = document_name

    @classmethod
    async def open(cls, ctx: ToolContext, connection: Any = None, document: Any = None) -> "ReadOnlySession":
        c = conn_of(ctx, "postgres", connection)
        upload = await uploaded_table(ctx, document) if truthy(document) else None
        conn = await _connect(secret_of(ctx, c), 10)
        try:
            if upload:
                await load_upload(conn, upload)
            await conn.execute("set default_transaction_read_only = on")
        except Exception:
            await conn.close()
            raise
        return cls(conn, c["name"], upload["name"] if upload else None)

    async def select(self, sql: Any, limit: float) -> dict[str, Any]:
        trimmed = _select_only(sql)
        if evals.current() is not None:
            await sql_safety.refuse_effects(self.conn, trimmed)
        return await pg_select(self.conn, f"select * from ({trimmed}) as q limit {max(1, math.floor(limit))}")

    async def close(self) -> None:
        await self.conn.close()


# ── the actions ──────────────────────────────────────────────────────────────────

SCHEMA_SQL = """select table_schema, table_name, column_name, data_type
                  from information_schema.columns
                 where table_schema not in ('pg_catalog','information_schema')
                 order by table_schema, table_name, ordinal_position limit 800"""
NOTES_SQL = r"""select n.nspname || '.' || c.relname as t,
                       obj_description(c.oid, 'pg_class') as comment,
                       (select string_agg(a.attname || ': ' || col_description(c.oid, a.attnum), '; ')
                          from pg_attribute a
                         where a.attrelid = c.oid and a.attnum > 0 and not a.attisdropped
                           and col_description(c.oid, a.attnum) is not null) as columns,
                       (select string_agg(pg_get_constraintdef(k.oid), '; ')
                          from pg_constraint k where k.conrelid = c.oid and k.contype = 'c') as rules
                  from pg_class c join pg_namespace n on n.oid = c.relnamespace
                 where c.relkind in ('r', 'v', 'p')
                   and n.nspname not in ('pg_catalog', 'information_schema')
                   and n.nspname not like 'pg\_t%'"""


@action("sql_query")
async def sql_query(input: dict[str, Any], ctx: ToolContext) -> Any:
    c = conn_of(ctx, "postgres", input.get("connection"))
    document = input.get("document")
    upload = await uploaded_table(ctx, document) if truthy(document) else None
    conn = await _connect(secret_of(ctx, c), 10)
    try:
        # The file goes into a temporary table for this session only: it never touches
        # the database's own tables, and a read-only transaction may still write to it.
        if upload:
            await load_upload(conn, upload)
        uploaded = (
            {
                "uploaded_file": {
                    "name": upload["name"],
                    "table": "upload",
                    "columns": ["row_no", *upload["sqlCols"]],
                    "rows": len(upload["rows"]),
                }
            }
            if upload
            else {}
        )
        sql = input.get("sql")
        if truthy(input.get("list_tables")) or not truthy(sql):
            by_table: dict[str, list[str]] = {}
            for row in await conn.fetch(SCHEMA_SQL):
                by_table.setdefault(f"{row['table_schema']}.{row['table_name']}", []).append(
                    f"{row['column_name']} {row['data_type']}"
                )
            # What the database says about itself: comments, and the rules on allowed
            # values, so an agent knows a status is 'paid' rather than guessing 'Paid'.
            notes: dict[str, str] = {}
            try:
                meta = await conn.fetch(NOTES_SQL)
            except asyncpg.PostgresError:
                meta = []
            for m in meta:
                parts = [
                    p
                    for p in (
                        m["comment"],
                        m["columns"] and f"Columns: {m['columns']}",
                        m["rules"] and f"Allowed values: {m['rules']}",
                    )
                    if p
                ]
                if parts and m["t"] in by_table:
                    notes[m["t"]] = " · ".join(parts)
            return {"connection": c["name"], "schema": by_table, **({"notes": notes} if notes else {}), **uploaded}
        trimmed = _select_only(sql)
        limit = input.get("limit")
        n = number(limit) if truthy(limit) else 200
        cap = n if math.isnan(n) else min(n, 1000)
        capped = trimmed if re.search(r"\blimit\b", trimmed, re.I) else f"{trimmed} limit {num_str(cap)}"
        await conn.execute("set default_transaction_read_only = on")
        if evals.current() is not None:
            await sql_safety.refuse_effects(conn, trimmed)
        r = await pg_select(conn, capped)
        return {"connection": c["name"], "rowCount": len(r["rows"]), "rows": r["rows"][:500], **uploaded}
    finally:
        await conn.close()


_SQL_QUOTED = re.compile(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|\$(\w*)\$.*?\$\1\$|--[^\n]*|/\*.*?\*/", re.S)


def _write_statement(input: dict[str, Any], ctx: ToolContext) -> tuple[dict[str, Any], str]:
    """The connection and the single write statement a sql_execute call carries out, or
    why it cannot be carried out. Checked when the agent asks, before anyone is asked to
    approve it, and again when it runs."""
    c = conn_of(ctx, "postgres", input.get("connection"))
    # The Connections form saves a checkbox (true); connections made before it may hold "yes".
    allow = config_of(c).get("allowWrites")
    if allow is not True and allow != "yes":
        raise RuntimeError(
            f'Writes are turned off for the connection "{c["name"]}". An admin can turn on "Allow write statements" '
            "on it under Connections."
        )
    sql = input.get("sql")
    trimmed = re.sub(r";+\s*$", "", file_sql.without_leading_comments(text(sql) if truthy(sql) else ""))
    if not trimmed:
        raise RuntimeError("SQL statement cannot be empty.")
    # A semicolon inside quotes or a comment is text, not a second statement: Phase 0
    # found an approved hold refused for a reason reading "5209; possible fraud".
    if ";" in _SQL_QUOTED.sub("", trimmed):
        raise RuntimeError("Multiple SQL statements in a single execution are prohibited for security.")
    if not re.match(r"^(insert\s+into|update\b|delete\s+from)\b", trimmed, re.I):
        raise RuntimeError(
            "Only INSERT, UPDATE, or DELETE statements are permitted with sql_execute. Use sql_query for read-only "
            "SELECT queries."
        )
    return c, trimmed


@preflight("sql_execute")
async def sql_execute_check(input: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    """Before a person is asked: the statement is valid, says what it is for, and its
    impact is worked out from the data (app/tools/impact.py)."""
    c, trimmed = _write_statement(input, ctx)
    if not trim(text(input.get("purpose") or "")):
        raise RuntimeError(
            "Give purpose: one sentence for the person approving, in business terms, saying what this changes and "
            "why (for example: hold 10 invoices found to be duplicates or paid to a changed bank account)."
        )
    dsn = secret_of(ctx, c)
    tx, read = await _connect(dsn, 15), await _connect(dsn, 15)
    try:
        found = await impact.preview_write(tx, read, trimmed, pg_select)
    except impact.ImpactError as e:
        raise RuntimeError(str(e)) from e
    finally:
        await tx.close()
        await read.close()
    return {**found, "connection": c["name"]}


@action("sql_execute")
async def sql_execute(input: dict[str, Any], ctx: ToolContext) -> Any:
    c, trimmed = _write_statement(input, ctx)
    approved = ctx.extra.get("approved_impact")
    as_approved = approved if isinstance(approved, dict) and approved.get("count") else None
    key = ctx.extra.get("action_key")
    if key and marks_changes(config_of(c)):
        return await _execute_marked(c, trimmed, as_approved, ctx, text(key))
    if as_approved:
        return await _execute_as_approved(c, trimmed, as_approved, ctx)
    conn = await _connect(secret_of(ctx, c), 15)
    try:
        with _may_be_applied():  # one statement, committed as it runs
            r = await pg_select(conn, trimmed)
        status = (r["status"] or "").split()
        return {
            "connection": c["name"],
            "command": status[0] if status else None,
            "rowCount": int(status[-1]) if status and status[-1].isdigit() else None,
            "rows": r["rows"][:50],
        }
    finally:
        await conn.close()


@contextlib.contextmanager
def _may_be_applied() -> Any:
    """Around the moment a change commits: if the connection goes then, the database may have
    committed it before the answer was lost, so the outcome is unknown (actions.OutcomeUnknown),
    in the same words. Lost before that, the transaction is rolled back: a definite failure."""
    try:
        yield
    except (asyncpg.PostgresConnectionError, OSError) as e:
        raise OutcomeUnknown(message_of(e)) from e


async def _execute_as_approved(c: dict[str, Any], trimmed: str, approved: dict[str, Any], ctx: ToolContext) -> Any:
    """Carries out an approved change only if it changes exactly the records that were
    approved; otherwise nothing is changed and the agent is told why."""
    conn = await _connect(secret_of(ctx, c), 15)
    try:
        t = conn.transaction()
        await t.start()
        try:
            r = await pg_select(conn, impact.returning(trimmed))
        except BaseException:
            await t.rollback()
            raise
        if not impact.same_records(approved, r["rows"]):
            await t.rollback()
            raise RuntimeError(
                f"The records this change would affect are no longer the ones approved ({len(r['rows'])} now, "
                f"{approved.get('count')} approved), so nothing was changed. Check the data again and ask for a new "
                "approval if the change is still needed."
            )
        with _may_be_applied():
            await t.commit()
    finally:
        await conn.close()
    status = (r["status"] or "").split()
    return {
        "connection": c["name"],
        "command": status[0] if status else None,
        "rowCount": len(r["rows"]),
        "asApproved": True,
        "rows": r["rows"][:50],
    }


# In a database whose connection marks changes (call_class.py): one row per change an agent made
# there, written in the change's own transaction, so a change is never made twice.
MARKS = "agent_studio_changes"
MARKS_TABLE = f"""create table if not exists {MARKS} (
    action_key text primary key,
    made_at timestamptz not null default now(),
    command text,
    row_count integer
)"""


async def _marked(conn: asyncpg.Connection, c: dict[str, Any], key: str) -> dict[str, Any] | None:
    found = await conn.fetchrow(f"select command, row_count from {MARKS} where action_key = $1", key)
    if found is None:
        return None
    return {
        "connection": c["name"],
        "command": found["command"],
        "rowCount": found["row_count"],
        "alreadyMade": True,
        "note": "This change was already made by an earlier attempt of this action, so it was not made again.",
    }


async def _execute_marked(
    c: dict[str, Any], trimmed: str, approved: dict[str, Any] | None, ctx: ToolContext, key: str
) -> Any:
    """Makes the change at most once: the statement and its marker row (MARKS) commit together
    or not at all. A repeat after a run stopped (retry_since) finds the marker and answers from
    it; a repeat racing the first attempt waits on the marker's key and then finds it."""
    conn = await _connect(secret_of(ctx, c), 15)
    try:
        # Two sessions creating it at once: one wins, and the other is told in one of three ways.
        with contextlib.suppress(
            asyncpg.UniqueViolationError, asyncpg.DuplicateTableError, asyncpg.DuplicateObjectError
        ):
            await conn.execute(MARKS_TABLE)
        if retry_since() and (done := await _marked(conn, c, key)):
            return done
        t = conn.transaction()
        await t.start()
        try:
            try:
                await conn.execute(f"insert into {MARKS} (action_key) values ($1)", key)
            except asyncpg.UniqueViolationError:
                await t.rollback()
                return await _marked(conn, c, key)
            r = await pg_select(conn, impact.returning(trimmed) if approved else trimmed)
            if approved and not impact.same_records(approved, r["rows"]):
                await t.rollback()
                raise RuntimeError(
                    f"The records this change would affect are no longer the ones approved ({len(r['rows'])} now, "
                    f"{approved.get('count')} approved), so nothing was changed. Check the data again and ask for a "
                    "new approval if the change is still needed."
                )
            status = (r["status"] or "").split()
            command = status[0] if status else None
            count = len(r["rows"]) if approved else (int(status[-1]) if status and status[-1].isdigit() else None)
            await conn.execute(
                f"update {MARKS} set command = $2, row_count = $3 where action_key = $1", key, command, count
            )
            with _may_be_applied():
                await t.commit()
        except RuntimeError:
            raise
        except BaseException:
            with contextlib.suppress(Exception):
                await t.rollback()
            raise
    finally:
        await conn.close()
    return {
        "connection": c["name"],
        "command": command,
        "rowCount": count,
        **({"asApproved": True} if approved else {}),
        "rows": r["rows"][:50],
    }


def _csv_cell(v: Any) -> str:
    s = "" if v is None else (v if isinstance(v, str) else text(v))
    return '"' + s.replace('"', '""') + '"' if re.search(r'[",\n]', s) else s


def parse_document(path: Path, name: str) -> str:
    ext = Path(name).suffix.lower()
    if ext == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        return "\n\n".join(page.extract_text() or "" for page in reader.pages)
    if ext == ".docx":
        import mammoth

        with path.open("rb") as f:
            return str(mammoth.extract_raw_text(f).value)
    # Tables (CSV, TSV) are paged by read_document itself, row by row.
    return path.read_bytes().decode("utf-8", errors="replace")


@action("read_document")
async def read_document(input: dict[str, Any], ctx: ToolContext) -> Any:
    docs = await _documents(ctx)
    name = input.get("name")
    if not truthy(name):
        # One entry a name: the newest, which is the one a name opens.
        newest = {d["name"]: d for d in reversed(docs)}
        return {
            "documents": [
                {"id": d["id"], "name": d["name"], "size": d["size_bytes"]} for d in docs if newest[d["name"]] is d
            ]
        }
    doc = _find(docs, name)
    if doc is None:
        raise RuntimeError(not_given(name, docs))
    path = ctx.deps.settings.stored_path(doc["path"])
    ext = Path(doc["name"]).suffix.lower()

    # A table comes back as CSV text, whole rows only, as many as fit a page. The agent
    # is told exactly which rows it has, so it never mistakes part of a file for all of it.
    if ext in (".csv", ".tsv", ".xlsx"):
        around: dict[str, Any] = {}
        if ext == ".xlsx":
            t = await asyncio.to_thread(read_table_file, path, doc["name"], "t")
            cols = [c["header"] for c in t.columns]
            rows = [{h: ("" if r[j] is None else r[j]) for j, h in enumerate(cols)} for r in t.rows]
            if t.sheet:
                around["sheet"] = t.sheet
            if t.notes_above:
                around["lines_above_the_table"] = t.notes_above
            if t.notes_below:
                around["lines_below_the_table"] = t.notes_below
        else:
            raw = await asyncio.to_thread(path.read_bytes)
            parsed = papa_parse(trim(raw.decode("utf-8", errors="replace")), header=True, skip_empty_lines=True)
            cols = parsed["fields"] or []
            rows = parsed["data"]
        from_row = number(input.get("from_row"))
        first = math.floor(from_row) if math.isfinite(from_row) and from_row else 1
        start = min(max(first, 1), max(len(rows), 1)) - 1
        lines = [",".join(_csv_cell(c) for c in cols)]
        size = len16(lines[0])
        i = start
        while i < len(rows):
            line = ",".join(_csv_cell(rows[i].get(c)) for c in cols)
            if size + len16(line) > 18000 and i > start:
                break
            lines.append(line)
            size += len16(line) + 1
            i += 1
        return {
            "name": doc["name"],
            **around,
            "columns": cols,
            "totalRows": len(rows),
            "rows": f"{start + 1}–{i} of {len(rows)}" if rows else "none",
            **(
                {"more": f"Rows {i + 1}–{len(rows)} are not shown. Call again with from_row {i + 1}."}
                if i < len(rows)
                else {"complete": True}
            ),
            "content": "\n".join(lines),
        }

    content = await asyncio.to_thread(parse_document, path, doc["name"])
    total = len16(content)
    from_char = number(input.get("from_char"))
    at = min(max(math.floor(from_char) if math.isfinite(from_char) and from_char else 0, 0), total)
    end = min(at + 20000, total)
    return {
        "name": doc["name"],
        "characters": total,
        "shown": f"{at}–{end}",
        **(
            {"more": f"Characters {end}–{total} are not shown. Call again with from_char {end}."}
            if end < total
            else {"complete": True}
        ),
        "content": slice16_range(content, at, end),
    }


@action("query_files")
async def query_files(input: dict[str, Any], ctx: ToolContext) -> Any:
    files = input.get("files")
    tables = await run_files(ctx, files if isinstance(files, list) else [])
    if not tables:
        raise RuntimeError(
            "This run was given no CSV files. Ask the user to attach one, or name an uploaded file in files."
        )
    views = await saved_views(ctx)
    sql = input.get("sql")
    if truthy(input.get("list_tables")) or not truthy(sql):
        if not views:
            return {"tables": describe_tables(tables)}
        s = await open_file_session(tables, views)
        try:
            described = []
            for v in views:
                try:
                    r = await s.select(f'select * from "{v["name"]}"', 1)
                    cols: Any = r["fields"]
                except Exception:  # noqa: BLE001 - shown as not recreated
                    cols = "could not be recreated"
                described.append({"view": v["name"], "columns": cols})
            return {"tables": describe_tables(tables), "saved_views": described}
        finally:
            s.close()
    if truthy(input.get("save_as")):
        return await save_view(ctx, tables, input["save_as"], sql)
    session = await open_file_session(tables, views)
    try:
        lim = number(input.get("limit"))
        cap = min(max(math.floor(lim) if math.isfinite(lim) and lim else 200, 1), 1000)
        r = await session.select(sql, cap + 1)
        return {
            "rowCount": min(len(r["rows"]), cap),
            **(
                {"more": f"More than {cap} rows; aggregate, filter, or raise limit (up to 1000)."}
                if len(r["rows"]) > cap
                else {}
            ),
            "rows": r["rows"][: min(cap, 500)],
        }
    finally:
        session.close()


OFFICE_EXTENSIONS = (".docx", ".pdf", ".xlsx", ".pptx", ".doc", ".xls", ".ppt")


@action("write_file")
async def write_file(input: dict[str, Any], ctx: ToolContext) -> Any:
    filename = input.get("filename")
    content = input.get("content")
    # Office files are built by the platform from the run's checked result
    # (app/deliverables/build.py): text written under such a name is not one.
    if isinstance(filename, str) and filename.strip().lower().endswith(OFFICE_EXTENSIONS):
        raise RuntimeError(
            "Word, PDF, Excel and PowerPoint files are built by the platform from your result, not written: call "
            "present_result with the summary, figures and tables, and give the narrative in your final answer. "
            "write_file writes .md, .csv, .txt, .json or .html."
        )
    source = input.get("source_document")
    dropped: list[int] | None = None
    copied_totals: list[str] = []
    kept: int | None = None
    # A corrected copy of an uploaded table is made here, row for row, rather than
    # retyped by the model, which drops and miscopies lines in long files.
    if truthy(source):
        t = await uploaded_table(ctx, source)
        copied_totals = t["totalLines"]
        dropped = await _rows_to_drop(ctx, input, source, len(t["rows"]))
        drop_set = set(dropped)
        rows = [r for i, r in enumerate(t["rows"]) if i + 1 not in drop_set]
        kept = len(rows)
        content = (
            unparse(t["cols"], [[r.get(c, "") if r.get(c) is not None else "" for c in t["cols"]] for r in rows], "\n")
            + "\n"
        )  # noqa: E501
    elif content is None:
        raise RuntimeError("Give the file's content, or a source_document to copy.")
    elif ctx.extra.get("queries_data"):
        # What an agent writes may not state figures its data did not produce.
        stated = untraced(content if isinstance(content, str) else text(content), await run_known(ctx.deps, ctx.run_id))
        if stated:
            raise RuntimeError(refusal(stated, "This file") + " Then write the file again.")
    if not isinstance(filename, str):
        raise TypeError(f'The "path" argument must be of type string. Received {stringify(filename)}')
    if ctx.extra.get("json_output") and filename.strip().lower().endswith(".json"):
        # The agent's declared output, which another system reads.
        try:
            json.loads(content if isinstance(content, str) else text(content))
        except ValueError as e:
            raise RuntimeError(
                f"That is not valid JSON ({e}). Nothing was written: correct it and write it again."
            ) from e
    safe = re.sub(r"[^\w.\- ]+", "_", Path(filename.replace("\\", "/")).name, flags=re.ASCII)
    extras = {
        **({"copiedFrom": source, "rowsDropped": dropped, "rowsKept": kept} if dropped is not None else {}),
        **({"totalLineNotCopied": copied_totals} if copied_totals else {}),
    }
    # Under the action log (ACTION_LOG_ENABLED) the call carries its key: a call repeated
    # after the run stopped finds the file it already wrote, and is answered with it.
    key = ctx.extra.get("action_key")
    if key:
        made = await written_by_call(ctx, key)
        if made:
            return {
                "file": made["name"],
                "bytes": made["size_bytes"],
                "downloadUrl": f"/api/documents/{made['id']}",
                **extras,
            }
    folder = ctx.deps.storage_root / "artifacts" / ctx.org_id
    # Named by the key when there is one, so a repeat writes the same file, not a second one.
    target = folder / f"{key[:16] if key else int(time.time() * 1000)}-{safe}"
    body = content if isinstance(content, str) else text(content)

    def save() -> int:
        # Off the event loop: other runs carry on while a large file is written.
        folder.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body.encode("utf-8"))
        return target.stat().st_size

    size = await asyncio.to_thread(save)
    row = await ctx.deps.one(
        """insert into documents (org_id, name, mime, path, size_bytes, uploaded_by, run_id, action_key)
           values (cast(:o as uuid), :n, 'generated', :p, :s, cast(:u as uuid), cast(:r as uuid), :k)
           returning id::text as id""",
        o=ctx.org_id,
        n=safe,
        p=str(target),
        s=size,
        u=ctx.user_id,
        # The run's own deliverable: shown first on its page and in the conversation.
        r=ctx.run_id,
        k=key or None,
    )
    assert row is not None
    return {"file": safe, "bytes": size, "downloadUrl": f"/api/documents/{row['id']}", **extras}


_NUMERIC = re.compile(r"^-?\d+(\.\d+)?$")


def _as_figure(v: Any) -> Any:
    """null, a number when it reads as one, else text: what a figure's query gives."""
    if v is None:
        return None
    s = text(v)
    return js_number(float(s)) if _NUMERIC.match(s) else s


@action("present_result")
async def present_result(input: dict[str, Any], ctx: ToolContext) -> Any:
    # Under the action log the call carries its key: a call repeated after the run stopped
    # is answered with the result it already showed, which is not shown a second time.
    key = ctx.extra.get("action_key")
    if key:
        made = await ctx.deps.one(
            "select id::text as id, spec from deliverables where org_id = cast(:o as uuid) and action_key = :k",
            o=ctx.org_id,
            k=key,
        )
        if made:
            return _presented(made["id"], made["spec"])
    # The input is updated in place, as in the TypeScript: what the run records as the
    # call is the result as shown, with its figures filled in.
    kpis = input["kpis"] if isinstance(input.get("kpis"), list) else []
    charts = input["charts"] if isinstance(input.get("charts"), list) else []
    tables = input["tables"] if isinstance(input.get("tables"), list) else []
    needs_sql = any(
        isinstance(x, dict) and isinstance(x.get("sql"), str) and trim(x["sql"]) for x in [*kpis, *charts, *tables]
    )
    # An agent that can query data gives every figure as a query: typed numbers are refused.
    typed = _typed_figures(kpis, charts, tables) if ctx.extra.get("queries_data") else []

    # Figures with a query are read here, so what the user sees is what the data says.
    problems: list[str] = []
    session: Any = None
    connection_name = ""
    document_name = ""
    if needs_sql:
        session, connection_name, document_name = await _query_session(ctx, input)
    try:

        async def run(label: str, sql: Any, limit: int) -> dict[str, Any] | None:
            try:
                result: dict[str, Any] = await session.select(sql, limit)
                return result
            except Exception as e:  # noqa: BLE001 - collected and reported together
                problems.append(f"{label}: {message_of(e)}")
                return None

        for k in kpis:
            if not isinstance(k, dict):
                continue
            if not truthy(k.get("sql")):
                if isinstance(k.get("value"), str) and _NUMERIC.match(trim(k["value"])):
                    k["value"] = js_number(float(trim(k["value"])))
                continue
            r = await run(f'Figure "{text(k.get("label"))}"', k["sql"], 1)
            if r is not None:
                first = r["rows"][0] if r["rows"] else {}
                k["value"] = _as_figure(first.get(r["fields"][0]) if r["fields"] else None)
        for c in charts:
            if not isinstance(c, dict) or not truthy(c.get("sql")):
                continue
            r = await run(f'Chart "{text(c.get("title"))}"', c["sql"], CHART_CATEGORY_CAP)
            if r is not None and len(r["fields"]) >= 2:
                f0 = r["fields"][0]
                c["categories"] = [text(row.get(f0) if row.get(f0) is not None else "") for row in r["rows"]]
                c["series"] = [
                    {"name": humanize(f), "values": [_or_zero(number(row.get(f))) for row in r["rows"]]}
                    for f in r["fields"][1:]
                ]
                # Money is shown as money: read from the first number column's name, as tables are.
                if not truthy(c.get("format")) or c.get("format") == "number":
                    g = guess_format(r["fields"][1], [row.get(r["fields"][1]) for row in r["rows"]])
                    if g in ("currency", "percent"):
                        c["format"] = g
            elif r is not None:
                problems.append(
                    f'Chart "{text(c.get("title"))}": the query needs a label column and at least one number column.'
                )
        for t in tables:
            if not isinstance(t, dict) or not truthy(t.get("sql")):
                continue
            r = await run(f'Table "{text(t.get("title"))}"', t["sql"], TABLE_ROW_CAP + 1)
            if r is not None:
                if len(r["rows"]) > TABLE_ROW_CAP:
                    t["truncated"] = len(r["rows"])
                t["rows"] = r["rows"][:TABLE_ROW_CAP]
                if not isinstance(t.get("columns"), list) or not t["columns"]:
                    t["columns"] = [{"key": key} for key in r["fields"]]
    finally:
        if session is not None:
            try:
                closed = session.close()
                if asyncio.iscoroutine(closed):
                    await closed
            except Exception:  # noqa: BLE001
                pass
    if typed:
        problems += [f"{t}: give it as a sql query; typed figures are not accepted" for t in typed]
    elif ctx.extra.get("queries_data"):
        known = await run_known(ctx.deps, ctx.run_id)
        for label, item in _queried(kpis, charts, tables):
            consts = typed_in_query(item["sql"], {k: v for k, v in item.items() if k != "sql"}, known)
            if consts:
                problems.append(
                    f"{label}: its query writes {', '.join(consts)} in as constants instead of reading them from the "
                    "data; typed figures are not accepted"
                )
        known.add([kpis, charts, tables])
        stated = untraced_in(_result_texts(input, tables), known)
        if stated:
            problems.append(refusal(stated, "The title, summary, findings or actions"))
    if problems:
        raise RuntimeError(
            "Some figures or queries need fixing, so nothing was shown yet. Fix them and call present_result "
            "again:\n- " + "\n- ".join(problems)
        )

    sources = [s for s in [connection_name, *(document_name.split(", ") if document_name else [])] if s]
    # Shown first as a summary card or as the full dashboard: the platform decides (the
    # agent's output and the user's request), not the agent (orchestrator.result_view).
    view = ctx.extra.get("result_view")
    d = normalize({**input, "kpis": kpis, "charts": charts, "tables": tables, "sources": sources, "view": view})
    row = await ctx.deps.one(
        """insert into deliverables (org_id, run_id, agent_id, spec, action_key)
           values (cast(:o as uuid), cast(:r as uuid), cast(:a as uuid), cast(:s as jsonb), :k)
           returning id::text as id""",
        o=ctx.org_id,
        r=ctx.run_id,
        a=ctx.agent_id,
        s=stringify(d),
        k=key or None,
    )
    assert row is not None
    return _presented(row["id"], d, view)


def _presented(deliverable_id: str, d: dict[str, Any], view: Any = UNDEFINED) -> dict[str, Any]:
    """What the model is told of a result it showed."""
    if view is UNDEFINED:
        view = d.get("view")
    # A dashboard (not a summary card) with a full set of figures and nothing drawn reads
    # as a report: it is shown as it is, and the agent is asked once more.
    no_charts = view != "summary" and not d["charts"] and len(d["kpis"]) >= 3 and len(d["tables"]) > 0
    if no_charts:
        note = (
            "Shown, but with no charts. Call present_result again with the same content plus 1–3 charts (each with a "
            "sql query) that make the pattern visible — for example value by reason or by vendor as a bar, or the "
            "split of the total as a donut. The newer one replaces this. Then write your final message."
        )
    elif view == "summary":
        note = (
            "The user now sees this as a summary card beside your files; your tables open on request. Use these exact "
            "figures, and end with one or two sentences: do not repeat the figures or tables."
        )
    else:
        note = (
            "The user now sees this as a dashboard with Excel, PDF and PowerPoint downloads. Use these exact "
            "figures in your final message, and keep it short: the dashboard carries the detail."
        )
    return {
        "deliverable": deliverable_id,
        "shown": {
            "figures": [f"{k['label']}: {format_value(k['value'], k.get('format'), d['currency'])}" for k in d["kpis"]],
            "charts": [f"{c['title']} ({len(c['categories'])} points)" for c in d["charts"]],
            "tables": [f"{t['title']}: {len(t['rows'])} rows" for t in d["tables"]],
        },
        "note": note,
    }


async def _query_session(ctx: ToolContext, input: dict[str, Any]) -> tuple[Any, str, str]:
    """Where a result's queries run: the agent's files, or its database (with an uploaded
    file attached as the table upload). Returns the session, connection and file names."""
    has_db = any(c["kind"] == "postgres" for c in ctx.connections.values())
    if input.get("source") == "files" or (not has_db and input.get("source") != "database"):
        fs = await open_file_session(await run_files(ctx), await saved_views(ctx))
        return fs, "", ", ".join(t.file for t in fs.tables)
    rs = await ReadOnlySession.open(ctx, input.get("connection"), input.get("document"))
    return rs, rs.connection_name, rs.document_name or ""


async def _close(session: Any) -> None:
    try:
        closed = session.close()
        if asyncio.iscoroutine(closed):
            await closed
    except Exception:  # noqa: BLE001
        pass


def _row_numbers(rows: list[Any]) -> set[int] | None:
    """The row_no of every row of a query's result, or None if it has no row_no column."""
    out: set[int] = set()
    for r in rows:
        if not isinstance(r, dict) or "row_no" not in r:
            return None
        try:
            out.add(int(text(r["row_no"])))
        except ValueError:
            return None
    return out


async def _queried_row_sets(ctx: ToolContext) -> list[set[int]]:
    """The row numbers each query in this run returned (results with a row_no column)."""
    sets = []
    for s in await ctx.deps.q(
        """select output from run_steps
            where run_id = cast(:r as uuid) and kind = 'tool' and tool in ('sql_query', 'query_files')
              and coalesce(status, '') <> 'error'""",
        r=ctx.run_id,
    ):
        rows = s["output"].get("rows") if isinstance(s["output"], dict) else None
        found = _row_numbers(rows) if isinstance(rows, list) and rows else None
        if found:
            sets.append(found)
    return sets


async def _rows_to_drop(ctx: ToolContext, input: dict[str, Any], source: Any, n_rows: int) -> list[int]:
    """Which lines a corrected copy leaves out. Phase 0 found a "checked" payment run that
    left out nothing, because no list was given, while the run reported 15 lines removed.

    The list is required. Built by the platform from drop_rows_sql (a query returning the
    row_no of every line to leave out), or given as drop_rows: then, for an agent that can
    query data, it must be exactly the rows one of its queries returned."""
    sql, raw = input.get("drop_rows_sql"), input.get("drop_rows")
    if truthy(sql):
        session, _, _ = await _query_session(
            ctx, {"document": source, "connection": input.get("connection"), "source": input.get("source")}
        )
        try:
            r = await session.select(sql, 100000)
        except Exception as e:  # noqa: BLE001 - the agent is told, and can fix the query
            raise RuntimeError(f"drop_rows_sql failed: {message_of(e)}") from e
        finally:
            await _close(session)
        found = _row_numbers(r["rows"])
        if found is None:
            raise RuntimeError("drop_rows_sql must return a row_no column: the row number of every line to leave out.")
        drop = sorted(found)
    elif isinstance(raw, list):
        drop = []
        for n in raw:
            f = number(n)
            if not math.isfinite(f) or f != math.floor(f):
                raise RuntimeError(f"drop_rows must be whole row numbers; {text(n)} is not one.")
            drop.append(int(f))
        drop = sorted(set(drop))
        if drop and ctx.extra.get("queries_data") and set(drop) not in await _queried_row_sets(ctx):
            raise RuntimeError(
                "drop_rows must be exactly the row_no values one query returned, never a list typed by hand. Give "
                "drop_rows_sql instead (a query returning row_no for every line to leave out, for example select "
                "row_no from upload where ...), or run that query and pass exactly its rows."
            )
    else:
        raise RuntimeError(
            "Say which lines to leave out of the copy: drop_rows_sql (a query returning row_no for every line to "
            "leave out), or drop_rows: [] to keep every line."
        )
    missing = [n for n in drop if not 1 <= n <= n_rows]
    if missing:
        raise RuntimeError(
            f"Rows {', '.join(map(str, missing[:10]))} do not exist: the file has {n_rows} data rows, numbered from 1."
        )
    return drop


def _has_number(v: Any) -> bool:
    if isinstance(v, str):
        return bool(re.search(r"\d", v))
    return isinstance(v, int | float) and not isinstance(v, bool)


def _typed_figures(kpis: list[Any], charts: list[Any], tables: list[Any]) -> list[str]:
    """Figures given as typed numbers rather than as queries."""
    out = []
    for k in kpis:
        if isinstance(k, dict) and not truthy(k.get("sql")) and _has_number(k.get("value")):
            out.append(f'Figure "{text(k.get("label"))}"')
    for c in charts:
        if isinstance(c, dict) and not truthy(c.get("sql")) and c.get("series"):
            out.append(f'Chart "{text(c.get("title"))}"')
    for t in tables:
        rows = t.get("rows") if isinstance(t, dict) and not truthy(t.get("sql")) else None
        cells = [v for r in rows if isinstance(r, dict) for v in r.values()] if isinstance(rows, list) else []
        if any(isinstance(v, int | float) and not isinstance(v, bool) for v in cells):
            out.append(f'Table "{text(t.get("title"))}"')
    return out


def _queried(kpis: list[Any], charts: list[Any], tables: list[Any]) -> list[tuple[str, dict[str, Any]]]:
    """The parts of a result given as queries, with how each is named to the agent."""
    out = []
    for kind, key, items in (("Figure", "label", kpis), ("Chart", "title", charts), ("Table", "title", tables)):
        for x in items:
            if isinstance(x, dict) and truthy(x.get("sql")):
                out.append((f'{kind} "{text(x.get(key))}"', x))
    return out


def _result_texts(input: dict[str, Any], tables: list[Any]) -> list[str]:
    """The words of a result: where a typed figure could still hide."""
    out = [text(input.get(k)) for k in ("title", "subtitle", "summary") if truthy(input.get(k))]
    findings = input.get("findings")
    for f in findings if isinstance(findings, list) else []:
        if isinstance(f, dict):
            out += [text(f.get(k)) for k in ("title", "detail") if truthy(f.get(k))]
    actions = input.get("actions")
    for a in actions if isinstance(actions, list) else []:
        out.append(text(a.get("text")) if isinstance(a, dict) else text(a))
    out += [text(t.get("note")) for t in tables if isinstance(t, dict) and truthy(t.get("note"))]
    return out


def _or_zero(n: float) -> int | float:
    """Number(x) || 0"""
    return 0 if not n or math.isnan(n) else js_number(n)


__all__ = ["ReadOnlySession", "clean_select", "conn_of", "uploaded_table"]
