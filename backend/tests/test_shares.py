"""The Shares page's API on a real database: listing offers both ways, accepting,
declining and withdrawing, with the Next.js routes' rules, messages and records."""

import pytest

from app.domain.spec import empty_spec
from tests.conftest import PASSWORD, needs_db

pytestmark = needs_db

SPEC = {
    "name": "Invoice matcher",
    "archetype": "sentinel",
    "purpose": "Match invoices.",
    "steps": ["Read", "Match"],
    "sources": [{"connectionId": "00000000-0000-4000-8000-000000000001"}],
    "skills": ["00000000-0000-4000-8000-000000000002"],
    "tools": [{"id": "sql_query", "gate": "auto"}, {"id": "made_up", "gate": "auto"}],
    "output": {"format": "markdown"},
    "guardrails": {"maxSteps": 7},
}


@pytest.fixture
async def ws(api, seed):
    """Ann (Acme) offers agents to Cat (Cat Co); Bob is a builder at Acme."""
    ann = await seed.person("Ann", owns="Acme Finance")
    cat = await seed.person("Cat", owns="Cat Co")
    bob = await seed.person("Bob")
    await seed.join(bob["id"], ann["org"], "builder")
    await seed.sql(
        "update users set active_org_id = cast(:o as uuid) where id = cast(:u as uuid)", o=ann["org"], u=bob["id"]
    )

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

    async def offer(name="Invoice matcher", spec=SPEC, to=cat, note=""):
        agent = await seed.agent(ann["org"], name, spec={**spec, "name": name})
        async with as_(ann) as client:
            r = await client.post("/api/shares", json={"agentId": agent, "email": to["email"], "note": note})
            assert r.status_code == 200, r.text
        return agent, r.json()["id"]

    return {"ann": ann, "cat": cat, "bob": bob, "as": as_, "offer": offer}


async def audit(seed, org, action):
    return await seed.sql(
        "select actor_name, entity_id, detail from audit_events where org_id = cast(:o as uuid) and action = :a",
        o=org,
        a=action,
    )


async def test_both_sides_see_the_offer(ws):
    agent, share = await ws["offer"](note="for month end")
    async with ws["as"](ws["cat"]) as client:
        cat_view = (await client.get("/api/shares")).json()
        counts = (await client.get("/api/nav-counts")).json()
    async with ws["as"](ws["ann"]) as client:
        ann_view = (await client.get("/api/shares")).json()

    assert cat_view["workspace"] == "Cat Co" and cat_view["outgoing"] == [] and counts["shares"] == 1
    (got,) = cat_view["incoming"]
    assert (got["id"], got["agent_name"], got["note"], got["status"]) == (
        share,
        "Invoice matcher",
        "for month end",
        "pending",
    )
    assert (got["from_user_name"], got["from_org_name"], got["source_version"]) == ("Ann", "Acme Finance", 1)
    assert got["accepted_agent_id"] is None and got["decided_at"] is None
    assert got["spec"]["purpose"] == "Match invoices."
    # Actions in words; an unknown one keeps its id.
    assert got["tool_labels"] == ["Query a database", "made_up"]

    assert ann_view["workspace"] == "Acme Finance" and ann_view["incoming"] == []
    (sent,) = ann_view["outgoing"]
    assert (sent["agent_id"], sent["to_name"], sent["to_email"], sent["to_org_name"], sent["status"]) == (
        agent, "Cat", ws["cat"]["email"], "Cat Co", "pending"
    )  # fmt: skip


async def test_accepting_adds_a_draft_without_the_senders_connections(ws, seed):
    agent, share = await ws["offer"]()
    async with ws["as"](ws["cat"]) as client:
        r = await client.post(f"/api/shares/{share}", json={"action": "accept"})
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True and body["status"] == "accepted"
        again = await client.post(f"/api/shares/{share}", json={"action": "decline"})
        assert again.status_code == 409 and again.json() == {"detail": "This share was already accepted."}
        counts = (await client.get("/api/nav-counts")).json()
        listed = (await client.get("/api/shares")).json()["incoming"][0]
    assert counts["shares"] == 0
    assert listed["status"] == "accepted" and listed["accepted_agent_id"] == body["agentId"] and listed["decided_at"]

    (row,) = await seed.sql(
        "select org_id::text, name, description, archetype, owner_id::text, status, published_ver, draft_spec"
        " from agents where id = cast(:a as uuid)",
        a=body["agentId"],
    )
    org, name, description, archetype, owner, status, version, spec = row
    assert (org, name, description, archetype, owner, status, version) == (
        ws["cat"]["org"], "Invoice matcher", "Match invoices.", "sentinel", ws["cat"]["id"], "draft", None
    )  # fmt: skip
    # The sender's spec over the defaults, with what belongs to their workspace cleared.
    assert spec == {**empty_spec(), **SPEC, "sources": [], "skills": []}
    got = await audit(seed, ws["cat"]["org"], "Accepted a shared agent")
    assert got[0][1] == body["agentId"] and got[0][2] == {"agent": "Invoice matcher", "from": "Ann",
                                                         "fromWorkspace": "Acme Finance"}  # fmt: skip
    told = await audit(seed, ws["ann"]["org"], "Shared agent was accepted")
    assert told[0][0] == "Cat" and told[0][1] == agent and told[0][2] == {"agent": "Invoice matcher",
                                                                        "by": ws["cat"]["email"]}  # fmt: skip


