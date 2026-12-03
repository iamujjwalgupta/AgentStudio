"""Documents (upload, list, download) and the run form's read of an agent, on a real
database. Answers as the Next.js routes give them."""

import pytest

from tests.conftest import PASSWORD, needs_db

pytestmark = needs_db

SPEC = {
    "name": "Checker",
    "purpose": "Check the run.",
    "steps": ["Check."],
    "inputs": [
        {"key": "payment_run", "label": "Payment run file", "type": "file", "required": True, "accept": ["csv"]},
        {"label": "Cut-off date"},
    ],
}


@pytest.fixture
async def signed_in(api, seed, tmp_path):
    ann = await seed.person("Ann")

    class _C:
        async def __aenter__(self):
            self.ctx = api(storage_dir=str(tmp_path / "storage"))
            client = await self.ctx.__aenter__()
            await client.post("/api/auth/login", json={"email": ann["email"], "password": PASSWORD})
            return client

        async def __aexit__(self, *exc):
            await self.ctx.__aexit__(*exc)

    return ann, _C(), tmp_path


async def test_upload_list_and_download(signed_in, seed):
    ann, ctx, tmp_path = signed_in
    zed = await seed.person("Zed")
    async with ctx as client:
        r = await client.post("/api/documents", files={"file": ("../Q3 run?.csv", b"a,b\n1,2\n", "text/csv")})
        assert r.status_code == 200
        doc = r.json()["document"]
        assert doc["name"] == "Q3 run_.csv" and doc["size_bytes"] == 8
        listed = (await client.get("/api/documents")).json()["documents"]
        assert [(d["id"], d["name"], d["mime"]) for d in listed] == [(doc["id"], "Q3 run_.csv", "text/csv")]
        got = await client.get(f"/api/documents/{doc['id']}")
        assert got.content == b"a,b\n1,2\n" and got.headers["content-type"].startswith("text/csv")
        assert got.headers["content-disposition"].startswith('attachment; filename="Q3 run_.csv"')
        assert (await client.post("/api/documents", files={})).json() == {"error": "Choose a file to upload."}
        for missing in ("nope", "00000000-0000-0000-0000-000000000000"):
            r = await client.get(f"/api/documents/{missing}")
            assert (r.status_code, r.json()) == (404, {"error": "Not found"})
    [(path,)] = await seed.sql("select path from documents where id = cast(:d as uuid)", d=doc["id"])
    assert path.startswith(str(tmp_path / "storage" / "uploads" / ann["org"]))
    trail = await seed.sql("select action, detail from audit_events where entity_id = :d", d=doc["id"])
    assert trail == [("Uploaded document", {"name": "Q3 run_.csv", "bytes": 8})]
    # Another workspace's document reads as not found.
    [(theirs,)] = await seed.sql(
        "insert into documents (org_id, name, path) values (cast(:o as uuid), 'x.csv', :p) returning id::text",
        o=zed["org"],
        p=path,
    )
    async with ctx as client:
        assert (await client.get(f"/api/documents/{theirs}")).status_code == 404


async def test_the_run_form_reads_the_published_version(signed_in, seed):
    ann, ctx, _ = signed_in
    published = await seed.agent(ann["org"], "Checker", spec=SPEC)
    draft = await seed.agent(ann["org"], "Draft", status="draft", spec={**SPEC, "purpose": "Draft purpose"})
    async with ctx as client:
        form = (await client.get(f"/api/agents/{published}/run-form")).json()
        assert (form["agentName"], form["published"], form["spec"]["purpose"]) == ("Checker", True, "Check the run.")
        # Completed from the defaults, as the Next.js page completed it.
        assert form["spec"]["guardrails"]["maxSteps"] == 12
        assert [(i["key"], i["type"], i["required"]) for i in form["inputs"]] == [
            ("payment_run", "file", True),
            ("cut_off_date", "date", False),
        ]
        assert (await client.get(f"/api/agents/{draft}/run-form")).json()["published"] is False
        r = await client.get("/api/agents/not-an-id/run-form")
        assert (r.status_code, r.json()) == (404, {"error": "Not found"})
