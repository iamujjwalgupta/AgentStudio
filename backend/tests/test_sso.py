"""Signing in through a workspace's identity provider, on a real database, with a provider that
signs as a real one does (tests/oidc_stub.py). What it must never do is open a workspace that did
not choose that provider, or take over an account."""

import json
import time
import uuid

import httpx
import jwt
import pytest

from app.security.sessions import COOKIE
from tests.conftest import PASSWORD, make_settings, needs_db
from tests.oidc_stub import OTHER_KEY, Idp

pytestmark = needs_db
SECRET = make_settings().auth_secret.get_secret_value()


def settings_for(idp: Idp, name: str, **more) -> dict:
    return {
        "signInName": name, "issuer": idp.issuer, "clientId": idp.client_id, "clientSecret": idp.secret,
        "enabled": True, **more,
    }  # fmt: skip


class World:
    """Acme belongs to Ann and has a provider; Bob is a builder there, and has his own workspace."""

    def __init__(self, api, seed) -> None:
        self.seed = seed
        self.idps = [Idp()]
        self.name = f"acme-{uuid.uuid4().hex[:8]}"
        self.api = lambda **kw: api(outside=self._outside, sso_allow_private_urls=True, **kw)

    @property
    def idp(self) -> Idp:
        return self.idps[0]

    def _outside(self, req: httpx.Request) -> httpx.Response:
        return next((i for i in self.idps if str(req.url).startswith(i.issuer + "/")), self.idp).handle(req)

    async def set_up(self) -> "World":
        self.ann, self.bob = await self.seed.person("Ann", owns="Acme"), await self.seed.person("Bob", owns="Bob Co")
        await self.seed.join(self.bob["id"], self.ann["org"], "builder")
        self.org = self.ann["org"]
        return self

    async def configure(self, client, owner=None, **more) -> dict:
        await self.password(client, owner or self.ann)
        r = await client.put("/api/workspace/identity", json=settings_for(self.idp, self.name, **more))
        assert r.status_code == 200, r.text
        client.cookies.clear()
        return r.json()

    async def password(self, client, person) -> None:
        r = await client.post("/api/auth/login", json={"email": person["email"], "password": PASSWORD})
        assert r.status_code == 200, r.text

    async def back(self, client, sub: str, *, at=None, idp=None, next="", **claims) -> str:
        """As far as the provider: where it sends the browser."""
        r = await client.get("/api/auth/sso/start", params={"name": at or self.name, "next": next})
        assert r.status_code == 303 and "/authorize?" in r.headers["location"], r.headers["location"]
        return (idp or self.idp).sign_in(r.headers["location"], sub, **{"email_verified": True, **claims})

    async def sso(self, client, sub: str, **k) -> str:
        """The whole way: where the person ends up."""
        r = await client.get(await self.back(client, sub, **k))
        assert r.status_code == 303
        return r.headers["location"]

    async def refused(self, client, sub: str, **k) -> str:
        to = await self.sso(client, sub, **k)
        assert COOKIE not in client.cookies and to.startswith("/login?sso_error="), to
        return httpx.URL(to).params["sso_error"]

    async def actions(self, org=None) -> list[str]:
        rows = await self.seed.sql(
            "select action from audit_events where org_id = cast(:o as uuid) order by id", o=org or self.org
        )
        return [a for (a,) in rows]


@pytest.fixture
async def w(api, seed) -> World:
    return await World(api, seed).set_up()


