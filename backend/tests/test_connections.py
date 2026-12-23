"""Connections on a real database: the types, listing (with the agents attached and
never a secret), adding, editing, removing, history, and the workspace AI key's
protection."""

import pytest

from app.security.crypto import decrypt
from tests.conftest import PASSWORD, make_settings, needs_db

pytestmark = needs_db
SECRET = make_settings().auth_secret.get_secret_value()


@pytest.fixture
async def ws(api, seed):
    """Acme is Ann's workspace (owner); Bob is a builder there, and builders may manage its
    connections. Cat has her own."""
    ann = await seed.person("Ann", owns="Acme Finance")
    bob = await seed.person("Bob")
    cat = await seed.person("Cat", owns="Cat Co")
    await seed.join(bob["id"], ann["org"], "builder")
    await seed.policy(ann["org"], {"access": {"connections": "builders"}})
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

    return {"ann": ann, "bob": bob, "cat": cat, "as": as_}


async def audit(seed, org, action):
    return await seed.sql(
        "select actor_name, entity_id, detail from audit_events where org_id = cast(:o as uuid) and action = :a"
        " order by at",
        o=org,
        a=action,
    )


async def test_the_types_and_what_they_power(ws):
    async with ws["as"](ws["bob"]) as client:
        body = (await client.get("/api/connections/types")).json()
    assert [g["id"] for g in body["groups"]] == ["data", "messaging", "work", "mcp", "a2a", "model"]
    kinds = [t["kind"] for t in body["types"]]
    assert kinds[:3] == ["postgres", "http", "s3"] and len(kinds) == 16 and kinds[-2:] == ["mcp", "a2a"]
    assert body["powers"]["postgres"] == ["Query a database", "Execute SQL write statement"]
    assert body["powers"]["gemini"][0] == "Agent runs (the default)"
    assert body["single"] == ["anthropic", "azure_openai", "gemini", "openai"]


async def test_adding_and_listing_never_shows_a_secret(ws, seed):
    ann = ws["ann"]
    agent = await seed.agent(
        ann["org"], "Ledger reader", spec={"sources": [{"connectionId": "PLACEHOLDER"}]}, status="draft"
    )
    async with ws["as"](ws["bob"]) as client:
        r = await client.post(
            "/api/connections",
            json={
                "name": "  Ledger DB ",
                "kind": "postgres",
                "config": {"allowWrites": True},
                "secret": " postgresql://u:p@h/db ",
            },
        )
        assert r.status_code == 200, r.text
        made = r.json()["connection"]
        await seed.sql(
            "update agents set draft_spec = jsonb_build_object('sources', jsonb_build_array("
            "jsonb_build_object('connectionId', cast(:c as text)))) where id = cast(:a as uuid)",
            c=made["id"],
            a=agent,
        )
        listed = (await client.get("/api/connections")).json()["connections"]

    assert (made["name"], made["kind"], made["config"]) == ("Ledger DB", "postgres", {"allowWrites": True})
    assert "secret_enc" not in made and made["created_at"].endswith("Z")
    (row,) = await seed.sql("select secret_enc from connections where id = cast(:i as uuid)", i=made["id"])
    assert decrypt(row.secret_enc, SECRET) == "postgresql://u:p@h/db"
    (c,) = listed
    assert c["has_secret"] is True and "secret_enc" not in c and c["created_by_name"] == "Bob"
    assert c["used_by"] == [{"id": agent, "name": "Ledger reader", "status": "draft"}]
    (entry,) = await audit(seed, ann["org"], "Added connection")
    assert entry.detail == {"name": "Ledger DB", "kind": "postgres"} and entry.actor_name == "Bob"


async def test_what_cannot_be_added(ws):
    async with ws["as"](ws["ann"]) as client:

        async def add(body):
            r = await client.post("/api/connections", json=body)
            return r.status_code, r.json().get("detail")

        assert await add({"kind": "postgres"}) == (400, "Give the connection a name and a type.")
        assert await add({"name": "  ", "kind": "postgres"}) == (400, "Give the connection a name and a type.")
        assert await add({"name": "X", "kind": "ftp"}) == (400, "“ftp” is not a kind of connection agents can use.")
        assert await add({"name": "X", "kind": ["ftp"]}) == (400, "“ftp” is not a kind of connection agents can use.")
        assert await add({"name": "X", "kind": "postgres"}) == (400, "Paste the connection string.")
        assert await add({"name": "X", "kind": "http", "config": {"baseUrl": " "}}) == (400, "Fill in base url.")
        assert (await add({"name": "Gem", "kind": "gemini", "secret": "k1"}))[0] == 200
        assert await add({"name": "Gem 2", "kind": "gemini", "secret": "k2"}) == (
            409, "This workspace already has a Google Gemini key (“Gem”). Edit that one instead."
        )  # fmt: skip
        # OpenAI-compatible may have several, and a self-hosted one needs no key.
        for n in ("Groq", "Ollama"):
            ok = await add({"name": n, "kind": "openai_compatible", "config": {"baseUrl": "http://x/v1", "model": "m"}})
            assert ok[0] == 200


