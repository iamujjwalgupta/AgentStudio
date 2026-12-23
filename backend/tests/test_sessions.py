"""Sign-ins that can be ended: by the person, on signing out, when their account is switched off or
their access to a workspace ends. A copy of the cookie is then no use to anyone."""

import time

import jwt
import pytest

from app.security.sessions import COOKIE, issue_token, read_session, read_token
from tests.conftest import PASSWORD, make_settings, needs_db

pytestmark = needs_db
SECRET = make_settings().auth_secret.get_secret_value()


async def sign_in(client, person) -> str:
    r = await client.post("/api/auth/login", json={"email": person["email"], "password": PASSWORD})
    assert r.status_code == 200, r.text
    return client.cookies[COOKIE]


async def works(client, cookie: str) -> bool:
    client.cookies.clear()
    r = await client.get("/api/me", headers={"cookie": f"{COOKIE}={cookie}"})
    assert r.status_code in (200, 401)
    return r.status_code == 200


async def test_signing_out_ends_the_session_and_not_only_the_cookie(api, seed):
    ann = await seed.person("Ann")
    async with api() as client:
        laptop, phone = await sign_in(client, ann), None
        client.cookies.clear()
        phone = await sign_in(client, ann)
        assert laptop != phone and await works(client, laptop)
        r = await client.post("/api/auth/logout", headers={"cookie": f"{COOKIE}={laptop}"})
        assert r.status_code == 200
        assert not await works(client, laptop) and await works(client, phone)


async def test_looking_at_and_ending_ones_own_sign_ins(api, seed):
    ann, bob = await seed.person("Ann"), await seed.person("Bob")
    async with api() as client:
        bobs = await sign_in(client, bob)
        client.cookies.clear()
        first = await sign_in(client, ann)
        client.cookies.clear()
        second = await sign_in(client, ann)
        client.cookies.clear()
        third = await sign_in(client, ann)
        mine = (await client.get("/api/account/sessions")).json()["sessions"]
        assert len(mine) == 3 and [s["current"] for s in mine].count(True) == 1
        assert not {"token", "platform_token_hash"} & set(mine[0])
        ids = {read_session(c, SECRET).session_id: c for c in (first, second, third)}
        assert set(ids) == {s["id"] for s in mine}
        # Somebody else's is not there to be ended.
        theirs = read_session(bobs, SECRET).session_id
        assert (await client.delete(f"/api/account/sessions/{theirs}")).status_code == 404
        assert (await client.delete("/api/account/sessions/nonsense")).status_code == 404
        r = await client.delete(f"/api/account/sessions/{read_session(first, SECRET).session_id}")
        assert r.status_code == 200
        r = await client.post("/api/account/sessions/end-others")
        assert r.json() == {"ok": True, "ended": 1}
        assert await works(client, third) and await works(client, bobs)
        assert not await works(client, first) and not await works(client, second)
    said = await seed.sql("select action from audit_events where org_id = cast(:o as uuid) order by id", o=ann["org"])
    assert [a for (a,) in said][-2:] == ["Ended a sign-in", "Signed out everywhere else"]


async def test_a_token_that_names_no_session_still_works_and_can_be_ended(api, seed):
    """Those of the Next.js app, and those from before sessions were kept."""
    ann = await seed.person("Ann")
    old = issue_token(ann["id"], SECRET, now=int(time.time()) - 60)
    other = issue_token(ann["id"], SECRET, now=int(time.time()) - 50)
    async with api() as client:
        assert await works(client, old) and await works(client, other)
        await client.post("/api/auth/logout", headers={"cookie": f"{COOKIE}={old}"})
        assert not await works(client, old) and await works(client, other)
        # Signing out everywhere else ends those too.
        await sign_in(client, ann)
        await client.post("/api/account/sessions/end-others")
        assert not await works(client, other)


async def test_tokens_that_do_not_match_their_session(api, seed):
    ann, bob = await seed.person("Ann"), await seed.person("Bob")
    async with api() as client:
        sid = read_session(await sign_in(client, ann), SECRET).session_id
        made_up = "3f0c1d9e-0000-4000-8000-000000000000"
        now = int(time.time())
        for bad in (
            issue_token(bob["id"], SECRET, session_id=sid),  # another person's session
            issue_token(ann["id"], SECRET, session_id=made_up),  # one that was never opened
            issue_token(ann["id"], SECRET, session_id=sid, limited=True),  # signed for a limited one
            issue_token(ann["id"], "x" * 40, session_id=sid),
            jwt.encode({"sub": ann["id"], "exp": now + 900, "sid": "junk"}, SECRET.encode(), algorithm="HS256"),
            jwt.encode({"sub": ann["id"], "exp": now + 900, "sid": sid}, "", algorithm="none"),
        ):
            assert not await works(client, bad)
        assert await works(client, issue_token(ann["id"], SECRET, session_id=sid))


async def test_an_expired_session_and_an_account_that_is_switched_off(api, seed):
    ann, bob = await seed.person("Ann"), await seed.person("Bob")
    async with api() as client:
        anns = await sign_in(client, ann)
        client.cookies.clear()
        bobs = await sign_in(client, bob)
        await seed.sql(
            "update auth_sessions set expires_at = now() - interval '1 second' where user_id = cast(:u as uuid)",
            u=ann["id"],
        )
        await seed.sql("update users set disabled_at = now() where id = cast(:u as uuid)", u=bob["id"])
        assert not await works(client, anns) and not await works(client, bobs)
        old = issue_token(bob["id"], SECRET)
        assert not await works(client, old)
        r = await client.post("/api/auth/login", json={"email": bob["email"], "password": PASSWORD})
        assert r.status_code == 403 and "switched off" in r.json()["error"]
        # A wrong password learns nothing about that.
        r = await client.post("/api/auth/login", json={"email": bob["email"], "password": "not-it-at-all"})
        assert r.status_code == 401 and "switched off" not in r.text


def test_a_sign_in_for_one_workspace_is_not_one_the_other_app_takes():
    """The Next.js app opens every workspace for a token it can read."""
    sid = "3f0c1d9e-0000-4000-8000-000000000000"
    limited = issue_token("11111111-1111-4111-8111-111111111111", SECRET, session_id=sid, limited=True)
    assert read_token(limited, SECRET) is None
    with pytest.raises(jwt.InvalidSignatureError):
        jwt.decode(limited, SECRET.encode(), algorithms=["HS256"])
    assert read_session(limited, SECRET).limited is True
