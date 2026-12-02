"""Sign-in, sign-out and /api/me against a real database (TEST_DATABASE_URL)."""

import json
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.security.passwords import hash_password
from tests.conftest import TEST_DATABASE_URL, needs_db

pytestmark = needs_db
NODE = json.loads((Path(__file__).parent / "fixtures" / "node_auth.json").read_text())
PASSWORD = "a-long-enough-password"


class Seed:
    """Creates workspaces and people for one test, and removes them afterwards."""

    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine
        self.orgs: list[str] = []
        self.users: list[str] = []

    async def person(
        self, name: str, *, user_id: str | None = None, password: str = PASSWORD, owns: str | None = None
    ) -> dict:
        uid = user_id or str(uuid.uuid4())
        email = f"{uid[:8]}-{name.lower()}@example.test"
        async with self.engine.begin() as c:
            org = (
                await c.execute(
                    text("insert into orgs (name) values (:n) returning id::text"), {"n": owns or f"Home of {name}"}
                )
            ).scalar_one()
            await c.execute(
                text(
                    """insert into users (id, org_id, active_org_id, email, name, password_hash, role)
                       values (cast(:id as uuid), cast(:org as uuid), cast(:org as uuid),
                               :email, :name, :hash, 'admin')"""
                ),
                {"id": uid, "org": org, "email": email, "name": name, "hash": hash_password(password)},
            )
            await c.execute(
                text("update orgs set owner_id = cast(:u as uuid) where id = cast(:o as uuid)"), {"u": uid, "o": org}
            )
            await c.execute(
                text(
                    "insert into memberships (user_id, org_id, role)"
                    " values (cast(:u as uuid), cast(:o as uuid), 'admin')"
                ),
                {"u": uid, "o": org},
            )
        self.orgs.append(org)
        self.users.append(uid)
        return {"id": uid, "email": email, "org": org, "name": name}

    async def join(self, user_id: str, org_id: str, role: str) -> None:
        async with self.engine.begin() as c:
            await c.execute(
                text("insert into memberships (user_id, org_id, role) values (cast(:u as uuid), cast(:o as uuid), :r)"),
                {"u": user_id, "o": org_id, "r": role},
            )

    async def sql(self, statement: str, **params: object) -> list:
        async with self.engine.begin() as c:
            result = await c.execute(text(statement), params)
            return result.all() if result.returns_rows else []

    async def cleanup(self) -> None:
        async with self.engine.begin() as c:
            for org in self.orgs:
                await c.execute(text("delete from audit_events where org_id = cast(:o as uuid)"), {"o": org})
                await c.execute(text("update orgs set owner_id = null where id = cast(:o as uuid)"), {"o": org})
            for uid in self.users:
                await c.execute(text("delete from users where id = cast(:u as uuid)"), {"u": uid})
            for org in self.orgs:
                await c.execute(text("delete from orgs where id = cast(:o as uuid)"), {"o": org})


@pytest.fixture
async def seed() -> AsyncIterator[Seed]:
    engine = create_async_engine(TEST_DATABASE_URL)  # type: ignore[arg-type]
    s = Seed(engine)
    try:
        yield s
    finally:
        await s.cleanup()
        await engine.dispose()


@pytest.fixture
def api(client_for):
    return lambda **kw: client_for(database_url=TEST_DATABASE_URL, **kw)


async def test_me_needs_a_session(api):
    async with api() as client:
        r = await client.get("/api/me")
    assert r.status_code == 401 and r.json() == {"detail": "Sign in to continue."}


async def test_sign_in_sets_the_nextjs_cookie_and_me_describes_the_owner(api, seed):
    ann = await seed.person("Ann", owns="Acme Finance")
    async with api() as client:
        r = await client.post("/api/auth/login", json={"email": ann["email"].upper(), "password": PASSWORD})
        assert r.status_code == 200 and r.json() == {"ok": True}
        cookie = r.headers["set-cookie"]
        assert cookie.startswith("as_session=") and "HttpOnly" in cookie and "SameSite=lax" in cookie
        assert "Max-Age=604800" in cookie and "Secure" not in cookie  # Secure only in staging/production
        me = (await client.get("/api/me")).json()
    assert me["id"] == ann["id"] and me["email"] == ann["email"] and me["name"] == "Ann"
    assert me["org_id"] == ann["org"] and me["org_name"] == "Acme Finance"
    assert me["role"] == "admin" and me["is_owner"] is True and me["timezone"] == "UTC"
    assert set(me["permissions"]) == {"manage_members", "publish_agents", "create_workspace", "decide_approvals"}
    assert me["can_manage_members"] and me["can_publish"]
    assert me["memberships"] == [{"org_id": ann["org"], "org_name": "Acme Finance", "role": "admin", "is_owner": True}]


async def test_a_session_made_by_the_nextjs_app_works_here(api, seed):
    # Same AUTH_SECRET as the token in the fixture, and a person with that id.
    await seed.person("Node", user_id=NODE["userId"])
    async with api(auth_secret=NODE["secret"]) as client:
        client.cookies.set("as_session", NODE["token"])
        r = await client.get("/api/me")
    assert r.status_code == 200 and r.json()["id"] == NODE["userId"]


