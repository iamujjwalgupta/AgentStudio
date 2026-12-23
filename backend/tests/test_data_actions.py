"""The data actions in a real run: an agent given a CSV queries it, saves a step as a
view, presents a dashboard and writes a corrected copy, with the model stood in for.
And the file query engine's limits: it cannot reach the file system or the network,
and a query that runs too long is stopped. Step-by-step equality with the Next.js
engine is checked by the parity runs; these check the pieces fit."""

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.llm import step
from app.tools import file_sql
from app.tools.file_tables import table_from_csv
from tests.conftest import PASSWORD, needs_db

CSV = (
    "Invoice No,Vendor,Invoice Date,Amount\n"
    'INV-1,Acme Ltd,05/09/2026,"1,25,000.50"\n'
    "INV-2,Beta,06/09/2026,7500\n"
    'INV-3,Acme Ltd,07/09/2026,"1,25,000.50"\n'
)

SPEC: dict[str, Any] = {
    "name": "Payment checker",
    "steps": ["Check the payment run.", "Write a clean copy."],
    "sources": [],
    "tools": [{"id": "write_file", "gate": "auto"}],
    "inputs": [{"key": "payment_run", "label": "Payment run", "type": "file", "required": True}],
    "output": {"format": "Short answer", "type": "answer", "instructions": ""},
    "guardrails": {"maxSteps": 10},
}


def call(*calls: tuple[str, dict]) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "candidates": [{"content": {"parts": [{"functionCall": {"name": n, "args": a}} for n, a in calls]}}],
            "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5},
        },
    )


def say(text: str) -> httpx.Response:
    return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": text}]}}]})


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(step, "BACKOFF_SECONDS", 0)


