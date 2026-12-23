"""Who may change connections and apps, and the settings that decide it
(app/domain/security_policy.py, app/api/security_settings.py)."""

import asyncio

import pytest

from app.domain.security_policy import access_of, may_manage
from tests.conftest import PASSWORD, needs_db


def test_anything_not_recognised_means_the_stricter_choice():
    strict = {"connections": "admins", "apps": "admins"}
    for stored in (None, {}, [], {"access": None}, {"access": "builders"}, {"access": {"connections": "everyone"}}):
        assert access_of(stored) == strict
    open_ = {"access": {"connections": "builders", "apps": "builders"}}
    people = [("builder", False), ("approver", False), ("made-up", False), ("approver", True)]
    may = [may_manage("apps", is_admin=admin, role=role, policy=open_) for role, admin in people]
    # An approver decides held actions; letting builders manage does not let approvers.
    assert may == [True, False, False, True]


@pytest.fixture
async def ws(api, seed):
    """Acme: Ann owns it, Ada is an admin, Bob builds, Pat approves. Zed is somewhere else."""
    ann = await seed.person("Ann", owns="Acme Finance")
    people = {"ann": ann, "zed": await seed.person("Zed", owns="Zed Ltd")}
    for name, role in (("Ada", "admin"), ("Bob", "builder"), ("Pat", "approver")):
        p = people[name.lower()] = await seed.person(name)
        await seed.join(p["id"], ann["org"], role)
        await seed.sql(
            "update users set active_org_id = cast(:o as uuid) where id = cast(:u as uuid)", o=ann["org"], u=p["id"]
        )

    class _As:
        def __init__(self, name):
            self.person = people[name]

        async def __aenter__(self):
            self.ctx = api()
            client = await self.ctx.__aenter__()
            r = await client.post("/api/auth/login", json={"email": self.person["email"], "password": PASSWORD})
            assert r.status_code == 200
            return client

        async def __aexit__(self, *exc):
            await self.ctx.__aexit__(*exc)

    yield {**people, "org": ann["org"], "as": _As}
    for table in ("apps", "workspace_hidden_apps"):
        await seed.sql(f"delete from {table} where org_id = cast(:o as uuid)", o=ann["org"])


NEW = {"name": "DB", "kind": "postgres", "config": {}, "secret": "postgresql://u:p@h/db"}


async def changes(client, cid):
    """Every way to change a connection or an app: {what: status}."""
    app = "builtin-grafana-metrics"
    return {
        "add connection": (await client.post("/api/connections", json=NEW)).status_code,
        "edit connection": (await client.patch(f"/api/connections/{cid}", json={"name": "Mine"})).status_code,
        "remove connection": (await client.delete(f"/api/connections/{cid}")).status_code,
        "add app": (await client.post("/api/apps", json={"name": "A", "url": "https://a.example"})).status_code,
        "edit app": (await client.put(f"/api/apps/{app}", json={"permissions": "unrestricted"})).status_code,
        "arrange apps": (await client.put("/api/apps/reorder", json={"appIds": [app]})).status_code,
        "remove app": (await client.delete(f"/api/apps/{app}")).status_code,
        "restore apps": (await client.post("/api/apps/restore")).status_code,
    }


async def _connection(seed, org):
    rows = await seed.sql(
        "insert into connections (org_id, name, kind, config, secret_enc)"
        " values (cast(:o as uuid), 'Ledger', 'postgres', '{}', 'a.b.c')"
        " returning id::text as id",
        o=org,
    )
    return rows[0].id


@needs_db
async def test_only_the_owner_and_admins_change_connections_and_apps(ws, seed):
    cid = await _connection(seed, ws["org"])
    for name in ("bob", "pat"):
        async with ws["as"](name) as client:
            assert set((await changes(client, cid)).values()) == {403}, name
            me = (await client.get("/api/me")).json()
            assert not {"manage_connections", "manage_apps"} & set(me["permissions"])
            # They still see and use them.
            assert [c["id"] for c in (await client.get("/api/connections")).json()["connections"]] == [cid]
            assert (await client.get("/api/apps/builtin-grafana-metrics/canvas")).status_code == 200
    # Nothing was changed on the way to being refused, nor recorded as if it had been.
    rows = await seed.sql("select name from connections where org_id = cast(:o as uuid)", o=ws["org"])
    assert [r.name for r in rows] == ["Ledger"]
    assert not await seed.sql("select 1 from apps where org_id = cast(:o as uuid)", o=ws["org"])
    assert not await seed.sql(
        "select 1 from audit_events where org_id = cast(:o as uuid) and entity in ('connection', 'app')", o=ws["org"]
    )
    async with ws["as"]("ada") as client:
        assert set((await changes(client, cid)).values()) <= {200, 201}


@needs_db
async def test_letting_builders_manage_one_of_them(ws, seed):
    cid = await _connection(seed, ws["org"])
    async with ws["as"]("ada") as client:
        assert (await client.get("/api/workspace/security")).json()["access"] == {
            "connections": "admins", "apps": "admins",
        }  # fmt: skip
        r = await client.put("/api/workspace/security", json={"access": {"connections": "builders"}})
        assert r.status_code == 200 and r.json()["access"] == {"connections": "builders", "apps": "admins"}
    async with ws["as"]("bob") as client:
        did = await changes(client, cid)
    assert {k for k, v in did.items() if v < 300} == {"add connection", "edit connection", "remove connection"}
    async with ws["as"]("pat") as client:
        assert set((await changes(client, cid)).values()) == {403}
    trail = await seed.sql(
        "select actor_name, detail from audit_events where org_id = cast(:o as uuid)"
        " and action = 'Changed security settings'",
        o=ws["org"],
    )
    assert [(t.actor_name, t.detail["access"]["to"]["connections"]) for t in trail] == [("Ada", "builders")]


@needs_db
async def test_who_may_see_and_change_the_settings(ws, seed):
    for name in ("bob", "pat"):
        async with ws["as"](name) as client:
            assert (await client.get("/api/workspace/security")).status_code == 403
            r = await client.put("/api/workspace/security", json={"access": {"connections": "builders"}})
            assert r.status_code == 403
    async with ws["as"]("ann") as client:
        for bad in ("builders", {"connections": "everyone"}, {"members": "builders"}):
            r = await client.put("/api/workspace/security", json={"access": bad})
            assert r.status_code == 400, bad
        # Saving what is already so changes and records nothing.
        await client.put("/api/workspace/security", json={"access": {"apps": "admins"}})
        assert not await seed.sql(
            "select 1 from audit_events where org_id = cast(:o as uuid) and action = 'Changed security settings'",
            o=ws["org"],
        )
        # Two admins changing different things at once: neither undoes the other.
        async with ws["as"]("ada") as other:
            await asyncio.gather(
                client.put("/api/workspace/security", json={"access": {"apps": "builders"}}),
                other.put("/api/workspace/security", json={"access": {"connections": "builders"}}),
            )
        now = (await client.get("/api/workspace/security")).json()["access"]
        assert now == {"connections": "builders", "apps": "builders"}
    async with ws["as"]("zed") as client:  # another workspace is not affected
        assert (await client.get("/api/workspace/security")).json()["access"]["apps"] == "admins"
