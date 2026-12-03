"""The file query engine's worker process (see app/tools/file_sql.py): one in-memory
DuckDB with the run's files loaded as typed tables and the agent's saved views,
answering SELECTs. Runs as its own process so a query that will not stop can be
killed; it gets no environment beyond what Python needs to start.

Reads one JSON message per line on stdin ({op: "init", tables, views} or {op:
"select", sql}) and writes one JSON answer per line on stdout. Values come back as
the Next.js engine (@duckdb/node-api, getRowObjectsJson) gives them: whole numbers
up to 32 bits and doubles as numbers, bigger integers and decimals as their digits,
dates and times as DuckDB writes them.
"""

import json
import math
import os
import re
import sys
import tempfile
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

import duckdb

ERROR_PREFIX = re.compile(r"^(\w+ )?Error: ")
# Top-level columns of these types are written by DuckDB itself, as text.
AS_TEXT = {
    "date", "time", "timestamp", "timestamp_s", "timestamp_ms", "timestamp_ns", "timestamp with time zone",
    "time with time zone", "uuid", "blob", "bit", "enum", "time_ns",
}  # fmt: skip
WIDE_INTS = {"bigint", "ubigint", "hugeint", "uhugeint", "varint", "bignum"}


def quote(s: str) -> str:
    return '"' + str(s).replace('"', '""') + '"'


def message(e: BaseException) -> str:
    return ERROR_PREFIX.sub("", str(e) or type(e).__name__, count=1)


def _trim_fraction(micros: int) -> str:
    s = str(micros).rjust(6, "0").rstrip("0")
    return f".{s}" if s else ""


def convert(v: Any, t: Any) -> Any:
    """A value of DuckDB type t as getRowObjectsJson gives it."""
    if v is None:
        return None
    kind = t.id
    if kind == "decimal":
        scale = dict(t.children)["scale"]
        return format(Decimal(v), f".{scale}f")
    if kind in WIDE_INTS:
        return str(v)
    if kind in ("double", "float"):
        f = float(v)
        if math.isfinite(f):
            return f
        return "NaN" if math.isnan(f) else ("Infinity" if f > 0 else "-Infinity")
    if kind == "list" or kind == "array":
        child = t.children[0][1]
        return [convert(x, child) for x in v]
    if kind == "struct":
        types = dict(t.children)
        return {k: convert(x, types[k]) for k, x in v.items()}
    if kind == "map":
        kt, vt = dict(t.children)["key"], dict(t.children)["value"]
        return [{"key": convert(k, kt), "value": convert(x, vt)} for k, x in zip(v["key"], v["value"], strict=False)]
    if kind == "interval" and isinstance(v, timedelta):
        return {"months": 0, "days": v.days, "micros": str(v.seconds * 1_000_000 + v.microseconds)}
    # Inside a list or struct, temporal values are written here as DuckDB writes them.
    if isinstance(v, datetime):
        return f"{v.year:04d}-{v.month:02d}-{v.day:02d} {v.hour:02d}:{v.minute:02d}:{v.second:02d}{_trim_fraction(v.microsecond)}"  # noqa: E501
    if isinstance(v, date):
        return f"{v.year:04d}-{v.month:02d}-{v.day:02d}"
    if isinstance(v, time):
        return f"{v.hour:02d}:{v.minute:02d}:{v.second:02d}{_trim_fraction(v.microsecond)}"
    if isinstance(v, (bytes, bytearray, memoryview)):
        return bytes(v).decode("latin-1")
    return v


class Engine:
    def __init__(self) -> None:
        self.con: Any = None

    def init(self, m: dict[str, Any]) -> dict[str, Any]:
        con = duckdb.connect(
            ":memory:", config={"autoinstall_known_extensions": False, "autoload_known_extensions": False}
        )
        # In this order: a query bigger than memory spills to the system temp folder, never
        # the app folder, and only so far; the folder can no longer be chosen once outside
        # access is off, and nothing at all once the settings are locked.
        temp = os.path.join(tempfile.gettempdir(), "agent-studio-duckdb").replace("'", "''")
        for setting in (
            f"set temp_directory = '{temp}'",
            "set max_temp_directory_size = '1GiB'",
            "set memory_limit = '512MB'",
            "set threads = 2",
            "set TimeZone = 'UTC'",
            "set enable_external_access = false",
            "set lock_configuration = true",
        ):
            con.execute(setting)
        for t in m["tables"]:
            # Loaded as text, then cast once into the typed table the agent sees.
            stage = "__load_" + t["table"]
            cols = t["columns"]
            con.execute(
                f"create table {quote(stage)} (row_no integer, "
                + ", ".join(f"{quote(c['name'])} varchar" for c in cols)
                + ")"
            )
            rows = t["rows"]
            if rows:
                columns = [list(range(1, len(rows) + 1))] + [[r[j] for r in rows] for j in range(len(cols))]
                con.execute(
                    f"insert into {quote(stage)} select "
                    + ", ".join(["unnest(cast(? as integer[]))", *("unnest(cast(? as varchar[]))" for _ in cols)]),
                    columns,
                )
            con.execute(
                f"create table {quote(t['table'])} as select row_no, "
                + ", ".join(f"cast({quote(c['name'])} as {c['type']}) as {quote(c['name'])}" for c in cols)
                + f" from {quote(stage)} order by row_no"
            )
            con.execute(f"drop table {quote(stage)}")
        # The agent's saved steps, in the order they were saved, so one may build on another.
        errors = []
        for v in m["views"]:
            try:
                con.execute(f"create or replace view {quote(v['name'])} as {v['sql']}")
            except Exception as e:  # noqa: BLE001 - reported to the agent
                errors.append(v["name"] + ": " + message(e).split("\n")[0])
        self.con = con
        return {"viewErrors": errors}

    def select(self, sql: str) -> dict[str, Any]:
        # Run as given first: its errors, and the columns it gives, are the query's own.
        cur = self.con.execute(sql)
        names = [d[0] for d in cur.description]
        types = [d[1] for d in cur.description]
        if any(t.id in AS_TEXT for t in types):
            # Dates and times are written by DuckDB itself, as the Next.js engine shows them.
            aliases = [f"_c{i}" for i in range(len(names))]
            exprs = [f"cast({a} as varchar)" if t.id in AS_TEXT else a for a, t in zip(aliases, types, strict=True)]
            out = self.con.execute(f"select {', '.join(exprs)} from ({sql}) as w({', '.join(aliases)})").fetchall()
        else:
            out = cur.fetchall()
        rows = []
        for r in out:
            obj: dict[str, Any] = {}
            for n, t, v in zip(names, types, r, strict=True):
                obj[n] = v if t.id in AS_TEXT else convert(v, t)
            rows.append(obj)
        return {"fields": names, "rows": rows}


def main() -> None:
    engine = Engine()
    out = sys.stdout
    out.write(json.dumps({"ready": True}) + "\n")
    out.flush()
    for line in sys.stdin:
        m = json.loads(line)
        try:
            answer = engine.init(m) if m["op"] == "init" else engine.select(m["sql"])
            answer["id"] = m["id"]
        except Exception as e:  # noqa: BLE001 - every failure is the agent's to read
            answer = {"id": m.get("id"), "error": message(e)}
        out.write(json.dumps(answer, ensure_ascii=False) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
