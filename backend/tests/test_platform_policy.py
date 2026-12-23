"""What the platform's administrators decide for every workspace, held to where it matters: signing
up, starting a workspace, which AI models, MCP servers and outside agents are used, and the
spending limit."""

import json
import uuid

import pytest

from app.domain.platform_policy import InvalidPolicy, Policy, checked
from app.llm.access import AccessError, engine_access, gemini_access
from app.llm.metering import LimitError, assert_within_limits
from app.security.crypto import encrypt
from tests.conftest import PASSWORD, make_settings, needs_db

SECRETS = make_settings().secrets


def test_with_nothing_decided_everything_is_as_it_was():
    p = Policy.of({})
    assert (p.sign_ups, p.creators, p.monthly_usd, p.providers, p.models) == ("open", "admins", None, None, ())
    assert p.may_sign_up("anyone@anywhere.test") == "" and p.refuses_model("gemini", "gemini-2.5-pro") == ""
    assert p.mcp.permits("any.test") and p.a2a.permits("any.test")
    assert Policy.of(None) == p and Policy.of("junk") == p


def test_something_nobody_recognises_is_the_strictest_choice():
    """A value written by a later version, or by hand, must never open what was closed."""
    p = Policy.of({"signUps": "?", "creators": 1, "monthlyUsd": "lots", "providers": "all", "models": "x", "mcp": {
        "allow": "?"}, "a2a": {"allow": None}})  # fmt: skip
    assert (p.sign_ups, p.creators, p.monthly_usd, p.providers) == ("invited", "platform", 0.0, ())
    assert p.may_sign_up("a@b.test") and p.refuses_model("gemini", "x")
    assert not p.mcp.permits("any.test") and not p.a2a.permits("any.test")


@pytest.mark.parametrize(
    ("policy", "provider", "model", "fine"),
    [
        ({"providers": ["gemini"]}, "gemini", "gemini-2.5-pro", True),
        ({"providers": ["gemini"]}, "openai", "gpt-4o", False),
        ({"models": ["gemini-2.5-*"]}, "gemini", "GEMINI-2.5-flash", True),
        ({"models": ["gemini-2.5-*"]}, "gemini", "gemini-3-pro", False),
        ({"models": ["gpt-4o"]}, "openai", "gpt-4o-mini", False),
    ],
)
def test_which_models(policy, provider, model, fine):
    assert (Policy.of(policy).refuses_model(provider, model) == "") is fine


def test_hosts_are_matched_whole():
    rule = Policy.of({"mcp": {"allow": "listed", "hosts": ["mcp.acme.test", "*.tools.test"]}}).mcp
    assert rule.permits("mcp.acme.test") and rule.permits("a.tools.test")
    for no in ("acme.test", "x.mcp.acme.test", "mcp.acme.test.evil.test", "tools.test", "eviltools.test", ""):
        assert not rule.permits(no), no


@pytest.mark.parametrize(
    "bad",
    [
        {"signUps": "domains"}, {"signUps": "x"}, {"signUpDomains": "acme.test"}, {"signUpDomains": ["@acme"]},
        {"creators": "x"}, {"monthlyUsd": -1}, {"monthlyUsd": True}, {"monthlyUsd": "5"}, {"providers": []},
        {"providers": ["nobody"]}, {"models": ["a b"]}, {"mcp": {"allow": "listed", "hosts": []}},
        {"mcp": {"allow": "x"}}, {"a2a": {"hosts": ["https://x.test/"]}},
    ],
)  # fmt: skip
def test_what_cannot_be_saved(bad):
    with pytest.raises(InvalidPolicy):
        checked({}, bad)


@pytest.fixture
async def ws(seed, own_platform):
    ann = await seed.person("Ann", owns="Acme")

    async def decide(policy: dict) -> None:
        await seed.sql(
            f"insert into {own_platform}.platform_settings (id, policy) values (true, cast(:p as jsonb))"
            " on conflict (id) do update set policy = excluded.policy",
            p=json.dumps(policy),
        )

    return {"ann": ann, "org": ann["org"], "decide": decide}


@needs_db
async def test_signing_up(api, seed, ws):
    def new(domain: str = "acme.test") -> dict:
        return {"email": f"{uuid.uuid4().hex[:10]}@{domain}", "password": PASSWORD, "name": "New"}

    async def joined(client) -> None:
        me = (await client.get("/api/me")).json()
        seed.orgs.append(me["org_id"]) if me["org_id"] not in seed.orgs else None
        seed.users.append(me["id"])
        client.cookies.clear()

    async with api() as client:
        assert (await client.get("/api/auth/options")).json() == {"signUps": "open", "signUpDomains": []}
        assert (await client.post("/api/auth/register", json=new("other.test"))).status_code == 200
        await joined(client)
        await ws["decide"]({"signUps": "domains", "signUpDomains": ["acme.test"]})
        assert (await client.get("/api/auth/options")).json() == {"signUps": "domains", "signUpDomains": ["acme.test"]}
        assert (await client.post("/api/auth/register", json=new())).status_code == 200
        await joined(client)
        for bad in ("other.test", "sub.acme.test", "acme.test.evil.test"):
            r = await client.post("/api/auth/register", json=new(bad))
            assert r.status_code == 403 and "invite you" in r.json()["error"], bad
        await ws["decide"]({"signUps": "invited"})
        r = await client.post("/api/auth", json={"action": "register", **new()})  # the older way in
        assert r.status_code == 403
        # An invitation still brings somebody in, whatever their address.
        await client.post("/api/auth/login", json={"email": ws["ann"]["email"], "password": PASSWORD})
        dee = new("other.test")
        link = (await client.post("/api/members", json={"email": dee["email"], "role": "builder"})).text
        token = link.split("invite=")[1].split('"')[0]
        client.cookies.clear()
        r = await client.post("/api/auth/register", json={**dee, "invite": token})
        assert r.json() == {"ok": True, "joined": "Acme"}, r.text
        await joined(client)


