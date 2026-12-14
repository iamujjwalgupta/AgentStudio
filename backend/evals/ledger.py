# ruff: noqa: E501 - the ledger schema is quoted as pg_dump shows it
"""The AP-duplicate suite's ledger: the database agent B works on, made from a committed
fixture so the suite replays anywhere (CI included) with no copy of the real `ap_demo`.

    uv run python -m evals.ledger --export     # rewrite ledger.sql from the local ap_demo_test

The ledger is `ap_demo_test` on the test database's server, the disposable copy Phase 0
used (phase0/setup_lighthouse.py); it is created where the server has none (a fresh CI
database). Before each case its three tables are made again from `suites/ap_duplicate/
ledger.sql`, checked against `ledger-baseline.json` (the same checksums Phase 0 recorded),
and given the case's starting state (`ledger-states.json`); after it, they are made again,
so a local copy is left at its baseline. Nothing else on the server is touched.

**Made again, not just cleared of holds, then analysed:** a query without ORDER BY returns
rows in the order its plan reads them, and that order depends on where rows lie on disk
(every hold set or removed moves one) and on the tables' statistics (which pick the plan).
A ledger loaded fresh lies the same way on every server; ANALYZE right after reads every
row of tables this small, so the statistics are exact; and autovacuum is off for the three
tables, so nothing re-analyses them during a case. The database is created with the C
collation, so text sorts the same on Windows and Linux. Such a query then answers the same
in every replay, and in CI as on the machine that recorded it, given the same Postgres
major version (the recordings were made on 18, and the CI evals job runs 18).

**The ledger's clock is pinned for the agent's connection.** A hold sets `held_at` to the
time (`now()`, `current_timestamp`), and the write's result (that row) goes back to the
model, so an unpinned clock would make every replayed request differ from its recording.
The connection the workspace hands the agent carries `evals.clock` = CLOCK (the payment
run's date) and time zone UTC wherever the server runs; a trigger on `invoices` sets any
`held_at` that connection writes to CLOCK, and schema `evals_clock`, ahead of pg_catalog on
its search path, answers `now()` with CLOCK. No other connection sees any of it; the
trigger and the schema are dropped after each case.
"""

import argparse
import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import asyncpg
from sqlalchemy.engine import URL, make_url

from evals.cases import SUITES

LEDGER_DB = "ap_demo_test"
FIXTURE = SUITES / "ap_duplicate" / "ledger.sql"
BASELINE = SUITES / "ap_duplicate" / "ledger-baseline.json"
STATES = SUITES / "ap_duplicate" / "ledger-states.json"
CONNECTION_NAME = f"AP Ledger ({LEDGER_DB})"  # as Phase 0 named it: the agent sees it in tool results
_LOCK = 0x4C454447  # "LEDG": one eval process on the ledger at a time
CLOCK = "2026-10-07T12:00:00Z"  # now() on the agent's connection
_CLOCK_SCHEMA = "evals_clock"
_TABLES = (("vendors", "vendor_id"), ("invoices", "invoice_id"), ("payments", "payment_id"))

# ap_demo_test's schema, as pg_dump shows it (comments included: the agent can read them).
SCHEMA = """\
create table vendors (
    vendor_id text not null primary key,
    name text not null,
    gstin text not null,
    city text,
    category text,
    payment_terms_days integer not null,
    bank_account_last4 text,
    created_on date default '2025-04-01'::date not null,
    is_active boolean default true not null
);
create table invoices (
    invoice_id integer not null primary key,
    vendor_id text not null references vendors(vendor_id),
    invoice_number text not null,
    invoice_date date not null,
    received_date date not null,
    amount numeric(14,2) not null,
    currency text default 'INR'::text not null,
    po_number text,
    description text,
    status text not null,
    payment_hold boolean default false not null,
    hold_reason text,
    held_at timestamp with time zone,
    constraint invoices_status_check check ((status = any (array['posted'::text, 'approved'::text, 'paid'::text])))
);
comment on table invoices is 'Supplier invoices. status: posted (booked), approved (cleared for payment run), paid. payment_hold stops an invoice from the next payment run.';
comment on column invoices.payment_hold is 'True keeps the invoice out of payment runs until AP releases it.';
create table payments (
    payment_id integer not null primary key,
    invoice_id integer not null references invoices(invoice_id),
    paid_date date not null,
    amount numeric(14,2) not null,
    method text not null,
    bank_reference text not null
);
create sequence payments_payment_id_seq as integer start with 1 increment by 1 no minvalue no maxvalue cache 1;
alter sequence payments_payment_id_seq owned by payments.payment_id;
alter table only payments alter column payment_id set default nextval('payments_payment_id_seq'::regclass);
"""