async def test_editing_keeps_what_the_form_does_not_show(ws, seed):
    ann = ws["ann"]
    async with ws["as"](ws["ann"]) as client:
        made = (
            await client.post(
                "/api/connections",
                json={"name": "Portal", "kind": "http", "config": {"baseUrl": "https://a.example"}, "secret": "tok1"},
            )
        ).json()["connection"]
        await seed.sql(
            """update connections set config = config || '{"headers": {"x": "1"}, "health": {"ok": true}}'
                where id = cast(:i as uuid)""",
            i=made["id"],
        )
        r = await client.patch(
            f"/api/connections/{made['id']}",
            json={"name": " ", "config": {"baseUrl": "https://b.example"}, "secret": ""},
        )
        assert r.status_code == 200
        kept = r.json()["connection"]
        r2 = await client.patch(f"/api/connections/{made['id']}", json={"name": "Portal v2", "secret": " tok2 "})
        bad = await client.patch(f"/api/connections/{made['id']}", json={"config": {"baseUrl": ""}})
        other = await client.patch("/api/connections/not-an-id", json={"name": "x"})
    assert kept["name"] == "Portal" and kept["config"] == {"baseUrl": "https://b.example", "headers": {"x": "1"}}
    assert r2.json()["connection"]["name"] == "Portal v2"
    (row,) = await seed.sql("select secret_enc from connections where id = cast(:i as uuid)", i=made["id"])
    assert decrypt(row.secret_enc, SECRET) == "tok2"
    assert bad.status_code == 400 and bad.json()["detail"] == "Fill in base url."
    assert other.status_code == 404
    entries = await audit(seed, ann["org"], "Edited connection")
    assert [e.detail["secretReplaced"] for e in entries] == [False, True]


async def test_the_workspace_ai_key_is_protected(ws, seed):
    ann = ws["ann"]
    async with ws["as"](ws["ann"]) as client:
        key = (
            await client.post("/api/connections", json={"name": "Claude", "kind": "anthropic", "secret": "sk"})
        ).json()
        cid = key["connection"]["id"]
        other = (
            await client.post("/api/connections", json={"name": "Slack", "kind": "slack", "secret": "https://h"})
        ).json()
        # Nothing chosen yet: the first look records the Anthropic key as the workspace's.
        admin_remove = await client.delete(f"/api/connections/{cid}")
    (org,) = await seed.sql("select ai_key from orgs where id = cast(:o as uuid)", o=ann["org"])
    assert org.ai_key == {"provider": "anthropic", "connectionId": cid}
    assert admin_remove.status_code == 409 and admin_remove.json()["detail"].startswith("This is the workspace AI key.")
    async with ws["as"](ws["bob"]) as client:
        edit = await client.patch(f"/api/connections/{cid}", json={"name": "Mine"})
        remove = await client.delete(f"/api/connections/{cid}")
        fine = await client.delete(f"/api/connections/{other['connection']['id']}")
        again = await client.delete(f"/api/connections/{other['connection']['id']}")
    for r in (edit, remove):
        assert r.status_code == 403
        assert (
            r.json()["detail"]
            == "This connection is in use by the workspace. Ask a workspace admin to change or remove it."
        )
    assert fine.json() == {"ok": True}
    # Not there any more: refused, and nothing recorded (Next.js said ok and audited it).
    assert again.status_code == 404
    entries = await audit(seed, ann["org"], "Removed connection")
    assert [e.detail for e in entries] == [{"name": "Slack", "kind": "slack"}]