async def test_a_member_signs_in_and_only_that_workspace_opens(w, seed):
    await seed.sql("insert into platform_admins (user_id) values (cast(:u as uuid))", u=w.bob["id"])
    async with w.api() as client:
        await w.configure(client)
        # The address in another case is the same address.
        to = await w.sso(client, "s-bob", email=w.bob["email"].upper(), name="Bob", next="/runs?x=1")
        assert to == "/runs?x=1"
        me = (await client.get("/api/me")).json()
        assert me["id"] == w.bob["id"] and me["org_id"] == w.org and me["role"] == "builder"
        assert me["limited"] is True and me["signed_in_with"] == "sso"
        # His own workspace is not there at all, though he owns it; nor is the platform he runs.
        assert [m["org_id"] for m in me["memberships"]] == [w.org] and me["platform_admin"] is False
        assert (await client.get("/api/platform/me")).status_code == 403
        r = await client.post("/api/platform/enter", json={"password": PASSWORD})
        assert r.status_code == 403
        assert (await client.post("/api/workspace", json={"orgId": w.bob["org"]})).status_code == 403
        r = await client.post("/api/workspace", json={"action": "create", "name": "Mine"})
        assert r.status_code == 403
        assert (await client.get("/api/invitations")).json() == {"invitations": []}
        assert (await client.post("/api/account/sessions/end-others")).status_code == 403
        assert len((await client.get("/api/account/sessions")).json()["sessions"]) == 1
        # The Next.js app would open all of them for a token it could read.
        with pytest.raises(jwt.InvalidSignatureError):
            jwt.decode(client.cookies[COOKIE], SECRET.encode(), algorithms=["HS256"])

        # The second time he is known by the provider's own id for him, whatever his address there is now.
        client.cookies.clear()
        assert await w.sso(client, "s-bob", email="bob.new@acme.test", email_verified=False) == "/agents"
        assert (await client.get("/api/me")).json()["id"] == w.bob["id"]
    assert (await w.actions()).count("Linked single sign-on to an account") == 1
    assert (await w.actions()).count("Signed in") == 3  # Ann's, and his two


async def test_who_may_not_come_in(w, seed):
    cat = await seed.person("Cat", owns="Cat Co")
    async with w.api() as client:
        await w.configure(client)
        no = w.refused
        assert await no(client, "1", email="stranger@acme.test") == "not_invited"
        assert await no(client, "2", email=cat["email"]) == "not_invited"
        assert await no(client, "3", email=w.bob["email"], email_verified=False) == "email"
        assert await no(client, "3", email=w.bob["email"], email_verified=None) == "email"
        assert await no(client, "3", email=w.bob["email"], email_verified="false") == "email"
        assert await no(client, "3") == "email"
        # Everyone in a domain: still nobody from another, nor an account that has a life elsewhere.
        await w.configure(client, letIn="domains", domains=["example.test"])
        assert await no(client, "4", email="stranger@other.test") == "domain"
        assert await no(client, "2", email=cat["email"]) == "link"
        # The account's own person, signed in with its password in the same browser, may bring it.
        await w.password(client, cat)
        assert await w.sso(client, "2", email=cat["email"]) == "/agents"
        me = (await client.get("/api/me")).json()
        assert me["id"] == cat["id"] and {m["org_id"] for m in me["memberships"]} == {w.org, cat["org"]}
        assert me["limited"] is False
        client.cookies.clear()
        # An address handed to somebody else at the provider is not the same person.
        assert await no(client, "2-another", email=cat["email"]) == "conflict"
        # Taken out of the workspace: the provider alone does not bring them back.
        await w.password(client, w.ann)
        assert (await client.delete(f"/api/members/{cat['id']}")).status_code == 200
        client.cookies.clear()
        assert await no(client, "2", email=cat["email"]) == "ended"
        # A person whose account is switched off.
        await seed.sql("update users set disabled_at = now() where id = cast(:u as uuid)", u=w.bob["id"])
        assert await no(client, "3", email=w.bob["email"]) == "ended"
    refusals = [a for a in await w.actions() if a == "Refused a single sign-on"]
    assert len(refusals) == 11


