"""Signing up and joining by invitation, on a real database: a new account starts its
own workspace, an invitation link joins that workspace instead (signing up or signing
in), and a spent or wrong invitation is refused. Answers are compared with the Next.js
route by the parity runs; these check the pieces fit."""

import uuid

import pytest

from tests.conftest import PASSWORD, needs_db

pytestmark = needs_db
NEW_PW = "long-enough-1"


@pytest.fixture
async def acme(seed):
    ann = await seed.person("Ann", owns="Acme")
    bob = await seed.person("Bob")
    tag = uuid.uuid4().hex[:8]

    async def invite(email: str, role: str = "builder", days: int = 7) -> str:
        token = f"{tag}-{uuid.uuid4().hex[:6]}"
        await seed.sql(
            """insert into invitations (org_id, email, role, token, invited_by, invited_by_name, expires_at)
               values (cast(:o as uuid), :e, :r, :t, cast(:u as uuid), 'Ann', now() + make_interval(days => :d))""",
            o=ann["org"],
            e=email,
            r=role,
            t=token,
            u=ann["id"],
            d=days,
        )
        return token

    return {"ann": ann, "bob": bob, "tag": tag, "invite": invite}


async def _forget(seed, email: str) -> None:
    """Removes an account a test made, with the workspace it started."""
    rows = await seed.sql("select id::text, org_id::text from users where email = :e", e=email)
    for uid, org in rows:
        await seed.sql("delete from audit_events where actor_id = cast(:u as uuid)", u=uid)
        await seed.sql("delete from memberships where user_id = cast(:u as uuid)", u=uid)
        await seed.sql("update invitations set accepted_by = null where accepted_by = cast(:u as uuid)", u=uid)
        await seed.sql("update orgs set owner_id = null where owner_id = cast(:u as uuid)", u=uid)
        await seed.sql("delete from users where id = cast(:u as uuid)", u=uid)
        owned = await seed.sql("select 1 from memberships where org_id = cast(:o as uuid)", o=org)
        if not owned:
            await seed.sql("delete from orgs where id = cast(:o as uuid)", o=org)


async def test_signing_up_starts_a_workspace(api, seed, acme):
    email = f"solo-{acme['tag']}@example.test"
    try:
        async with api() as client:
            r = await client.post(
                "/api/auth/register",
                json={
                    "email": email, "password": NEW_PW, "name": "Solo", "org": "Solo Co",
                    "timezone": "Asia/Calcutta",  # the browser's own
                },
            )  # fmt: skip
            me = (await client.get("/api/me")).json()
        assert r.json() == {"ok": True} and "as_session=" in r.headers["set-cookie"]
        # Signed in, as the owner and admin of a workspace of their own.
        assert me["org_name"] == "Solo Co" and me["is_owner"] is True and me["role"] == "admin"
        [(action, detail)] = await seed.sql(
            "select action, detail from audit_events where org_id = cast(:o as uuid)", o=me["org_id"]
        )
        assert (action, detail) == ("Created workspace", {"role": "admin", "timezone": "Asia/Kolkata"})
        assert me["timezone"] == "Asia/Kolkata"
    finally:
        await _forget(seed, email)


async def test_an_invitation_link_joins_instead(api, seed, acme):
    email = f"new-{acme['tag']}@example.test"
    token = await acme["invite"](email, role="approver")
    try:
        async with api() as client:
            looked = (await client.get(f"/api/auth?invite={token}")).json()
            r = await client.post("/api/auth/register", json={"email": email, "password": NEW_PW, "invite": token})
            me = (await client.get("/api/me")).json()
            again = await client.post(
                "/api/auth/register", json={"email": "x@y.z", "password": NEW_PW, "invite": token}
            )
            spent = (await client.get(f"/api/auth?invite={token}")).json()
        assert looked == {"valid": True, "email": email, "org": "Acme", "invitedBy": "Ann", "hasAccount": False}
        assert r.json() == {"ok": True, "joined": "Acme"}
        assert me["org_id"] == acme["ann"]["org"] and me["role"] == "approver"
        # Spent once used.
        assert again.json() == {"error": "That invitation is no longer valid. Ask for a new one."}
        assert spent == {"valid": False}
    finally:
        await _forget(seed, email)


async def test_an_existing_account_joins_by_signing_in(api, seed, acme):
    token = await acme["invite"](acme["bob"]["email"], role="builder")
    async with api() as client:
        looked = (await client.get(f"/api/auth?invite={token}")).json()
        taken = await client.post(
            "/api/auth/register", json={"email": acme["bob"]["email"], "password": NEW_PW, "invite": token}
        )
        r = await client.post(
            "/api/auth/login", json={"email": acme["bob"]["email"], "password": PASSWORD, "invite": token}
        )
        me = (await client.get("/api/me")).json()
    assert looked["hasAccount"] is True
    assert taken.status_code == 409 and taken.json() == {"error": "That email already has an account. Sign in to join."}
    assert r.json() == {"ok": True, "joined": "Acme"}
    # Now viewing the workspace they joined, still a member of their own.
    assert me["org_id"] == acme["ann"]["org"] and len(me["memberships"]) == 2


async def test_an_invitation_is_for_its_own_address(api, acme):
    token = await acme["invite"](f"meant-{acme['tag']}@example.test")
    expired = await acme["invite"](f"late-{acme['tag']}@example.test", days=-1)
    async with api() as client:
        wrong = await client.post(
            "/api/auth/register",
            json={"email": f"other-{acme['tag']}@example.test", "password": NEW_PW, "invite": token},
        )
        late = await client.get(f"/api/auth?invite={expired}")
        short = await client.post("/api/auth/register", json={"email": "s@example.test", "password": "short"})
    assert wrong.status_code == 400 and "was sent to meant-" in wrong.json()["error"]
    assert late.json() == {"valid": False}
    assert short.json() == {"error": "Use a password of at least 8 characters."}
