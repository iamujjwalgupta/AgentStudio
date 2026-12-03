"""The API keys page's API on a real database: listing, creating and revoking keys,
admins only, with the Next.js routes' rules, messages and audit entries."""

import hashlib
import uuid

import pytest

from tests.conftest import PASSWORD, needs_db

pytestmark = needs_db


@pytest.fixture
async def ws(api, seed):
    """Acme is Ann's workspace; Bob is a builder there. Cat has her own workspace."""
    ann = await seed.person("Ann", owns="Acme Finance")
    bob = await seed.person("Bob")
    cat = await seed.person("Cat", owns="Cat Co")
    await seed.join(bob["id"], ann["org"], "builder")
    await seed.sql(
        "update users set active_org_id = cast(:o as uuid) where id = cast(:u as uuid)", o=ann["org"], u=bob["id"]
    )
    agents = {
        "matcher": await seed.agent(ann["org"], "Invoice matcher"),
        "draft": await seed.agent(ann["org"], "Close checker", status="draft"),
        "old": await seed.agent(ann["org"], "Old agent", status="retired"),
        "cats": await seed.agent(cat["org"], "Cat's agent"),
    }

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

    return {"ann": ann, "bob": bob, "cat": cat, "agents": agents, "as": as_}


async def audit(seed, org, action):
    return await seed.sql(
        "select actor_name, entity_id, detail from audit_events where org_id = cast(:o as uuid) and action = :a",
        o=org,
        a=action,
    )


async def test_creating_a_key_shows_it_once_and_stores_only_its_hash(ws, seed):
    async with ws["as"](ws["ann"]) as client:
        r = await client.post("/api/api-keys", json={"name": "  ERP integration  "})
        listed = (await client.get("/api/api-keys")).json()
    assert r.status_code == 200
    made = r.json()
    assert made["name"] == "ERP integration" and made["agentIds"] is None
    assert made["key"].startswith("as_live_") and len(made["key"]) == len("as_live_") + 32
    assert made["prefix"] == made["key"][:12]

    (row,) = await seed.sql(
        "select key_hash, agent_ids, created_by_name from api_keys where id = cast(:i as uuid)", i=made["id"]
    )
    assert row.key_hash == hashlib.sha256(made["key"].encode()).hexdigest()
    assert row.agent_ids is None and row.created_by_name == "Ann"

    (key,) = listed["keys"]
    assert "key" not in key and "key_hash" not in key
    assert (key["id"], key["name"], key["prefix"], key["agent_ids"], key["runs"]) == (
        made["id"], "ERP integration", made["prefix"], None, 0
    )  # fmt: skip
    assert key["created_at"].endswith("Z") and key["last_used_at"] is None and key["revoked_at"] is None
    # Retired agents cannot be chosen; other workspaces' never show.
    assert [a["name"] for a in listed["agents"]] == ["Close checker", "Invoice matcher"]
    assert listed["agents"][0]["published_ver"] is None and listed["agents"][1]["published_ver"] == 1

    (entry,) = await audit(seed, ws["ann"]["org"], "Created API key")
    assert entry.actor_name == "Ann" and entry.entity_id == made["id"]
    assert entry.detail == {"name": "ERP integration", "prefix": made["prefix"], "agents": "all"}


async def test_a_key_for_chosen_agents_keeps_only_this_workspaces(ws, seed):
    a = ws["agents"]
    async with ws["as"](ws["ann"]) as client:
        r = await client.post(
            "/api/api-keys",
            json={"name": "Bank feed", "agentIds": [a["matcher"], a["cats"], "not-an-id", 7, "-" * 36]},
        )
        none = await client.post("/api/api-keys", json={"name": "Nothing", "agentIds": [a["cats"]]})
        empty = await client.post("/api/api-keys", json={"name": "Nothing", "agentIds": []})
        unnamed = await client.post("/api/api-keys", json={"name": " ﻿ "})
        long = await client.post("/api/api-keys", json={"name": "x" * 79 + "😀"})
    assert r.status_code == 200 and r.json()["agentIds"] == [a["matcher"]]
    for refused in (none, empty):
        assert (
            refused.status_code == 400 and refused.json()["detail"] == "Choose at least one agent, or allow all agents."
        )
    assert unnamed.status_code == 400
    assert unnamed.json()["detail"] == "Give the key a name, such as the application that will use it."
    # Cut at 80 UTF-16 units, as Next.js does: half an emoji becomes U+FFFD.
    assert long.json()["name"] == "x" * 79 + "�"
    entries = await audit(seed, ws["ann"]["org"], "Created API key")
    assert {e.detail["name"]: e.detail["agents"] for e in entries}["Bank feed"] == 1


async def test_the_list_counts_runs_and_puts_revoked_keys_last(ws, seed):
    async with ws["as"](ws["ann"]) as client:
        first = (await client.post("/api/api-keys", json={"name": "First"})).json()
        second = (await client.post("/api/api-keys", json={"name": "Second"})).json()
        third = (await client.post("/api/api-keys", json={"name": "Third"})).json()
        run = await seed.run(ws["ann"]["org"], ws["agents"]["matcher"])
        await seed.sql(
            "update runs set api_key_id = cast(:k as uuid) where id = cast(:r as uuid)", k=second["id"], r=run
        )
        await seed.sql("update api_keys set last_used_at = now() where id = cast(:k as uuid)", k=second["id"])
        r = await client.delete(f"/api/api-keys/{third['id']}")
        again = await client.delete(f"/api/api-keys/{third['id']}")
        junk = await client.delete("/api/api-keys/nope")
        keys = (await client.get("/api/api-keys")).json()["keys"]
    async with ws["as"](ws["cat"]) as client:
        other = await client.delete(f"/api/api-keys/{first['id']}")

    assert r.status_code == 200 and r.json() == {"ok": True}
    for refused in (again, junk, other):
        assert refused.status_code == 404
        assert refused.json()["detail"] == "That key was not found, or is already revoked."
    assert [(k["name"], k["runs"], bool(k["revoked_at"])) for k in keys] == [
        ("Second", 1, False),
        ("First", 0, False),
        ("Third", 0, True),
    ]
    assert keys[0]["last_used_at"].endswith("Z")
    (entry,) = await audit(seed, ws["ann"]["org"], "Revoked API key")
    assert entry.entity_id == third["id"] and entry.detail == {"name": "Third", "prefix": third["prefix"]}


async def test_only_admins_manage_keys(ws, seed):
    async with ws["as"](ws["ann"]) as client:
        made = (await client.post("/api/api-keys", json={"name": "Kept"})).json()
    async with ws["as"](ws["bob"]) as client:
        answers = [
            await client.get("/api/api-keys"),
            await client.post("/api/api-keys", json={"name": "Mine"}),
            await client.delete(f"/api/api-keys/{made['id']}"),
            await client.delete(f"/api/api-keys/{uuid.uuid4()}"),
        ]
    for r in answers:
        assert r.status_code == 403 and r.json()["detail"] == "Only workspace admins can manage API keys."
    (row,) = await seed.sql("select revoked_at from api_keys where id = cast(:i as uuid)", i=made["id"])
    assert row.revoked_at is None