@needs_db
async def test_who_may_start_a_workspace(api, seed, ws, own_platform):
    async with api() as client:
        await client.post("/api/auth/login", json={"email": ws["ann"]["email"], "password": PASSWORD})

        async def start() -> int:
            r = await client.post("/api/workspace", json={"action": "create", "name": "Another"})
            if r.status_code == 200:
                seed.orgs.append(r.json()["orgId"])
            return r.status_code

        assert await start() == 200
        await ws["decide"]({"creators": "platform"})
        assert await start() == 403
        await seed.sql(
            f"insert into {own_platform}.platform_admins (user_id) values (cast(:u as uuid))", u=ws["ann"]["id"]
        )
        assert await start() == 200


@needs_db
async def test_models_are_refused_wherever_a_call_would_be_made(api, seed, ws):
    await seed.sql(
        "insert into connections (org_id, name, kind, config, secret_enc) values"
        " (cast(:o as uuid), 'G', 'gemini', '{}', :s), (cast(:o as uuid), 'O', 'openai', '{}', :s)",
        o=ws["org"], s=encrypt("k", SECRETS),
    )  # fmt: skip
    async with api() as client:
        state = client._transport.app.state
        from app.engine.context import Deps

        keys = Deps.of(client._transport.app).keys
        async with state.sessionmaker() as s:
            assert (await engine_access(s, ws["org"], keys, "openai", "gpt-4o")).engine == "openai"
            await ws["decide"]({"providers": ["gemini"]})
            with pytest.raises(AccessError, match="AI providers your platform administrator"):
                await engine_access(s, ws["org"], keys, "openai", "gpt-4o")
            assert (await gemini_access(s, ws["org"], keys)).engine == "gemini"
            await ws["decide"]({"models": ["claude-*"]})
            with pytest.raises(AccessError, match="is not one your platform administrator allows"):
                await gemini_access(s, ws["org"], keys)
        # A key for a provider that is ruled out is not taken either.
        await ws["decide"]({"providers": ["gemini"]})
        await client.post("/api/auth/login", json={"email": ws["ann"]["email"], "password": PASSWORD})
        r = await client.post("/api/connections", json={"name": "C", "kind": "anthropic", "config": {}, "secret": "k"})
        assert r.status_code == 400 and "does not allow" in r.json()["detail"]


@needs_db
@pytest.mark.parametrize(("kind", "url"), [("mcp", "https://mcp.example.com/mcp"), ("a2a", "https://a.example.com/")])
async def test_servers_and_outside_agents_are_refused_when_they_are_added(api, ws, kind, url):
    async with api(mcp_allow_private_urls=True, a2a_allow_private_urls=True) as client:
        await client.post("/api/auth/login", json={"email": ws["ann"]["email"], "password": PASSWORD})

        async def add(address: str):
            body = {"name": f"C{uuid.uuid4().hex[:6]}", "kind": kind, "config": {"url": address, "auth": "none"}}
            return await client.post("/api/connections", json=body)

        assert (await add(url)).status_code == 200
        await ws["decide"]({kind: {"allow": "listed", "hosts": ["ok.example.com"]}})
        r = await add(url)
        assert r.status_code == 400 and "your platform administrator allows" in r.json()["detail"]
        ok = await add("https://ok.example.com/x")
        assert ok.status_code == 200
        at = f"/api/connections/{ok.json()['connection']['id']}"
        assert (await client.patch(at, json={"config": {"url": url, "auth": "none"}})).status_code == 400
        await ws["decide"]({kind: {"allow": "off"}})
        r = await add("https://ok.example.com/x")
        assert r.status_code == 400 and "switched off" in r.json()["detail"]
        assert (await client.get(f"{at}/mcp")).json()["enabled"] is False
        assert (await client.patch(at, json={"name": "Renamed"})).status_code == 200  # it can still be tidied up


@needs_db
async def test_the_spending_limit_stops_the_next_call_and_says_who_can_raise_it(api, seed, ws):
    async with api() as client, client._transport.app.state.sessionmaker() as s:

        async def spend(usd: float, ago: str = "0 days", replayed: bool = False) -> None:
            await seed.sql(
                "insert into usage_events (org_id, provider, model, feature, cost_usd, at, replayed)"
                " values (cast(:o as uuid), 'gemini', 'm', 'drafting', :c, now() - cast(cast(:a as text) as interval),"
                " :r)", o=ws["org"], c=usd, a=ago, r=replayed,
            )  # fmt: skip

        async def check() -> None:
            await assert_within_limits(s, SECRETS, ws["org"], "gemini")

        await spend(50, ago="40 days")
        await spend(50, replayed=True)
        await spend(9.99)
        await check()
        await ws["decide"]({"monthlyUsd": 10})
        await check()
        await spend(0.02)
        with pytest.raises(LimitError, match=r"monthly spending limit of \$10.00, set by your platform"):
            await check()
        # Another key, or another provider, is no way round it.
        with pytest.raises(LimitError):
            await assert_within_limits(s, SECRETS, ws["org"], "openai")
        await seed.sql("insert into org_controls (org_id, monthly_usd) values (cast(:o as uuid), 20)", o=ws["org"])
        await check()
        await seed.sql("update org_controls set monthly_usd = 0 where org_id = cast(:o as uuid)", o=ws["org"])
        with pytest.raises(LimitError):
            await check()