async def test_a_new_person_gets_an_account_with_no_password(w, seed):
    email = f"new-{uuid.uuid4().hex[:8]}@acme.test"
    async with w.api() as client:
        await w.configure(
            client,
            letIn="domains",
            domains=["acme.test", "example.test"],
            defaultRole="approver",
            roleGroups={"admin": ["Studio admins"]},
        )
        assert await w.sso(client, "n1", email=email, name="New Person", groups=["Everyone"]) == "/agents"
        me = (await client.get("/api/me")).json()
        assert (me["name"], me["email"], me["role"], me["limited"]) == ("New Person", email, "approver", True)
        # The role follows the groups, at each sign-in, both ways.
        for groups, role in ((["Everyone", "Studio admins"], "admin"), ([], "approver")):
            client.cookies.clear()
            await w.sso(client, "n1", email=email, groups=groups)
            assert (await client.get("/api/me")).json()["role"] == role
        # Groups the provider said nothing about change nothing.
        await seed.sql("update memberships set role = 'admin' where user_id = cast(:u as uuid)", u=me["id"])
        await w.sso(client, "n1", email=email)
        assert (await client.get("/api/me")).json()["role"] == "admin"
        # The owner's role is no group's to change.
        client.cookies.clear()
        await w.sso(client, "ann", email=w.ann["email"], groups=[])
        assert (await client.get("/api/me")).json()["role"] == "admin"
        r = await client.post("/api/auth/login", json={"email": email, "password": ""})
        assert r.status_code == 400
        r = await client.post("/api/auth/login", json={"email": email, "password": "anything at all"})
        assert r.status_code == 401
    [(managed, hashed)] = await seed.sql(
        "select managed_by_org::text, password_hash from users where email = :e", e=email
    )
    assert managed == w.org and hashed


async def test_an_invitation_brings_a_new_person_in_with_its_role(w, seed):
    email = f"inv-{uuid.uuid4().hex[:8]}@acme.test"
    async with w.api() as client:
        await w.configure(client)
        await w.password(client, w.ann)
        assert (await client.post("/api/members", json={"email": email, "role": "approver"})).status_code == 200
        client.cookies.clear()
        assert await w.sso(client, "i1", email=email) == "/agents"
        assert (await client.get("/api/me")).json()["role"] == "approver"
        client.cookies.clear()
        await w.password(client, w.ann)
        assert (await client.get("/api/members")).json()["invitations"] == []


async def test_one_workspaces_provider_opens_nothing_of_another(w, seed):
    """Bob runs a provider of his own. It says that Ann, or anyone, is signing in."""
    evil = Idp("https://idp.test/evil")
    w.idps.append(evil)
    theirs = f"evil-{uuid.uuid4().hex[:8]}"
    async with w.api() as client:
        await w.configure(client, required=True)
        await w.password(client, w.bob)
        await client.post("/api/workspace", json={"orgId": w.bob["org"]})
        r = await client.put(
            "/api/workspace/identity",
            json=settings_for(evil, theirs, letIn="domains", domains=["example.test"], trustEmail=True),
        )
        assert r.status_code == 200, r.text
        client.cookies.clear()
        assert await w.refused(client, "x", email=w.ann["email"], at=theirs, idp=evil) == "link"
        # Even a member of both, vouched for by Bob's provider, gets Bob's workspace and nothing else.
        await seed.join(w.ann["id"], w.bob["org"], "builder")
        await w.sso(client, "x", email=w.ann["email"], at=theirs, idp=evil)
        me = (await client.get("/api/me")).json()
        assert me["id"] == w.ann["id"] and [m["org_id"] for m in me["memberships"]] == [w.bob["org"]]
        assert (await client.post("/api/workspace", json={"orgId": w.org})).status_code == 403
        assert (await client.get("/api/workspace/identity")).status_code == 403
        # Acme's provider in the same browser adds Acme; it does not make the session a full one.
        await w.sso(client, "a", email=w.ann["email"])
        me = (await client.get("/api/me")).json()
        assert {m["org_id"] for m in me["memberships"]} == {w.org, w.bob["org"]} and me["limited"] is True
        client.cookies.clear()
        # What began for one provider is not finished with another's answer.
        r = await client.get("/api/auth/sso/start", params={"name": w.name})
        w.idp.client_id = evil.client_id = "studio"
        address = r.headers["location"].replace(w.idp.issuer, evil.issuer)
        r = await client.get(evil.sign_in(address, "x", email=w.ann["email"], email_verified=True))
        assert r.headers["location"].startswith("/login?sso_error=refused") and COOKIE not in client.cookies


