"""A presented result on a real database: reading it (tidied, with the run and agent it
came from), downloading it as Excel, PDF or PowerPoint (recorded in the audit trail),
and another workspace's result reading as not found. What the files hold is checked
against the Next.js code in test_deliverable_files.py."""

import io
import json

import pytest
from pypdf import PdfReader

from tests.conftest import PASSWORD, needs_db

pytestmark = needs_db

SPEC = {
    "title": "AP payment run check — 7 Oct",
    "currency": "INR",
    "generatedAt": "2026-10-07T09:05:03.000Z",
    "kpis": [{"label": "Held", "value": 3, "format": "integer", "tone": "bad"}],
    "tables": [{"title": "Invoices", "rows": [{"invoice_no": "INV-1", "amount": 1250.5}]}],
}


@pytest.fixture
async def ws(api, seed):
    ann = await seed.person("Ann", owns="Acme Finance")
    zed = await seed.person("Zed", owns="Zed Ltd")
    agent_id, run_id = await seed.agent_with_run(ann["org"], run_status="completed")
    (row,) = await seed.sql(
        """insert into deliverables (org_id, run_id, agent_id, spec)
           values (cast(:o as uuid), cast(:r as uuid), cast(:a as uuid), cast(:s as jsonb)) returning id::text""",
        o=ann["org"], r=run_id, a=agent_id, s=json.dumps(SPEC),
    )  # fmt: skip

    def as_(person):
        class _C:
            async def __aenter__(self):
                self.ctx = api()
                client = await self.ctx.__aenter__()
                r = await client.post("/api/auth/login", json={"email": person["email"], "password": PASSWORD})
                assert r.status_code == 200
                return client

            async def __aexit__(self, *exc):
                await self.ctx.__aexit__(*exc)

        return _C()

    yield {"ann": ann, "zed": zed, "as": as_, "id": row[0], "run": run_id, "agent": agent_id}
    await seed.sql("delete from deliverables where org_id = cast(:o as uuid)", o=ann["org"])


async def test_reading_a_result(ws):
    async with ws["as"](ws["ann"]) as client:
        r = (await client.get(f"/api/deliverables/{ws['id']}")).json()
        bad = await client.get("/api/deliverables/not-an-id")
        dashes = await client.get("/api/deliverables/" + "-" * 36)
    async with ws["as"](ws["zed"]) as client:
        other = await client.get(f"/api/deliverables/{ws['id']}")
    assert (r["id"], r["run_id"], r["agent_id"], r["agent_name"]) == (ws["id"], ws["run"], ws["agent"], "Test agent")
    assert r["created_at"].endswith("Z")
    spec = r["spec"]
    assert (spec["title"], spec["currency"], spec["charts"], spec["findings"]) == (SPEC["title"], "INR", [], [])
    # The database keeps an object's keys shorter first, so "amount" leads, for Next.js too.
    assert spec["tables"][0]["columns"] == [
        {"key": "amount", "label": "Amount", "format": "currency"},
        {"key": "invoice_no", "label": "Invoice no", "format": "text"},
    ]
    assert (bad.status_code, bad.json()) == (404, {"error": "Not found"})
    assert dashes.status_code == 404 and other.status_code == 404


async def test_downloading_a_result(ws, seed):
    async with ws["as"](ws["ann"]) as client:
        got = {fmt: await client.get(f"/api/deliverables/{ws['id']}/{fmt}") for fmt in ("xlsx", "pdf", "pptx")}
        unknown = await client.get(f"/api/deliverables/{ws['id']}/docx")
    async with ws["as"](ws["zed"]) as client:
        other = await client.get(f"/api/deliverables/{ws['id']}/pdf")

    assert got["xlsx"].headers["content-type"] == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    assert got["pdf"].headers["content-type"] == "application/pdf"
    assert (
        got["pptx"].headers["content-type"].startswith("application/vnd.openxmlformats-officedocument.presentationml")
    )
    for fmt, r in got.items():
        assert r.headers["content-disposition"] == f'attachment; filename="AP-payment-run-check-7-Oct.{fmt}"'
        assert r.headers["cache-control"] == "no-store"
    assert got["xlsx"].content[:2] == b"PK" and got["pptx"].content[:2] == b"PK"
    text = PdfReader(io.BytesIO(got["pdf"].content)).pages[0].extract_text()
    assert "AP payment run check" in text and "INR 1,250.50" in text
    assert (unknown.status_code, unknown.text) == (404, "Not found")
    assert (other.status_code, other.text) == (404, "Not found")
    trail = await seed.sql(
        "select action, entity, entity_id, detail from audit_events where org_id = cast(:o as uuid)"
        " and action like 'Downloaded result%' order by id",
        o=ws["ann"]["org"],
    )
    assert [(t.action, t.entity, t.entity_id) for t in trail] == [
        (f"Downloaded result as {label}", "run", ws["run"]) for label in ("Excel", "PDF", "PowerPoint")
    ]
    assert trail[0].detail == {"deliverable": ws["id"], "title": SPEC["title"]}
