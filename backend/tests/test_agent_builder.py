"""The agent page's data and the builder's routes on a real database: what the page is
given, saving and publishing, who may publish, and drafting a brief without a
workspace AI key. Answers are compared with the Next.js routes by the parity runs;
these check the pieces fit."""

import json

import pytest

from tests.conftest import PASSWORD, needs_db

pytestmark = needs_db

SPEC = {
    "name": "Payment checker",
    "archetype": "analyst",
    "purpose": "Check runs.",
    "steps": ["Read the run."],
    "tools": [{"id": "sql_query", "gate": "auto"}],
    "trigger": {"type": "manual"},
}


@pytest.fixture
async def ws(api, seed):
    ann = await seed.person("Ann", owns="Acme")
    bob = await seed.person("Bob")
    await seed.join(bob["id"], ann["org"], "builder")
    await seed.sql(
        "update users set active_org_id = cast(:o as uuid) where id = cast(:u as uuid)", o=ann["org"], u=bob["id"]
    )
    agent = await seed.agent(ann["org"], "Payment checker", status="draft", spec=SPEC, owner_id=bob["id"])
    other = await seed.agent(ann["org"], "Vendor checker", spec=SPEC)
    await seed.connection(ann["org"], "AP Ledger", "postgres")
    await seed.connection(ann["org"], "Gemini", "gemini")

    def as_(person):
        class _C:
            async def __aenter__(self):
                self.ctx = api()
                client = await self.ctx.__aenter__()
                await client.post("/api/auth/login", json={"email": person["email"], "password": PASSWORD})
                return client

            async def __aexit__(self, *exc):
                await self.ctx.__aexit__(*exc)

        return _C()

    return {"ann": ann, "bob": bob, "agent": agent, "other": other, "as": as_}


async def test_the_page_data(ws):
    async with ws["as"](ws["bob"]) as client:
        r = await client.get(f"/api/agents/{ws['agent']}/page")
        page = r.json()
        assert (await client.get("/api/agents/not-an-id/page")).status_code == 404
    assert r.status_code == 200
    assert page["agentId"] == ws["agent"] and page["status"] == "draft" and page["publishedVer"] is None
    # The draft, completed from the defaults.
    assert page["initialSpec"]["name"] == "Payment checker" and page["initialSpec"]["guardrails"]["maxSteps"] == 12
    # Actions a person may grant: not the ones the runtime adds by itself.
    ids = [t["id"] for t in page["tools"]]
    assert "sql_query" in ids and "present_result" not in ids and "load_skill" not in ids
    # Data sources, never the model key.
    assert [c["name"] for c in page["connections"]] == ["AP Ledger"]
    assert [a["name"] for a in page["workspaceAgents"]] == ["Vendor checker"]
    # Bob builds: he may not publish, and he may delete his own unpublished draft.
    assert page["canPublish"] is False and page["canDelete"] is True
    assert page["meta"]["runCount"] == 0 and page["meta"]["pendingApprovals"] == 0
    assert isinstance(page["updatedAt"], str) and page["updatedAt"].endswith("Z")


async def test_saving_and_publishing(ws, seed):
    spec = {**SPEC, "skills": ["not-a-skill"], "name": "AP checker"}
    async with ws["as"](ws["bob"]) as client:
        r = await client.patch(f"/api/agents/{ws['agent']}", json={"spec": spec})
        assert r.status_code == 200 and r.json()["agent"]["name"] == "AP checker"
        # A skill the workspace does not own is dropped, not refused.
        assert r.json()["agent"]["draft_spec"]["skills"] == []
        r = await client.post(f"/api/agents/{ws['agent']}/publish", json={})
        assert (r.status_code, r.json()) == (
            403,
            {"error": "Only the workspace owner and admins can publish an agent."},
        )
    async with ws["as"](ws["ann"]) as client:
        r = await client.post(f"/api/agents/{ws['agent']}/publish", json={"note": "Ready"})
        body = r.json()
    # Every agent needs a model key that works; the test workspace's Gemini connection has none.
    assert r.status_code == 400 and "Gemini" in body["error"]
    [(status,)] = await seed.sql("select status from agents where id = cast(:a as uuid)", a=ws["agent"])
    assert status == "draft"
    trail = await seed.sql("select action, detail from audit_events where entity_id = :a order by at", a=ws["agent"])
    assert trail == [("Saved draft", {"name": "AP checker"})]


async def test_publishing_numbers_after_the_highest_version_kept(ws, seed, monkeypatch):
    # Phase 0's test copy of agent B: reset to v1 live with a v2 still saved; publishing as v2 failed.
    from app.repositories import agent_edit

    async def passes(*_: object, **__: object) -> list[str]:
        return []

    monkeypatch.setattr(agent_edit, "publish_checks", passes)
    await seed.sql(
        """insert into agent_versions (agent_id, version, spec, created_by)
           values (cast(:a as uuid), 2, cast(:s as jsonb), cast(:u as uuid))""",
        a=ws["other"],
        s=json.dumps(SPEC),
        u=ws["ann"]["id"],
    )
    await seed.sql("update agents set published_ver = 1 where id = cast(:a as uuid)", a=ws["other"])
    async with ws["as"](ws["ann"]) as client:
        r = await client.post(f"/api/agents/{ws['other']}/publish", json={"note": "Word report"})
    assert r.status_code == 200 and r.json()["version"] == 3
    versions = await seed.sql(
        "select version from agent_versions where agent_id = cast(:a as uuid) order by version", a=ws["other"]
    )
    assert versions == [(1,), (2,), (3,)]
    # Versions name their author without cascading: removed here so the workspace can be.
    await seed.sql("delete from agent_versions where agent_id = cast(:a as uuid) and version > 1", a=ws["other"])


async def test_the_new_agent_page_data(ws, seed):
    live = {**SPEC, "brief": "Check vendor payments.", "domain": "Finance · AP (Accounts payable)"}
    await seed.agent(ws["ann"]["org"], "Live AP", spec=live)
    async with ws["as"](ws["bob"]) as client:
        r = await client.get("/api/agents/start")
    assert r.status_code == 200
    body = r.json()
    # Live agents' briefs to start from, labelled with their process.
    assert [(t["name"], t["process"]) for t in body["templates"]] == [("Live AP", "AP")]
    ctx = body["ctx"]
    assert [c["name"] for c in ctx["connections"]] == ["AP Ledger"]
    # Every agent that is not retired, since none is being edited.
    assert sorted(a["name"] for a in ctx["workspaceAgents"]) == ["Live AP", "Payment checker", "Vendor checker"]
    assert ctx["canPublish"] is False and "sql_query" in [t["id"] for t in ctx["tools"]]
    # Nothing is created by opening the page.
    [(n,)] = await seed.sql("select count(*) from agents where org_id = cast(:o as uuid)", o=ws["ann"]["org"])
    assert n == 3


async def test_drafting_a_brief_needs_a_workspace_key(ws):
    async with ws["as"](ws["ann"]) as client:
        r = await client.post("/api/compile", json={"brief": "Find duplicate invoices."})
        assert r.status_code == 500 and "workspace AI key" in r.json()["error"]
        r = await client.post("/api/compile", json={"brief": " "})
        assert (r.status_code, r.json()) == (400, {"error": "Describe the work first."})
        r = await client.post("/api/agents", json={"spec": {"name": "New one"}})
        assert r.status_code == 200 and r.json()["agent"]["name"] == "New one"
        assert json.dumps(r.json())  # plain JSON throughout