@pytest.mark.parametrize(
    "how",
    [
        "another key", "no signature", "a shared secret", "another audience", "another issuer", "expired",
        "another nonce", "no nonce", "for another party", "an unknown key id", "no subject", "no id token",
        "a wrong client secret",
    ],
)  # fmt: skip
async def test_an_answer_that_does_not_pass_its_checks(w, how):
    idp = w.idp
    async with w.api() as client:
        await w.configure(client)
        change = {
            "another audience": {"aud": "someone-else"}, "another issuer": {"iss": "https://idp.test/other"},
            "expired": {"exp": int(time.time()) - 3600, "iat": int(time.time()) - 7200},
            "another nonce": {"nonce": "x"}, "for another party": {"aud": ["studio", "x"], "azp": "x"},
        }.get(how, {})  # fmt: skip
        gone = {"no nonce": "nonce", "no subject": "sub"}.get(how)
        idp.claims_as = lambda c: {k: v for k, v in {**c, **change}.items() if k != gone}
        if how == "another key":
            idp.key = OTHER_KEY
        elif how == "an unknown key id":
            idp.kid = "k2"
        elif how == "no signature":
            idp.sign = lambda c: jwt.encode(c, "", algorithm="none", headers={"kid": "k1"})
        elif how == "a shared secret":
            idp.sign = lambda c: jwt.encode(c, idp.secret * 4, algorithm="HS256", headers={"kid": "k1"})
        elif how == "no id token":
            idp.sign = lambda c: None
        elif how == "a wrong client secret":
            idp.secret = "changed"
        assert await w.refused(client, "s-bob", email=w.bob["email"]) == "failed"


async def test_an_answer_is_for_the_browser_and_the_sign_in_that_asked(w):
    async with w.api() as client:
        await w.configure(client)
        back = await w.back(client, "s-bob", email=w.bob["email"])
        mine = dict(client.cookies)
        client.cookies.clear()  # someone else's browser is sent there (login CSRF)
        r = await client.get(back)
        assert r.headers["location"] == "/login?sso_error=lost" and COOKIE not in client.cookies
        sealed = mine["as_sso"]
        changed = sealed[:60] + ("A" if sealed[60] != "A" else "B") + sealed[61:]
        r = await client.get(back, headers={"cookie": f"as_sso={changed}"})
        assert r.headers["location"] == "/login?sso_error=lost"
        r = await client.get(back.replace("state=", "state=x"), headers={"cookie": f"as_sso={mine['as_sso']}"})
        assert r.headers["location"] == "/login?sso_error=lost"
        r = await client.get(back, headers={"cookie": f"as_sso={mine['as_sso']}"})
        assert r.headers["location"] == "/agents" and COOKIE in client.cookies
        client.cookies.clear()
        # The same answer again: the provider takes a code once.
        r = await client.get(back, headers={"cookie": f"as_sso={mine['as_sso']}"})
        assert "sso_error=failed" in r.headers["location"]
        # A page of another site is not somewhere to be sent after signing in.
        for elsewhere in ("https://evil.test", "//evil.test", "/\\evil.test", "/a b"):
            client.cookies.clear()
            assert await w.sso(client, "s-bob", email=w.bob["email"], next=elsewhere) == "/agents"


async def test_what_the_provider_or_the_name_says_when_it_cannot_be_used(w):
    async with w.api() as client:
        r = await client.get("/api/auth/sso/start", params={"name": w.name})
        assert r.headers["location"] == "/login?sso_error=unknown"
        await w.configure(client)
        back = await w.back(client, "s-bob", email=w.bob["email"])
        r = await client.get(back.replace("code=", "error=access_denied&nothing="))
        assert r.headers["location"] == f"/login?sso_error=refused&sso={w.name}"
        w.idp.discovery = {"issuer": "https://idp.test/another"}
        r = await client.get("/api/auth/sso/start", params={"name": w.name.upper()})
        assert r.headers["location"] == f"/login?sso_error=provider&sso={w.name}"
    async with w.api(sso_enabled=False) as client:
        r = await client.get("/api/auth/sso/start", params={"name": w.name})
        assert r.headers["location"] == "/login?sso_error=unknown"