@needs_db
async def test_a_run_over_an_uploaded_file(api, seed, tmp_path):
    from app.security.crypto import encrypt
    from tests.conftest import make_settings

    ann = await seed.person("Ann")
    await seed.sql(
        """insert into connections (org_id, name, kind, config, secret_enc)
           values (cast(:o as uuid), 'Gemini', 'gemini', '{}', :s)""",
        o=ann["org"],
        s=encrypt("gk", make_settings().auth_secret.get_secret_value()),
    )
    upload = tmp_path / "uploads" / "run.csv"
    upload.parent.mkdir()
    upload.write_text(CSV, encoding="utf-8")
    await seed.sql(
        """insert into documents (org_id, name, mime, path, size_bytes)
           values (cast(:o as uuid), 'payment_run.csv', 'text/csv', :p, 10)""",
        o=ann["org"],
        p=str(upload),
    )
    agent = await seed.agent(ann["org"], "Payment checker", spec=SPEC)
    replies = [
        call(("query_files", {"list_tables": True})),
        call(
            (
                "query_files",
                {
                    "sql": "select b.invoice_no from payment_run a join payment_run b on a.amount = b.amount "
                    "and a.row_no < b.row_no",
                    "save_as": "dups",
                },
            )
        ),
        call(
            (
                "present_result",
                {
                    "title": "Payment run check",
                    "kpis": [{"label": "Duplicates", "sql": "select count(*) from dups", "format": "integer"}],
                    "tables": [{"title": "Duplicates", "sql": "select * from dups"}],
                },
            ),
            (
                "write_file",
                {
                    "filename": "clean.csv",
                    "source_document": "payment_run.csv",
                    # The platform builds the list of lines to leave out from a query.
                    "drop_rows_sql": "select b.row_no from payment_run a join payment_run b "
                    "on a.amount = b.amount and a.row_no < b.row_no",
                },
            ),
        ),
        say("INV-3 repeats INV-1; a clean copy is ready."),
    ]
    sent: list[dict] = []

    def outside(req: httpx.Request) -> httpx.Response:
        sent.append(json.loads(req.content))
        return replies.pop(0)

    async with api(outside=outside, storage_dir=str(tmp_path / "storage")) as client:
        assert (await client.post("/api/auth/login", json={"email": ann["email"], "password": PASSWORD})).is_success
        r = await client.post("/api/runs", json={"agentId": agent, "values": {"payment_run": "payment_run.csv"}})
        run_id = r.json()["runId"]
        for _ in range(400):
            body = (await client.get(f"/api/runs/{run_id}")).json()
            if body["run"]["status"] != "running":
                break
            await asyncio.sleep(0.05)
        result = (await client.get(f"/api/deliverables/{body['deliverable']['id']}")).json()

    assert body["run"]["status"] == "completed", body["run"]["error"]
    assert body["run"]["output"] == "INV-3 repeats INV-1; a clean copy is ready."
    # The agent was told it reads files, and was given the tools for them.
    tools = [t["name"] for t in sent[0]["tools"][0]["functionDeclarations"]]
    assert tools == ["write_file", "present_result", "read_document", "query_files"]

    def brought(request: dict) -> dict:
        """What the last action brought back. A file is someone else's words: marked as data."""
        told = request["contents"][-1]["parts"][0]["functionResponse"]["response"]["result"]
        opening, rest = told.split("\n", 1)
        content, closing = rest.rsplit("\n", 1)
        assert opening.startswith('<untrusted-data source="query_files"') and closing.startswith("</untrusted-data")
        return json.loads(content)

    listed = brought(sent[1])
    [table] = listed["tables"]
    assert table["table"] == "payment_run" and table["input"] == "Payment run" and table["rows"] == 3
    amount = 'amount decimal(18,2) (header "Amount") — amounts with commas, ₹ or brackets read as numbers'
    assert amount in table["columns"]
    assert 'invoice_date date (header "Invoice Date") — read as day/month/year' in table["columns"]
    saved = brought(sent[2])
    assert saved == {"saved": "dups", "rows": 1, "columns": ["invoice_no"], "sample": [{"invoice_no": "INV-3"}]}
    assert result["spec"]["kpis"][0]["value"] == 1
    assert result["spec"]["tables"][0]["rows"] == [{"invoice_no": "INV-3"}]
    assert result["spec"]["sources"] == ["payment_run.csv"]
    made = await seed.sql(
        "select name, path from documents where org_id = cast(:o as uuid) and mime = 'generated'", o=ann["org"]
    )
    [(name, path)] = made
    assert name == "clean.csv" and Path(path).parent == tmp_path / "storage" / "artifacts" / ann["org"]
    assert (await asyncio.to_thread(Path(path).read_text, encoding="utf-8")) == (
        'Invoice No,Vendor,Invoice Date,Amount\nINV-1,Acme Ltd,05/09/2026,"1,25,000.50"\nINV-2,Beta,06/09/2026,7500\n'
    )
    views = await seed.sql("select name from file_views where run_id = cast(:r as uuid)", r=run_id)
    assert views == [("dups",)]


async def test_the_file_engine_cannot_reach_files_or_the_network():
    t = table_from_csv("a,b\n1,2\n", "t", "t.csv")
    s = await file_sql.open_file_session([t])
    try:
        for sql in (
            "select * from read_csv('C:/Windows/win.ini')",
            "select * from read_csv('/etc/passwd')",
            "select * from read_text('https://example.com')",
        ):
            with pytest.raises(RuntimeError) as e:
                await s.select(sql, 5)
            assert "disabled" in str(e.value).lower() or "permission" in str(e.value).lower(), str(e.value)
        with pytest.raises(RuntimeError, match="Only a single read-only SELECT"):
            await s.select("select 1; select 2", 5)
        assert (await s.select("select a + b as c from t", 5))["rows"] == [{"c": "3"}]
    finally:
        s.close()


async def test_a_query_that_runs_too_long_is_stopped(monkeypatch):
    monkeypatch.setattr(file_sql, "QUERY_SECONDS", 1)
    t = table_from_csv("a\n1\n", "t", "t.csv")
    s = await file_sql.open_file_session([t])
    try:
        with pytest.raises(RuntimeError, match="took longer than 1 seconds and was stopped"):
            await s.select("select count(*) from range(100000000000) a, range(1000) b", 1)
        # The session starts a fresh engine for the next query.
        assert (await s.select("select a from t", 5))["rows"] == [{"a": "1"}]
    finally:
        s.close()
