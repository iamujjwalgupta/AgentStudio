"""SQL over uploaded files, with no database behind them: a port of the engine half
of src/lib/file-sql.ts (runFiles, openFileSession, savedViews, saveView).

Each session gets a fresh in-memory DuckDB with the run's files loaded as typed
tables, in a worker process (app/tools/duck_worker.py). The engine is sealed: no
file system, no network, settings locked, a memory cap, and a time limit that kills
a runaway query rather than letting it hold the server. Nothing it does outlives
the session.
"""

import asyncio
import contextlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.engine.context import ToolContext
from app.export.js import text, trim
from app.export.prompt import normalise_inputs
from app.tools.file_tables import TABLE_EXTS, FileTable, read_table_file, sql_names

QUERY_SECONDS = 20
LOAD_SECONDS = 60
START_SECONDS = 20
SPARE_IDLE_SECONDS = 5 * 60
WORKER = Path(__file__).with_name("duck_worker.py")
VIEW_NAME = re.compile(r"^[a-z_][a-z0-9_]{0,47}$")


class QueryTimeout(Exception):
    pass


class EngineStopped(Exception):
    pass


def _env() -> dict[str, str]:
    """Only what Python needs to start: nothing secret is within the worker's reach."""
    keep = ("PATH", "Path", "SystemRoot", "SYSTEMROOT", "TEMP", "TMP", "HOME", "USERPROFILE", "VIRTUAL_ENV")
    return {k: os.environ[k] for k in keep if k in os.environ}