async def test_history_and_other_workspaces(ws, seed):
    async with ws["as"](ws["ann"]) as client:
        made = (
            await client.post("/api/connections", json={"name": "Hook", "kind": "slack", "secret": "https://h"})
        ).json()["connection"]
        await client.patch(f"/api/connections/{made['id']}", json={"name": "Hook 2"})
        activity = (await client.get(f"/api/connections/{made['id']}")).json()["activity"]
    async with ws["as"](ws["cat"]) as client:
        theirs_list = (await client.get("/api/connections")).json()["connections"]
        theirs = await client.get(f"/api/connections/{made['id']}")
        edit = await client.patch(f"/api/connections/{made['id']}", json={"name": "x"})
        remove = await client.delete(f"/api/connections/{made['id']}")
    assert [a["action"] for a in activity] == ["Edited connection", "Added connection"]
    assert activity[0]["actor_name"] == "Ann" and activity[0]["at"].endswith("Z")
    assert theirs_list == [] and theirs.status_code == 404 and edit.status_code == 404 and remove.status_code == 404


# --- whether calls are safe to repeat (Phase 1b item 6) -------------------------------------------


async def test_the_repeat_settings_are_offered_and_marked_for_admins(ws):
    async with ws["as"](ws["bob"]) as client:
        types = {t["kind"]: t for t in (await client.get("/api/connections/types")).json()["types"]}
    http = {f["key"]: f for f in types["http"]["fields"]}
    assert [o["value"] for o in http["retries"]["options"]] == ["none", "http", "idempotency-key"]
    assert http["retries"]["admin"] and http["idempotencyHeader"]["admin"] and http["baseUrl"].get("admin") is None
    marks = {f["key"]: f for f in types["postgres"]["fields"]}["markChanges"]
    assert (marks["kind"], marks["admin"], marks["optional"]) == ("checkbox", True, True)


async def portal(client, **config):
    r = await client.post(
        "/api/connections",
        json={"name": "Payments API", "kind": "http", "config": {"baseUrl": "https://pay.example", **config}},
    )
    assert r.status_code == 200, r.text
    return r.json()["connection"]


async def test_an_admin_says_an_api_honours_idempotency_keys(ws, seed):
    from app.tools.call_class import HTTP_KEYED, HTTP_REPEATABLE, http_class

    async with ws["as"](ws["ann"]) as client:
        made = await portal(client, retries=" Idempotency-Key ", idempotencyHeader=" X-Request-Id ")
        cid = made["id"]
        assert made["config"] == {
            "baseUrl": "https://pay.example", "retries": "idempotency-key", "idempotencyHeader": "X-Request-Id"
        }  # fmt: skip
        assert http_class("POST", made["config"]) == HTTP_KEYED
        # Back to PUT and DELETE only, and the header removed (null removes a setting).
        r = await client.patch(
            f"/api/connections/{cid}", json={"config": {"retries": "http", "idempotencyHeader": None}}
        )
    edited = r.json()["connection"]
    assert edited["config"] == {"baseUrl": "https://pay.example", "retries": "http"}
    assert http_class("PUT", edited["config"]) == HTTP_REPEATABLE
    (added,) = await audit(seed, ws["ann"]["org"], "Added connection")
    assert added.detail["repeat"] == {"idempotencyHeader": "X-Request-Id", "retries": "idempotency-key"}
    (entry,) = await audit(seed, ws["ann"]["org"], "Edited connection")
    assert entry.detail["changed"] == ["idempotencyHeader", "retries"]
    assert entry.detail["repeat"] == {"idempotencyHeader": None, "retries": "http"}


async def test_a_builder_cannot_say_calls_are_safe_to_repeat(ws, seed):
    async with ws["as"](ws["bob"]) as client:
        add = await client.post(
            "/api/connections",
            json={"name": "P", "kind": "http", "config": {"baseUrl": "https://p.example", "retries": "http"}},
        )
        marked = await client.post(
            "/api/connections",
            json={"name": "L", "kind": "postgres", "config": {"markChanges": True}, "secret": "postgresql://h/db"},
        )
        # "Never" is no statement that anything is safe: a builder may leave it there.
        plain = await portal(client, retries="none")
    async with ws["as"](ws["ann"]) as client:
        keyed = await portal(client, retries="idempotency-key")
    async with ws["as"](ws["bob"]) as client:
        change = await client.patch(f"/api/connections/{keyed['id']}", json={"config": {"retries": "none"}})
        mark = await client.patch(f"/api/connections/{plain['id']}", json={"config": {"retries": "http"}})
        # Everything else stays theirs to edit, the repeat settings sent back as they were.
        url = await client.patch(
            f"/api/connections/{keyed['id']}",
            json={"config": {"baseUrl": "https://q.example", "retries": "idempotency-key", "idempotencyHeader": None}},
        )
    for r in (add, marked, change, mark):
        assert r.status_code == 403
        assert r.json()["detail"] == (
            "Only a workspace owner or admin can change whether calls on this connection are safe to repeat."
        )
    assert url.status_code == 200, url.text
    assert url.json()["connection"]["config"] == {"baseUrl": "https://q.example", "retries": "idempotency-key"}