_CLOCK_SQL = f"""
create schema if not exists {_CLOCK_SCHEMA};
create or replace function {_CLOCK_SCHEMA}.now() returns timestamptz
  language sql stable as $$ select timestamptz '{CLOCK}' $$;
create or replace function {_CLOCK_SCHEMA}.pin_held_at() returns trigger language plpgsql as $$
begin
  if current_setting('evals.clock', true) is not null
     and new.held_at is not null
     and (tg_op = 'INSERT' or new.held_at is distinct from old.held_at) then
    new.held_at := current_setting('evals.clock')::timestamptz;
  end if;
  return new;
end $$;
drop trigger if exists evals_clock_held_at on public.invoices;
create trigger evals_clock_held_at before insert or update on public.invoices
  for each row execute function {_CLOCK_SCHEMA}.pin_held_at();
"""


def ledger_dsn(url: str | URL, clock: bool = False) -> str:
    """A plain postgresql:// DSN (asyncpg) for the ledger, on the test database's server;
    with `clock`, one whose sessions read now() from the pinned clock (asyncpg sends the
    DSN's other parameters as server settings)."""
    u = make_url(url) if isinstance(url, str) else url
    if u.database == "agent_studio":
        raise SystemExit("Refusing: that is the real database's server URL, not the test database's.")
    u = u.set(drivername="postgresql", database=LEDGER_DB, query={})
    if clock:
        u = u.set(query={"search_path": f"{_CLOCK_SCHEMA},public,pg_catalog", "TimeZone": "UTC", "evals.clock": CLOCK})
    return u.render_as_string(hide_password=False)


async def checksums(conn: asyncpg.Connection) -> dict[str, str]:
    """md5 of each table's rows in key order (phase0/setup_lighthouse.ledger_checksums)."""
    return {t: await conn.fetchval(f"select md5(string_agg(t::text, '|' order by {k})) from {t} t") for t, k in _TABLES}


def holds_of(state: str) -> list[dict[str, Any]]:
    if state == "baseline":
        return []
    return list(json.loads(STATES.read_text(encoding="utf-8"))[state]["holds"])


async def _ensure(url: str | URL) -> None:
    """Creates the ledger database where the server has none (its tables come from _rebuild),
    with the C collation; refuses one with any other."""
    u = make_url(url) if isinstance(url, str) else url
    admin = await asyncpg.connect(u.set(drivername="postgresql").render_as_string(hide_password=False))
    try:
        collate = await admin.fetchval("select datcollate from pg_database where datname = $1", LEDGER_DB)
        if collate is None:
            await admin.execute(
                f"""create database "{LEDGER_DB}" template template0 encoding 'UTF8' lc_collate 'C' lc_ctype 'C'"""
            )
        elif collate != "C":
            raise RuntimeError(
                f"{LEDGER_DB} sorts text by {collate!r}, not 'C', so its answers would differ between "
                f"machines. Drop it (it is a disposable copy) and the harness makes it again."
            )
    finally:
        await admin.close()


async def _rebuild(dsn: str) -> None:
    """The ledger's tables made again from the fixture, and checked against the baseline."""
    conn = await asyncpg.connect(dsn)
    try:
        async with conn.transaction():
            await conn.execute(f"drop schema if exists {_CLOCK_SCHEMA} cascade")
            await conn.execute("drop table if exists payments, invoices, vendors cascade")
            await conn.execute(FIXTURE.read_text(encoding="utf-8"))
            for table, _ in _TABLES:
                await conn.execute(f"alter table {table} set (autovacuum_enabled = false)")
                await conn.execute(f"analyze {table}")
            sums = await checksums(conn)
            if sums != json.loads(BASELINE.read_text(encoding="utf-8"))["checksums"]:
                raise RuntimeError(f"ledger.sql does not load to ledger-baseline.json's checksums: {sums}")
    finally:
        await conn.close()