async def test_requiring_it(w, seed):
    """A password no longer opens the workspace, except for its owner, who must always get in."""
    async with w.api() as client:
        await w.configure(client, required=True)
        await seed.sql(
            "update users set active_org_id = cast(:o as uuid) where id = cast(:u as uuid)", o=w.org, u=w.bob["id"]
        )
        await w.password(client, w.bob)
        me = (await client.get("/api/me")).json()
        assert me["org_id"] == w.bob["org"]
        assert {m["org_id"]: m.get("blocked") for m in me["memberships"]} == {w.org: "sso", w.bob["org"]: None}
        assert next(m["sso"] for m in me["memberships"] if m["org_id"] == w.org) == w.name
        r = await client.post("/api/workspace", json={"orgId": w.org})
        assert r.status_code == 403 and "its own sign-in" in r.json()["detail"]
        # Going through the provider as well opens both, for no longer than the first sign-in.
        until = "select max(expires_at) from auth_sessions where user_id = cast(:u as uuid)"
        before = await seed.sql(until, u=w.bob["id"])
        await w.sso(client, "s-bob", email=w.bob["email"])
        me = (await client.get("/api/me")).json()
        assert me["org_id"] == w.org and me["limited"] is False and not any(m.get("blocked") for m in me["memberships"])
        assert await seed.sql(until, u=w.bob["id"]) == before
        client.cookies.clear()
        # With nowhere else to go he is told where to sign in.
        await seed.sql("delete from memberships where org_id = cast(:o as uuid)", o=w.bob["org"])
        await w.password(client, w.bob)
        r = await client.get("/api/me")
        assert r.status_code == 403
        assert r.json() == {
            "detail": "Acme asks its people to use its own sign-in.", "code": "sso", "workspace": "Acme", "sso": w.name,
        }  # fmt: skip
        assert (await client.get("/api/connections")).status_code == 403
        client.cookies.clear()
        await w.password(client, w.ann)
        assert (await client.get("/api/me")).json()["org_id"] == w.org


async def test_what_ends_the_sign_ins_it_gave(w, seed):
    async with w.api() as client:
        await w.configure(client)

        async def bob() -> str:
            client.cookies.clear()
            await w.sso(client, "s-bob", email=w.bob["email"])
            cookie = client.cookies[COOKIE]
            client.cookies.clear()
            return cookie

        async def works(cookie: str) -> bool:
            client.cookies.clear()
            return (await client.get("/api/me", headers={"cookie": f"{COOKIE}={cookie}"})).status_code == 200

        async def ann(method: str, path: str, **k) -> httpx.Response:
            client.cookies.clear()
            await w.password(client, w.ann)
            r = await client.request(method, path, **k)
            assert r.status_code == 200, r.text
            return r

        cookie = await bob()
        # A setting that has nothing to do with who the provider says somebody is.
        await ann("PUT", "/api/workspace/identity", json={"defaultRole": "approver"})
        assert await works(cookie)
        [link] = (await ann("GET", "/api/workspace/identity")).json()["linked"]
        assert link["email"] == w.bob["email"] and link["lastUsedAt"]
        await ann("DELETE", f"/api/workspace/identity/links/{link['id']}")
        assert not await works(cookie)

        cookie = await bob()
        await ann("PUT", "/api/workspace/identity", json={"enabled": False})
        assert not await works(cookie)
        await ann("PUT", "/api/workspace/identity", json={"enabled": True})
        assert not await works(cookie)

        cookie = await bob()
        await ann("DELETE", f"/api/members/{w.bob['id']}")
        assert not await works(cookie)
        # Invited again, he has to sign in again too.
        await seed.join(w.bob["id"], w.org, "builder")
        assert not await works(cookie)