async def test_a_spec_missing_parts_is_completed_from_the_defaults(ws, seed):
    _, share = await ws["offer"](name="Bare", spec={"steps": ["One"]})
    async with ws["as"](ws["cat"]) as client:
        agent = (await client.post(f"/api/shares/{share}", json={"action": "accept"})).json()["agentId"]
    (row,) = await seed.sql(
        "select archetype, description, draft_spec from agents where id = cast(:a as uuid)", a=agent
    )
    assert row[0] == "analyst" and row[1] == ""
    assert row[2] == {**empty_spec(), "name": "Bare", "steps": ["One"]}


async def test_declining(ws, seed):
    agent, share = await ws["offer"]()
    async with ws["as"](ws["cat"]) as client:
        r = await client.post(f"/api/shares/{share}", json={"action": "decline"})
    assert r.json() == {"ok": True, "status": "declined"}
    assert (await seed.sql("select count(*) from agents where org_id = cast(:o as uuid)", o=ws["cat"]["org"]))[0][
        0
    ] == 0
    got = await audit(seed, ws["cat"]["org"], "Declined a shared agent")
    assert got[0][1] is None and got[0][2] == {"agent": "Invoice matcher", "from": "Ann"}
    told = await audit(seed, ws["ann"]["org"], "Shared agent was declined")
    assert told[0][1] == agent and told[0][2]["by"] == ws["cat"]["email"]


async def test_only_the_recipient_decides(ws):
    _, share = await ws["offer"]()
    for who in ("ann", "bob"):
        async with ws["as"](ws[who]) as client:
            r = await client.post(f"/api/shares/{share}", json={"action": "accept"})
            assert r.status_code == 404 and r.json() == {"detail": "Not found"}
    async with ws["as"](ws["cat"]) as client:
        r = await client.post(f"/api/shares/{share}", json={"action": "keep"})
        assert r.status_code == 400 and r.json() == {"detail": "Choose accept or decline."}
        r = await client.post("/api/shares/not-a-uuid", json={"action": "accept"})
        assert r.status_code == 404


async def test_withdrawing(ws, seed):
    agent, share = await ws["offer"]()
    async with ws["as"](ws["cat"]) as client:
        # The recipient cannot withdraw it; it is not theirs to take back.
        assert (await client.delete(f"/api/shares/{share}")).status_code == 404
    # Anyone in the sending workspace may.
    async with ws["as"](ws["bob"]) as client:
        r = await client.delete(f"/api/shares/{share}")
        assert r.status_code == 200 and r.json() == {"ok": True}
        again = await client.delete(f"/api/shares/{share}")
        assert again.status_code == 409
        assert again.json() == {"detail": "This share was already revoked and cannot be withdrawn."}
    async with ws["as"](ws["cat"]) as client:
        listed = (await client.get("/api/shares")).json()["incoming"][0]
        late = await client.post(f"/api/shares/{share}", json={"action": "accept"})
    assert listed["status"] == "revoked"
    assert late.status_code == 409 and late.json() == {"detail": "This share was already revoked."}
    got = await audit(seed, ws["ann"]["org"], "Withdrew a shared agent")
    assert got[0][0] == "Bob" and got[0][1] == agent and got[0][2] == {"agent": "Invoice matcher"}


async def test_accepting_lands_in_the_workspace_being_viewed(ws, seed):
    """Cat also belongs to a second workspace; viewing it, an accepted agent lands there."""
    side = await seed.person("Eve", owns="Side Org")
    await seed.join(ws["cat"]["id"], side["org"], "builder")
    _, share = await ws["offer"]()
    async with ws["as"](ws["cat"]) as client:
        assert (await client.post("/api/workspace", json={"orgId": side["org"]})).status_code == 200
        listed = (await client.get("/api/shares")).json()
        r = await client.post(f"/api/shares/{share}", json={"action": "accept"})
    # The offer follows the person, whichever workspace they are viewing.
    assert listed["workspace"] == "Side Org" and len(listed["incoming"]) == 1
    (row,) = await seed.sql("select org_id::text from agents where id = cast(:a as uuid)", a=r.json()["agentId"])
    assert row[0] == side["org"]