async def test_wrong_password_and_unknown_email_get_the_same_answer(api, seed):
    ann = await seed.person("Ann")
    async with api() as client:
        a = await client.post("/api/auth/login", json={"email": ann["email"], "password": "wrong-password"})
        b = await client.post("/api/auth/login", json={"email": "nobody@example.test", "password": "wrong-password"})
    assert a.status_code == b.status_code == 401
    assert a.json() == b.json() == {"detail": "That email and password do not match."}
    assert "set-cookie" not in a.headers


async def test_five_failures_lock_the_account_for_that_ip(api, seed):
    ann = await seed.person("Ann")
    async with api() as client:
        for _ in range(5):
            assert (
                await client.post("/api/auth/login", json={"email": ann["email"], "password": "nope"})
            ).status_code == 401
        r = await client.post("/api/auth/login", json={"email": ann["email"], "password": PASSWORD})
    assert r.status_code == 429 and "Too many failed attempts" in r.json()["detail"]


async def test_approver_in_a_second_workspace(api, seed):
    ann = await seed.person("Ann", owns="Acme Finance")
    bob = await seed.person("Bob", owns="Bob Ltd")
    await seed.join(bob["id"], ann["org"], "approver")
    await seed.sql(
        "update users set active_org_id = cast(:o as uuid) where id = cast(:u as uuid)", o=ann["org"], u=bob["id"]
    )
    async with api() as client:
        await client.post("/api/auth/login", json={"email": bob["email"], "password": PASSWORD})
        me = (await client.get("/api/me")).json()
    assert me["org_id"] == ann["org"] and me["role"] == "approver" and me["is_owner"] is False
    assert me["permissions"] == ["decide_approvals"]
    assert not me["can_manage_members"] and not me["can_publish"]
    # The workspace they own is listed first.
    assert [m["org_name"] for m in me["memberships"]] == ["Bob Ltd", "Acme Finance"]


async def test_viewing_a_workspace_they_have_left_falls_back_to_one_they_belong_to(api, seed):
    bob = await seed.person("Bob", owns="Bob Ltd")
    gone = await seed.person("Gone", owns="Gone Ltd")
    await seed.sql(
        "update users set active_org_id = cast(:o as uuid) where id = cast(:u as uuid)", o=gone["org"], u=bob["id"]
    )
    async with api() as client:
        await client.post("/api/auth/login", json={"email": bob["email"], "password": PASSWORD})
        assert (await client.get("/api/me")).json()["org_id"] == bob["org"]


async def test_someone_removed_from_every_workspace_cannot_sign_in_or_use_a_session(api, seed):
    ann = await seed.person("Ann")
    async with api() as client:
        assert (
            await client.post("/api/auth/login", json={"email": ann["email"], "password": PASSWORD})
        ).status_code == 200
        await seed.sql("delete from memberships where user_id = cast(:u as uuid)", u=ann["id"])
        assert (await client.get("/api/me")).status_code == 401
        r = await client.post("/api/auth/login", json={"email": ann["email"], "password": PASSWORD})
    assert r.status_code == 403 and "isn't a member of any workspace" in r.json()["detail"]


async def test_sign_in_is_recorded_in_the_audit_trail_of_the_workspace_being_viewed(api, seed):
    ann = await seed.person("Ann")
    async with api() as client:
        await client.post("/api/auth/login", json={"email": ann["email"], "password": PASSWORD})
    rows = await seed.sql(
        "select org_id::text, actor_name, entity_id from audit_events"
        " where action = 'Signed in' and actor_id = cast(:u as uuid)",
        u=ann["id"],
    )
    assert [tuple(r) for r in rows] == [(ann["org"], "Ann", ann["id"])]


async def test_sign_out_clears_the_cookie(api, seed):
    ann = await seed.person("Ann")
    async with api() as client:
        await client.post("/api/auth/login", json={"email": ann["email"], "password": PASSWORD})
        r = await client.post("/api/auth/logout")
        assert (
            r.status_code == 200
            and 'as_session=""' in r.headers["set-cookie"]
            and "Max-Age=0" in r.headers["set-cookie"]
        )
        assert (await client.get("/api/me")).status_code == 401


async def test_the_nextjs_request_shape_is_accepted(api, seed):
    ann = await seed.person("Ann")
    async with api() as client:
        assert (
            await client.post("/api/auth", json={"action": "login", "email": ann["email"], "password": PASSWORD})
        ).status_code == 200
        assert (await client.get("/api/me")).status_code == 200
        assert (
            await client.post("/api/auth", json={"action": "register", "email": "x@y.z", "password": "p"})
        ).status_code == 501
        assert (await client.post("/api/auth", json={"action": "logout"})).status_code == 200


async def test_a_token_for_something_that_is_not_a_user_id_is_refused_not_an_error(api):
    from app.security.sessions import issue_token

    async with api() as client:
        client.cookies.set("as_session", issue_token("not-a-uuid", "test-auth-secret-0123456789-abcdefghijklmnop"))
        r = await client.get("/api/me")
    assert r.status_code == 401