async def test_only_the_owner_decides_and_the_secret_is_never_shown(w, seed):
    ada = await seed.person("Ada")
    await seed.join(ada["id"], w.org, "admin")
    async with w.api() as client:
        out = await w.configure(client)
        assert w.idp.secret not in json.dumps(out) and out["settings"]["hasSecret"] is True
        assert out["redirect"].endswith("/api/auth/sso/callback") and out["signInLink"].endswith(f"/login?sso={w.name}")
        for person in (ada, w.bob):
            client.cookies.clear()
            await w.password(client, person)
            await client.post("/api/workspace", json={"orgId": w.org})
            for method, path in (
                ("GET", "/api/workspace/identity"), ("PUT", "/api/workspace/identity"),
                ("POST", "/api/workspace/identity/check"), ("POST", "/api/workspace/scim-tokens"),
                ("DELETE", f"/api/workspace/scim-tokens/{uuid.uuid4()}"),
                ("DELETE", f"/api/workspace/identity/links/{uuid.uuid4()}"),
                ("POST", f"/api/workspace/support-access/{uuid.uuid4()}"),
            ):  # fmt: skip
                r = await client.request(method, path, json={"required": False, "action": "approve", "name": "x"})
                assert r.status_code == 403, (path, r.text)
        client.cookies.clear()
        await w.password(client, w.ann)
        # The secret goes to the provider it was entered for, and no other.
        r = await client.put("/api/workspace/identity", json={"issuer": "https://idp.test/other"})
        assert r.status_code == 400 and "enter the client secret" in r.json()["detail"]
        for bad, word in (
            ({"signInName": "A b"}, "sign-in name"), ({"letIn": "anyone"}, "who may come in"),
            ({"letIn": "domains", "domains": []}, "email domains"), ({"domains": ["not a domain"]}, "email domains"),
            ({"defaultRole": "admin"}, "builders or approvers"), ({"roleGroups": {"owner": ["x"]}}, "each role"),
            ({"clientId": ""}, "before switching it on"), ({"enabled": False, "required": True}, "before requiring"),
        ):  # fmt: skip
            r = await client.put("/api/workspace/identity", json=bad)
            assert r.status_code == 400 and word in r.json()["detail"], (bad, r.text)
        # A name is one workspace's.
        client.cookies.clear()
        await w.password(client, w.bob)
        await client.post("/api/workspace", json={"orgId": w.bob["org"]})
        r = await client.put("/api/workspace/identity", json=settings_for(w.idp, w.name))
        assert r.status_code == 400 and "Another workspace" in r.json()["detail"]
    [(sealed,)] = await seed.sql(
        "select client_secret_enc from workspace_identity where org_id = cast(:o as uuid)", o=w.org
    )
    assert w.idp.secret not in sealed
    [(detail,)] = await seed.sql(
        "select detail from audit_events where org_id = cast(:o as uuid)"
        " and action = 'Changed single sign-on settings'",
        o=w.org,
    )
    assert detail["enabled"] == {"from": False, "to": True} and detail["clientSecret"] == {"to": "replaced"}


async def test_a_provider_on_a_private_network_is_not_called(api, seed):
    ann = await seed.person("Ann")
    asked: list[str] = []

    def outside(req: httpx.Request) -> httpx.Response:
        asked.append(str(req.url))
        return httpx.Response(200, json={})

    async with api(outside=outside) as client:
        await client.post("/api/auth/login", json={"email": ann["email"], "password": PASSWORD})
        for issuer in ("https://127.0.0.1/x", "https://169.254.169.254", "http://example.com", "https://localhost/x"):
            r = await client.post("/api/workspace/identity/check", json={"issuer": issuer})
            assert r.status_code == 400, issuer
            r = await client.put("/api/workspace/identity", json={"issuer": issuer, "signInName": "nope"})
            assert r.status_code == 400, issuer
    assert asked == []


async def test_a_provider_that_leaves_the_address_out_of_its_token(w):
    async with w.api() as client:
        await w.configure(client)
        w.idp.userinfo = {"sub": "s-bob", "email": w.bob["email"], "email_verified": True}
        r = await client.get(await w.back(client, "s-bob", email_verified=None))
        assert r.headers["location"] == "/agents"
        client.cookies.clear()
        # One about somebody else is not believed.
        w.idp.userinfo = {"sub": "someone", "email": w.ann["email"], "email_verified": True}
        assert await w.refused(client, "s-new", email_verified=None) == "email"