class _Worker:
    def __init__(self) -> None:
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        self.proc = subprocess.Popen(  # noqa: S603 - our own worker, run with this interpreter
            [sys.executable, "-I", str(WORKER)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=_env(),
            creationflags=flags,
            text=True,
            encoding="utf-8",
        )
        self.ready = False
        self.lock = threading.Lock()

    @property
    def alive(self) -> bool:
        return self.proc.poll() is None

    def kill(self) -> None:
        with contextlib.suppress(OSError):
            self.proc.kill()

    async def _read(self, seconds: float) -> dict[str, Any]:
        assert self.proc.stdout is not None
        try:
            line = await asyncio.wait_for(asyncio.to_thread(self.proc.stdout.readline), seconds)
        except TimeoutError:
            self.kill()
            raise QueryTimeout() from None
        if not line:
            raise EngineStopped("The file query engine stopped.")
        result: dict[str, Any] = json.loads(line)
        return result

    async def start(self) -> None:
        if not self.ready:
            try:
                await self._read(START_SECONDS)
            except QueryTimeout:
                raise EngineStopped("The file query engine did not start.") from None
            except EngineStopped:
                raise EngineStopped("The file query engine stopped while starting.") from None
            self.ready = True

    async def ask(self, msg: dict[str, Any], seconds: float) -> dict[str, Any]:
        assert self.proc.stdin is not None
        msg = {**msg, "id": uuid.uuid4().hex}
        try:
            self.proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
            self.proc.stdin.flush()
        except OSError:
            raise EngineStopped("The file query engine stopped.") from None
        while True:
            answer = await self._read(seconds)
            if answer.get("id") == msg["id"]:
                break
        if "error" in answer:
            raise RuntimeError(answer["error"])
        return answer


_spare: _Worker | None = None
_spare_at = 0.0


def _take_worker() -> _Worker:
    """A started engine: the warm spare if there is one, and a new spare behind it."""
    global _spare, _spare_at
    w = _spare if _spare is not None and _spare.alive and time.monotonic() - _spare_at < SPARE_IDLE_SECONDS else None
    if w is None:
        if _spare is not None:
            _spare.kill()
        w = _Worker()
    _spare, _spare_at = _Worker(), time.monotonic()
    return w


def without_leading_comments(sql: str) -> str:
    s = trim(sql)
    while True:
        if s.startswith("--"):
            nl = s.find("\n")
            s = "" if nl < 0 else trim(s[nl + 1 :])
        elif s.startswith("/*"):
            end = s.find("*/")
            s = "" if end < 0 else trim(s[end + 2 :])
        else:
            return s


def clean_select(sql: Any) -> str:
    """One SELECT (or WITH … SELECT), without leading comments or a trailing semicolon."""
    trimmed = re.sub(r";+\s*$", "", without_leading_comments(text(sql) if sql else ""))
    if not re.match(r"^(select|with|from)\b", trimmed, re.I) or ";" in trimmed:
        raise RuntimeError("Only a single read-only SELECT (or WITH … SELECT) statement is permitted.")
    return trimmed


def with_hint(message: str, sql: str) -> str:
    """An engine error, with a plain pointer for the mistakes models make most."""
    m = re.search(r'Referenced column "([^"]+)" not found', message)
    if m and f'"{m[1]}"' in sql:
        return (
            f"{message}\n\nIf \"{m[1]}\" is a text value, put it in single quotes: '{m[1]}'. Double quotes are only "
            "for column names."
        )
    return message


@dataclass
class FileSession:
    tables: list[FileTable]
    views: list[dict[str, str]]
    view_errors: list[str] = field(default_factory=list)
    worker: _Worker | None = None

    def _init_message(self) -> dict[str, Any]:
        return {
            "op": "init",
            "tables": [
                {
                    "table": t.table,
                    "columns": [{"name": c["name"], "type": c["type"]} for c in t.columns],
                    "rows": t.rows,
                }
                for t in self.tables
            ],
            "views": [{"name": v["name"], "sql": v["sql"]} for v in self.views],
        }

    async def start(self) -> None:
        # Started on open, and again after a query had to be stopped.
        self.worker = _take_worker()
        await self.worker.start()
        try:
            r = await self.worker.ask(self._init_message(), LOAD_SECONDS)
        except QueryTimeout:
            raise RuntimeError(
                "Loading the files took too long. Saved views may be too heavy to rebuild; save simpler ones."
            ) from None
        self.view_errors = r.get("viewErrors") or []

    async def select(self, sql: Any, limit: float) -> dict[str, Any]:
        trimmed = clean_select(sql)
        if self.worker is None or not self.worker.alive:
            await self.start()
        assert self.worker is not None
        try:
            r = await self.worker.ask(
                {"op": "select", "sql": f"select * from ({trimmed}) as q limit {max(1, int(limit))}"}, QUERY_SECONDS
            )
        except QueryTimeout:
            self.worker = None
            raise RuntimeError(
                f"The query took longer than {QUERY_SECONDS} seconds and was stopped. Simplify it: match on a key "
                "rather than a range over everything, and build on fewer stacked views."
            ) from None
        except EngineStopped:
            raise
        except RuntimeError as e:
            raise RuntimeError(with_hint(str(e), trimmed)) from None
        return {"fields": r["fields"], "rows": r["rows"]}

    def close(self) -> None:
        if self.worker is not None:
            self.worker.kill()
            self.worker = None


async def open_file_session(tables: list[FileTable], views: list[dict[str, str]] | None = None) -> FileSession:
    if not tables:
        raise RuntimeError("This run has no uploaded CSV files to query.")
    s = FileSession(tables, list(views or []))
    await s.start()
    return s


# ── which files a run has ────────────────────────────────────────────────────────


async def _document(ctx: ToolContext, name: Any) -> dict[str, Any]:
    docs = await ctx.deps.q(
        """select id::text as id, name, path from documents where org_id = cast(:o as uuid)
            order by created_at desc limit 200""",
        o=ctx.org_id,
    )
    want = text(name)
    doc = next(
        (d for d in docs if d["id"] == name or d["name"] == name or d["name"].lower() == want.lower()),
        None,
    )
    if doc is None:
        listed = ", ".join(d["name"] for d in docs[:20]) or "none"
        raise RuntimeError(f'No uploaded file named "{want}". Uploaded: {listed}')
    return doc


async def _parse_file(ctx: ToolContext, name: Any, table: str, input_label: str | None = None) -> FileTable:
    doc = await _document(ctx, name)
    if Path(doc["name"]).suffix.lower() not in TABLE_EXTS:
        raise RuntimeError(
            f'"{doc["name"]}" is not a CSV or Excel (.xlsx) file, so it cannot be queried. Read it with the document '
            "tool instead."
        )
    path = ctx.deps.settings.stored_path(doc["path"])
    t = await asyncio.to_thread(read_table_file, path, doc["name"], table)
    if input_label:
        t.input = input_label
    return t


async def run_files(ctx: ToolContext, extra: list[Any] | None = None) -> list[FileTable]:
    """The files a run was given, by input: the table for "Bank statement" is
    bank_statement. Named files are added under a name made from the file name."""
    out: list[FileTable] = []
    used: list[str] = []
    if ctx.run_id:
        run = await ctx.deps.one(
            "select spec, inputs from runs where id = cast(:r as uuid) and org_id = cast(:o as uuid)",
            r=ctx.run_id,
            o=ctx.org_id,
        )
        spec = (run or {}).get("spec") or {}
        values = (run or {}).get("inputs") or {}
        for i in normalise_inputs(spec.get("inputs") if isinstance(spec, dict) else None):
            if i["type"] != "file":
                continue
            v = values.get(i["key"]) if isinstance(i["key"], str) else None
            v = trim(text("" if v is None else v))
            if not v:
                continue
            [table] = sql_names([text(i["key"])], used)
            used.append(table)
            out.append(await _parse_file(ctx, v, table, i["label"]))
    for name in extra or []:
        if any(t.file.lower() == text(name).lower() for t in out):
            continue
        stem = Path(text(name)).stem if Path(text(name)).suffix else text(name)
        [table] = sql_names([stem], used)
        used.append(table)
        out.append(await _parse_file(ctx, name, table))
    return out


async def saved_views(ctx: ToolContext) -> list[dict[str, str]]:
    """Views saved in this run, and in earlier turns of the same conversation, in the
    order they were saved; a later one of the same name replaces an earlier."""
    if not ctx.run_id:
        return []
    rows = await ctx.deps.q(
        """select v.name, v.sql
             from file_views v join runs r on r.id = v.run_id
            where r.org_id = cast(:o as uuid)
              and (v.run_id = cast(:r as uuid)
                   or (r.chat_id is not null
                       and r.chat_id = (select chat_id from runs where id = cast(:r as uuid))
                       and r.started_at <= (select started_at from runs where id = cast(:r as uuid))))
            order by v.created_at""",
        r=ctx.run_id,
        o=ctx.org_id,
    )
    by_name: dict[str, dict[str, str]] = {}
    for r in rows:
        by_name.pop(r["name"], None)
        by_name[r["name"]] = {"name": r["name"], "sql": r["sql"]}
    return list(by_name.values())


async def save_view(ctx: ToolContext, tables: list[FileTable], name: Any, sql: Any) -> dict[str, Any]:
    """Saves a SELECT as a named view for the rest of the run, after checking it runs."""
    if not ctx.run_id:
        raise RuntimeError("Views can only be saved during a run.")
    n = trim(text(name) if name else "").lower()
    if not VIEW_NAME.match(n):
        raise RuntimeError(
            f'"{text(name)}" cannot be a view name: use lower-case letters, digits and underscores, starting with a '
            "letter."
        )
    if any(t.table == n for t in tables):
        raise RuntimeError(f'"{n}" is the name of an uploaded file\'s table. Choose another name for the view.')
    body = clean_select(sql)
    views = [v for v in await saved_views(ctx) if v["name"] != n]
    session = await open_file_session(tables, [*views, {"name": n, "sql": body}])
    try:
        failed = next((e for e in session.view_errors if e.startswith(f"{n}:")), None)
        if failed:
            raise RuntimeError(with_hint(failed[len(n) + 2 :], body))
        count = await session.select(f'select count(*) as n from "{n}"', 1)
        sample = await session.select(f'select * from "{n}"', 5)
        await ctx.deps.q(
            """insert into file_views (run_id, name, sql) values (cast(:r as uuid), :n, :s)
               on conflict (run_id, name) do update set sql = excluded.sql, created_at = now()""",
            r=ctx.run_id,
            n=n,
            s=body,
        )
        first = count["rows"][0] if count["rows"] else {}
        return {"saved": n, "rows": int(first.get("n") or 0), "columns": sample["fields"], "sample": sample["rows"]}
    finally:
        session.close()