@pytest.mark.parametrize(
    ("kind", "config", "detail"),
    [
        ("http", {"retries": "always"}, "Repeated calls must be never, PUT and DELETE, or an idempotency key."),
        ("http", {"retries": 1}, "Repeated calls must be never, PUT and DELETE, or an idempotency key."),
        (
            "http",
            {"idempotencyHeader": "Idempotency Key"},
            "The idempotency key header must be a header name, such as Idempotency-Key.",
        ),
        (
            "http",
            {"idempotencyHeader": ["X"]},
            "The idempotency key header must be a header name, such as Idempotency-Key.",
        ),
        (
            "http",
            {"idempotencyHeader": "authorization"},
            "authorization is set by Agent Studio itself; choose another header for the idempotency key.",
        ),
        ("postgres", {"markChanges": "yes"}, "Make approved writes safe to repeat is either on or off."),
    ],
)
async def test_repeat_settings_that_make_no_sense_are_refused(ws, kind, config, detail):
    base = {"baseUrl": "https://p.example"} if kind == "http" else {}
    async with ws["as"](ws["ann"]) as client:
        add = await client.post(
            "/api/connections",
            json={"name": "X", "kind": kind, "config": {**base, **config}, "secret": "postgresql://h/db"},
        )
        made = (
            await client.post(
                "/api/connections", json={"name": "Y", "kind": kind, "config": base, "secret": "postgresql://h/db"}
            )
        ).json()["connection"]
        edit = await client.patch(f"/api/connections/{made['id']}", json={"config": config})
    for r in (add, edit):
        assert (r.status_code, r.json()["detail"]) == (400, detail)


async def test_an_edit_does_not_lose_a_test_result_recorded_meanwhile(ws, seed, monkeypatch):
    """The edit merges into what is stored in one statement: a result written between the
    edit's read and its write survives (a read-modify-write would have dropped it)."""
    import app.api.connections as api_connections

    read = api_connections.get_owned

    async def stale_read(session, org_id, connection_id):
        conn = await read(session, org_id, connection_id)
        await seed.sql(
            """update connections set config = config || '{"lastTest": {"ok": true, "by": "Cat"}}'
                where id = cast(:i as uuid)""",
            i=connection_id,
        )
        return conn

    async with ws["as"](ws["ann"]) as client:
        made = await portal(client)
        monkeypatch.setattr(api_connections, "get_owned", stale_read)
        r = await client.patch(
            f"/api/connections/{made['id']}",
            # A form cannot write the platform's own keys.
            json={"config": {"baseUrl": "https://new.example", "lastTest": {"ok": True, "by": "Forged"}}},
        )
    assert r.status_code == 200, r.text
    assert r.json()["connection"]["config"] == {"baseUrl": "https://new.example", "lastTest": {"ok": True, "by": "Cat"}}


async def test_connections_from_before_keep_working_unchanged(ws, seed):
    """Settings stored before these checks (a "yes", an odd value) are kept as they are,
    still read as before, and do not stop anyone editing something else."""
    from app.tools.call_class import SQL_MARKED, marks_changes

    org = ws["ann"]["org"]
    [(ledger,)] = await seed.sql(
        """insert into connections (org_id, name, kind, config, secret_enc) values
             (cast(:o as uuid), 'Old ledger', 'postgres', '{"allowWrites": true, "markChanges": "yes"}', 'stored')
           returning id::text""",
        o=org,
    )
    [(api,)] = await seed.sql(
        """insert into connections (org_id, name, kind, config) values
             (cast(:o as uuid), 'Old API', 'http', '{"baseUrl": "https://o.example", "retries": "always"}')
           returning id::text""",
        o=org,
    )
    async with ws["as"](ws["bob"]) as client:
        b = await client.patch(f"/api/connections/{ledger}", json={"config": {"allowWrites": False}})
    async with ws["as"](ws["ann"]) as client:
        # The admin's form sends the odd value back as it was: kept, not refused.
        a = await client.patch(
            f"/api/connections/{api}", json={"config": {"baseUrl": "https://n.example", "retries": "always"}}
        )
    assert b.status_code == 200 and a.status_code == 200, (b.text, a.text)
    assert b.json()["connection"]["config"] == {"allowWrites": False, "markChanges": "yes"}
    assert marks_changes(b.json()["connection"]["config"]) and SQL_MARKED.idempotency == "lookup"
    assert a.json()["connection"]["config"] == {"baseUrl": "https://n.example", "retries": "always"}