@asynccontextmanager
async def ledger(url: str | URL, state: str) -> AsyncIterator[str]:
    """The ledger at a case's starting state, held for the case; yields the DSN the agent's
    connection uses (clock pinned). Made again after, without the clock, so a local
    ap_demo_test is left at its baseline."""
    await _ensure(url)
    dsn = ledger_dsn(url)
    lock = await asyncpg.connect(dsn)
    try:
        await lock.execute("select pg_advisory_lock($1)", _LOCK)
        await _rebuild(dsn)
        conn = await asyncpg.connect(dsn)
        try:
            await conn.execute(_CLOCK_SQL)
            for h in holds_of(state):
                await conn.execute(
                    """update invoices set payment_hold = true, hold_reason = $2,
                              held_at = cast($3::text as timestamptz)
                        where invoice_id = $1""",
                    h["invoiceId"],
                    h["reason"],
                    h.get("heldAt"),
                )
        finally:
            await conn.close()
        yield ledger_dsn(url, clock=True)
    finally:
        try:
            await _rebuild(dsn)  # drops the clock schema and its trigger too
        finally:
            await lock.close()  # releases the advisory lock


async def export(url: str | URL) -> dict[str, Any]:
    """Writes ledger.sql from the local ledger, holds removed, and checks the result loads
    to the baseline's checksums (in a scratch schema of the same ledger, dropped after)."""
    conn = await asyncpg.connect(ledger_dsn(url))
    try:
        lines = ["-- Generated by `python -m evals.ledger --export` from ap_demo_test (payment holds removed).", ""]
        lines.append(SCHEMA)
        counts = {}
        for table, key in _TABLES:
            cols = [r["column_name"] for r in await conn.fetch(
                """select column_name from information_schema.columns
                    where table_schema = 'public' and table_name = $1 order by ordinal_position""",
                table,
            )]  # fmt: skip
            values = [
                ("'false'" if c == "payment_hold" else "'null'")  # SQL text: the literal words
                if table == "invoices" and c in ("payment_hold", "hold_reason", "held_at")
                else f"quote_nullable(t.{c})"
                for c in cols
            ]
            rows = await conn.fetch(
                f"select concat_ws(', ', {', '.join(values)}) as v from {table} t order by {key}"  # noqa: S608
            )
            counts[table] = len(rows)
            lines.append(f"insert into {table} ({', '.join(cols)}) values")
            lines.append(",\n".join(f"({r['v']})" for r in rows) + ";")
        lines.append("select setval('payments_payment_id_seq', (select max(payment_id) from payments));")
        sql = "\n".join(lines) + "\n"
        # Load it where it cannot touch the ledger's own tables, and compare.
        await conn.execute("drop schema if exists ledger_export_check cascade; create schema ledger_export_check")
        try:
            async with conn.transaction():
                await conn.execute("set local search_path = ledger_export_check")
                await conn.execute(sql)
                sums = await checksums(conn)
        finally:
            await conn.execute("drop schema if exists ledger_export_check cascade")
    finally:
        await conn.close()
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    if sums != baseline["checksums"] or counts != baseline["rows"]:
        raise SystemExit(f"The export does not load to the baseline: {sums} {counts}")
    with FIXTURE.open("w", encoding="utf-8", newline="\n") as f:
        f.write(sql)
    return {"rows": counts, "checksums": sums, "bytes": len(sql.encode("utf-8"))}


def main() -> None:
    from tests.conftest import TEST_DATABASE_URL

    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--export", action="store_true", required=True)
    p.parse_args()
    if not TEST_DATABASE_URL:
        raise SystemExit("Set TEST_DATABASE_URL to a test database.")
    print(json.dumps(asyncio.run(export(TEST_DATABASE_URL))))


if __name__ == "__main__":
    main()