async def test_no_api_call_lets_a_builder_change_the_repeat_settings(ws, seed):
    async with ws["as"](ws["ann"]) as client:
        keyed = await portal(client, retries="idempotency-key", idempotencyHeader="X-Request-Id")
        ledger = (
            await client.post(
                "/api/connections",
                json={"name": "L", "kind": "postgres", "config": {"markChanges": True}, "secret": "postgresql://h/db"},
            )
        ).json()["connection"]
    async with ws["as"](ws["bob"]) as client:
        attempts = [
            # removing them (null), one by one or all at once
            await client.patch(f"/api/connections/{keyed['id']}", json={"config": {"retries": None}}),
            await client.patch(f"/api/connections/{keyed['id']}", json={"config": {"idempotencyHeader": None}}),
            await client.patch(f"/api/connections/{ledger['id']}", json={"config": {"markChanges": False}}),
            # a header alone, on a new connection
            await client.post(
                "/api/connections",
                json={
                    "name": "H",
                    "kind": "http",
                    "config": {"baseUrl": "https://h.example", "idempotencyHeader": "X-Id"},
                },
            ),
            # a setting of another kind's, set where it is not read
            await client.patch(f"/api/connections/{ledger['id']}", json={"config": {"retries": "http"}}),
        ]
        odd = await client.post(
            "/api/connections",
            json={"name": "H2", "kind": "http", "config": {"baseUrl": "https://h.example", "markChanges": "yes"}},
        )
    assert [r.status_code for r in attempts] == [403] * 5
    assert odd.status_code == 400  # not a yes/no: refused before anything is stored
    [(cfg,)] = await seed.sql("select config from connections where id = cast(:i as uuid)", i=keyed["id"])
    assert (cfg["retries"], cfg["idempotencyHeader"]) == ("idempotency-key", "X-Request-Id")
    [(cfg,)] = await seed.sql("select config from connections where id = cast(:i as uuid)", i=ledger["id"])
    assert cfg == {"markChanges": True}


async def test_clearing_a_setting_that_is_not_there_changes_nothing(ws, seed):
    async with ws["as"](ws["ann"]) as client:
        made = await portal(client)
        r = await client.patch(f"/api/connections/{made['id']}", json={"config": {"idempotencyHeader": None}})
    async with ws["as"](ws["bob"]) as client:
        # Nothing there to clear: no change, so a builder may send it.
        b = await client.patch(f"/api/connections/{made['id']}", json={"config": {"retries": None}})
    assert r.json()["connection"]["config"] == {"baseUrl": "https://pay.example"}
    assert b.status_code == 200
    entries = await audit(seed, ws["ann"]["org"], "Edited connection")
    assert [e.detail["changed"] for e in entries] == [[], []] and all("repeat" not in e.detail for e in entries)


async def test_a_builders_save_does_not_undo_an_admins_change_made_meanwhile(ws, seed, monkeypatch):
    """Bob opens the form, Ann makes the API keyed, Bob saves a new URL: Ann's setting stays."""
    import app.api.connections as api_connections

    async with ws["as"](ws["ann"]) as client:
        made = await portal(client)
    read = api_connections.get_owned

    done: list[bool] = []

    async def ann_meanwhile(session, org_id, connection_id):
        conn = await read(session, org_id, connection_id)
        if done:  # Ann's own edit, below, reads as usual
            return conn
        done.append(True)
        async with ws["as"](ws["ann"]) as client:
            r = await client.patch(f"/api/connections/{connection_id}", json={"config": {"retries": "idempotency-key"}})
            assert r.status_code == 200
        return conn

    async with ws["as"](ws["bob"]) as client:
        monkeypatch.setattr(api_connections, "get_owned", ann_meanwhile)
        r = await client.patch(f"/api/connections/{made['id']}", json={"config": {"baseUrl": "https://v2.example"}})
    assert r.status_code == 200, r.text
    assert r.json()["connection"]["config"] == {"baseUrl": "https://v2.example", "retries": "idempotency-key"}
