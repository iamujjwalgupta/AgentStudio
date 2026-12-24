"""The platform's administration, on a real database: who may use it, what it does to workspaces
and people, that it cannot read what is in a workspace unless its owner lets it, and that all of
it is on record."""

import json
import time
import uuid

import httpx
import pytest

from app.main import create_app
from app.repositories.platform import controls, policy
from app.security.sessions import issue_token
from tests.conftest import PASSWORD, make_settings, needs_db

pytestmark = needs_db
MARK = "the-private-words"


class Desk:
    """Pat runs the platform and works in a workspace of their own; Ann owns Acme, Bob builds there."""

    def __init__(self, seed, schema: str) -> None:
        self.seed, self.schema = seed, schema

    async def set_up(self) -> "Desk":
        self.pat = await self.seed.person("Pat", owns="Platform team")
        self.ann, self.bob = await self.seed.person("Ann", owns="Acme"), await self.seed.person("Bob", owns="Bob Co")
        self.org = self.ann["org"]
        await self.seed.join(self.bob["id"], self.org, "builder")
        await self.make_admin(self.pat)
        return self

    async def make_admin(self, who) -> None:
        await self.seed.sql(
            f"insert into {self.schema}.platform_admins (user_id, granted_by_name) values (cast(:u as uuid), 'Test')",
            u=who["id"],
        )

    async def login(self, client, who, org: str | None = None) -> None:
        client.cookies.clear()
        client.headers.pop("x-platform-token", None)
        r = await client.post("/api/auth/login", json={"email": who["email"], "password": PASSWORD})
        assert r.status_code == 200, r.text
        if org:
            assert (await client.post("/api/workspace", json={"orgId": org})).status_code == 200

    async def enter(self, client, who=None) -> None:
        await self.login(client, who or self.pat)
        r = await client.post("/api/platform/enter", json={"password": PASSWORD})
        assert r.status_code == 200, r.text
        client.headers["x-platform-token"] = r.json()["token"]

    async def trail(self) -> list[tuple]:
        return await self.seed.sql(
            f"select action, actor_name, org_name, detail from {self.schema}.platform_audit_events order by id"
        )

    async def org_trail(self, org: str | None = None) -> list[tuple]:
        return await self.seed.sql(
            "select action, actor_name, detail from audit_events where org_id = cast(:o as uuid) order by id",
            o=org or self.org,
        )


@pytest.fixture
async def d(seed, own_platform) -> Desk:
    return await Desk(seed, own_platform).set_up()


async def ok(r: httpx.Response) -> dict:
    assert r.status_code == 200, (r.request.url, r.status_code, r.text)
    return r.json()


def platform_routes() -> list[tuple[str, str]]:
    paths = create_app(make_settings()).openapi()["paths"]
    return [(m.upper(), p) for p, methods in paths.items() for m in methods if p.startswith("/api/platform")]


async def test_only_platform_administrators_who_confirmed_their_password(api, d, seed):
    routes = platform_routes()
    assert len(routes) >= 18
    values = {"org_id": d.org, "user_id": d.bob["id"], "action": "disable", "run_id": str(uuid.uuid4())}

    async def every(client, expect: int, code: str | None = None) -> None:
        for method, path in routes:
            if path in ("/api/platform/me", "/api/platform/enter"):
                continue
            r = await client.request(method, path.format(**values), json={"reason": "x", "email": d.ann["email"]})
            assert r.status_code == expect, (method, path, r.text)
            assert code is None or r.json().get("code") == code

    async with api() as client:
        await every(client, 401)
        # A workspace's owner is nobody here, whatever they send.
        await d.login(client, d.ann)
        client.headers["x-platform-token"] = "x"
        await every(client, 403)
        assert (await client.get("/api/platform/me")).status_code == 403
        assert (await client.post("/api/platform/enter", json={"password": PASSWORD})).status_code == 403
        assert (await client.get("/api/me")).json()["platform_admin"] is False
        # An administrator's cookie alone is not enough: a page shown from this site could send it.
        await d.login(client, d.pat)
        assert (await client.get("/api/me")).json()["platform_admin"] is True
        await every(client, 403, "platform_closed")
        r = await client.post("/api/platform/enter", json={"password": "wrong"})
        assert r.status_code == 403 and "not your password" in r.json()["detail"]
        until = (await client.post("/api/platform/enter", json={"password": PASSWORD})).json()
        assert "set-cookie" not in r.headers and set(until) == {"token", "until"}
        client.headers["x-platform-token"] = until["token"]
        await ok(await client.get("/api/platform/workspaces"))
        # The token is that session's alone, ends by itself, and ends with the session.
        cookies = dict(client.cookies)
        client.cookies.clear()
        await client.post("/api/auth/login", json={"email": d.pat["email"], "password": PASSWORD})
        assert (await client.get("/api/platform/workspaces")).json()["code"] == "platform_closed"
        client.cookies.clear()
        client.cookies.update(cookies)
        await seed.sql(
            "update auth_sessions set platform_until = now() - interval '1 second' where user_id = cast(:u as uuid)"
            " and platform_until is not null", u=d.pat["id"],
        )  # fmt: skip
        assert (await client.get("/api/platform/workspaces")).json()["code"] == "platform_closed"
        await d.enter(client)
        await client.post("/api/auth/logout")
        assert (await client.get("/api/platform/workspaces")).status_code == 401
        # The role taken away closes it at the next request.
        await d.enter(client)
        await seed.sql(f"delete from {d.schema}.platform_admins")
        assert (await client.get("/api/platform/workspaces")).status_code == 403
        # A session that is not kept (the Next.js app's) cannot be opened.
        await d.make_admin(d.pat)
        old = issue_token(d.pat["id"], make_settings().auth_secret.get_secret_value(), now=int(time.time()) - 5)
        client.cookies.clear()
        r = await client.post(
            "/api/platform/enter", json={"password": PASSWORD}, headers={"cookie": f"as_session={old}"}
        )
        assert r.status_code == 409
    said = [a for a, *_ in await d.trail()]
    assert "Failed to confirm their password for the platform pages" in said and "Opened the platform pages" in said


async def test_the_directory_of_workspaces(api, d, seed):
    agent = await seed.agent(d.org, MARK)
    await seed.run(d.org, agent)
    await seed.sql(
        "insert into usage_events (org_id, provider, model, feature, cost_usd)"
        " values (cast(:o as uuid), 'gemini', 'm', 'agent_run', 1.5)", o=d.org,
    )  # fmt: skip
    async with api() as client:
        await d.enter(client)
        found = await ok(await client.get("/api/platform/workspaces", params={"q": d.ann["email"]}))
        [acme] = found["workspaces"]
        assert (acme["name"], acme["members"], acme["publishedAgents"], acme["runs30Days"]) == ("Acme", 2, 1, 1)
        assert acme["spentThisMonth"] == 1.5 and acme["owner"]["email"] == d.ann["email"]
        assert acme["singleSignOn"] == "off" and acme["suspendedAt"] is None and found["total"] == 1
        one = await ok(await client.get(f"/api/platform/workspaces/{d.org}"))
        assert {(p["email"], p["role"]) for p in one["people"]} == {
            (d.ann["email"], "admin"),
            (d.bob["email"], "builder"),
        }
        assert one["mayReadRuns"] is None and one["support"] == []
        assert MARK not in json.dumps([found, one])  # not even what its agents are called
        assert (await client.get(f"/api/platform/workspaces/{uuid.uuid4()}")).status_code == 404
        assert (await client.get("/api/platform/workspaces/nonsense")).status_code == 404
        assert (await ok(await client.get("/api/platform/workspaces", params={"q": "%"})))["total"] == 0


async def test_a_workspace_for_somebody(api, d, seed):
    n = uuid.uuid4().hex[:8]
    async with api() as client:
        await d.enter(client)
        made = await ok(
            await client.post(
                "/api/platform/workspaces",
                json={"name": "Tax desk", "ownerEmail": d.bob["email"].upper(), "timezone": "Asia/Calcutta"},
            )
        )
        seed.orgs.append(made["id"])
        assert made["link"] is None
        await d.login(client, d.bob, made["id"])
        me = (await client.get("/api/me")).json()
        assert me["is_owner"] is True and me["timezone"] == "Asia/Kolkata"

        # Somebody with no account: it is theirs once they accept, and has nobody in it before.
        await d.enter(client)
        await ok(await client.put("/api/platform/policy", json={"signUps": "invited"}))
        email = f"dee-{n}@example.test"
        made = await ok(await client.post("/api/platform/workspaces", json={"name": "Audit", "ownerEmail": email}))
        seed.orgs.append(made["id"])
        token = made["link"].split("invite=")[1]
        client.cookies.clear()
        r = await client.post(
            "/api/auth/register", json={"email": email, "password": PASSWORD, "name": "Dee", "invite": token}
        )
        assert r.json() == {"ok": True, "joined": "Audit"}
        me = (await client.get("/api/me")).json()
        seed.users.append(me["id"])
        assert me["is_owner"] is True and me["org_id"] == made["id"] and me["platform_admin"] is False
        await d.enter(client)
        for bad in ({"name": "", "ownerEmail": email}, {"name": "X", "ownerEmail": "nobody"}):
            assert (await client.post("/api/platform/workspaces", json=bad)).status_code == 400


async def test_suspending_and_reactivating(api, d, seed):
    agent = await seed.agent(d.org, "Desk", spec={"purpose": "x", "steps": ["y"]})
    waiting = await seed.run(d.org, agent, status="awaiting_approval")
    running = await seed.run(d.org, agent, status="running")
    async with api() as client:
        await d.login(client, d.ann)
        made = (await client.post("/api/api-keys", json={"name": "K"})).json()
        key = next(v for v in made.values() if isinstance(v, str) and len(v) > 30 and v.startswith("as"))
        await d.enter(client)
        at = f"/api/platform/workspaces/{d.org}"
        assert (await client.post(f"{at}/suspend", json={"reason": " "})).status_code == 400
        out = await ok(await client.post(f"{at}/suspend", json={"reason": "Unpaid invoice"}))
        assert out["suspendedAt"] and out["suspendedWhy"] == "Unpaid invoice"
        assert (await client.post(f"{at}/suspend", json={"reason": "x"})).status_code == 409

        # Its owner, who belongs nowhere else, is told why; Bob keeps his own workspace.
        client.cookies.clear()
        await client.post("/api/auth/login", json={"email": d.ann["email"], "password": PASSWORD})
        r = await client.get("/api/me")
        assert r.status_code == 403 and r.json()["code"] == "suspended" and "Unpaid invoice" in r.json()["detail"]
        for path in ("/api/connections", f"/api/agents/{agent}", f"/api/runs/{waiting}"):
            assert (await client.get(path)).status_code == 403
        r = await client.post("/api/runs", json={"agentId": agent, "input": "x"})
        assert r.status_code == 403
        await d.login(client, d.bob)
        me = (await client.get("/api/me")).json()
        assert me["org_id"] == d.bob["org"]
        assert next(m for m in me["memberships"] if m["org_id"] == d.org)["blocked"] == "suspended"
        assert (await client.post("/api/workspace", json={"orgId": d.org})).status_code == 403
        client.cookies.clear()
        r = await client.post(
            f"/api/v1/agents/{agent}/invoke", json={"input": "x"}, headers={"authorization": f"Bearer {key}"}
        )
        assert r.status_code in (401, 403) and "suspended" in r.text
        # What was being worked on stops; what waits for a decision waits.
        states = dict(await seed.sql("select id::text, status from runs where org_id = cast(:o as uuid)", o=d.org))
        assert states == {waiting: "awaiting_approval", running: "cancelled"}

        await d.enter(client)
        out = await ok(await client.post(f"{at}/reactivate"))
        assert out["suspendedAt"] is None and out["suspendedWhy"] is None
        assert (await client.post(f"{at}/reactivate")).status_code == 409
        await d.login(client, d.ann)
        assert (await client.get(f"/api/runs/{waiting}")).json()["run"]["status"] == "awaiting_approval"
    # On record in both places.
    for action in ("Suspended workspace", "Reactivated workspace"):
        assert (action, "Pat", "Acme") in [t[:3] for t in await d.trail()]
        assert (action, "Pat (platform)") in [t[:2] for t in await d.org_trail()]


async def test_nothing_starts_or_calls_a_model_while_suspended(api, d, seed):
    """Whichever way it would start: not only through the pages, which are closed anyway."""
    from app.engine.context import Deps
    from app.engine.orchestrator import RunRefused, start_run
    from app.llm.metering import LimitError, assert_within_limits

    agent = await seed.agent(d.org, "Desk", spec={"purpose": "x", "steps": ["y"]})
    await seed.sql(
        "insert into org_controls (org_id, suspended_at, suspended_why) values (cast(:o as uuid), now(), 'Z')",
        o=d.org,
    )
    async with api() as client:
        deps = Deps.of(client._transport.app)
        with pytest.raises(RunRefused, match="suspended"):
            await start_run(
                deps, org_id=d.org, agent_id=agent, spec={"purpose": "x", "steps": ["y"]}, version=1, input="x",
                user={"id": d.ann["id"], "name": "Ann"},
            )  # fmt: skip
        async with deps.session() as s:
            with pytest.raises(LimitError, match="Reason: Z"):
                await assert_within_limits(s, deps.settings.secrets, d.org, "gemini")
            await assert_within_limits(s, deps.settings.secrets, d.bob["org"], "gemini")
    assert await seed.sql("select 1 from runs where org_id = cast(:o as uuid)", o=d.org) == []


async def test_the_spending_limit(api, d, seed):
    async with api() as client:
        await d.enter(client)
        at = f"/api/platform/workspaces/{d.org}"
        assert (await client.patch(at, json={"monthlyUsd": -1})).status_code == 400
        assert (await client.patch(at, json={"monthlyUsd": "lots"})).status_code == 400
        out = await ok(await client.patch(at, json={"monthlyUsd": 25}))
        assert (out["ownLimit"], out["limit"]) == (25.0, 25.0)
        out = await ok(await client.put("/api/platform/policy", json={"monthlyUsd": 10}))
        assert out["policy"]["monthlyUsd"] == 10
        # Its own limit wins over the platform's; without one it has the platform's.
        assert (await ok(await client.get(at)))["limit"] == 25.0
        out = await ok(await client.patch(at, json={"monthlyUsd": None}))
        assert (out["ownLimit"], out["limit"]) == (None, 10.0)
        async with client._transport.app.state.sessionmaker() as s:
            assert (await controls(s, d.org)).monthly_usd == 10.0
            assert (await controls(s, d.org)).own_limit is False
        await ok(await client.patch(at, json={"monthlyUsd": 1}))
        await d.login(client, d.ann)
        # Ann sees it, and cannot move it.
        usage = (await client.get("/api/usage")).json()
        assert usage["platformLimit"]["usd"] == 1
    changes = [t[3] for t in await d.trail() if t[0] == "Changed the workspace's spending limit"]
    assert changes == [{"from": None, "to": 25.0}, {"from": 25.0, "to": None}, {"from": None, "to": 1.0}]


async def test_run_contents_need_the_owners_leave(api, d, seed):
    agent = await seed.agent(d.org, "Desk")
    run = await seed.run(d.org, agent)
    elsewhere = await seed.run(d.bob["org"], await seed.agent(d.bob["org"], "Other"))
    await seed.sql("update runs set input = :m, output = :m where id = cast(:r as uuid)", m=MARK, r=run)
    await seed.approval(d.org, run)
    quinn = await seed.person("Quinn")
    await d.make_admin(quinn)
    at = f"/api/platform/workspaces/{d.org}"
    async with api() as client:

        async def closed() -> None:
            for path in (f"{at}/runs", f"{at}/runs/{run}"):
                r = await client.get(path)
                assert r.status_code == 403 and "private" in r.json()["detail"] and MARK not in r.text

        await d.enter(client)
        await closed()
        # Being an administrator opens none of the workspace's own pages either.
        assert (await client.get(f"/api/runs/{run}")).status_code == 404
        assert (await client.post("/api/workspace", json={"orgId": d.org})).status_code == 403
        assert (await client.post(f"{at}/support-access", json={"reason": ""})).status_code == 400
        out = await ok(await client.post(f"{at}/support-access", json={"reason": "Ticket 12: a run that failed"}))
        assert out["support"][0]["status"] == "requested" and out["mayReadRuns"] is None
        assert (await client.post(f"{at}/support-access", json={"reason": "again"})).status_code == 409
        await closed()

        # Only the owner decides; asking oneself does not count.
        await d.login(client, d.bob, d.org)
        assert (await client.get("/api/workspace/support-access")).status_code == 403
        await d.login(client, d.ann)
        [asked] = (await ok(await client.get("/api/workspace/support-access")))["requests"]
        assert asked["reason"] == "Ticket 12: a run that failed" and asked["requestedBy"] == "Pat"
        decide = f"/api/workspace/support-access/{asked['id']}"
        assert (await client.post(decide, json={"action": "approve", "hours": 9999})).status_code == 400
        await ok(await client.post(decide, json={"action": "approve", "hours": 1}))
        assert (await client.post(decide, json={"action": "approve", "hours": 1})).status_code == 409

        # Leave is for the one who asked, for that workspace, for that long.
        await d.enter(client, quinn)
        await closed()
        await d.enter(client)
        listed = await ok(await client.get(f"{at}/runs"))
        assert [r["id"] for r in listed["runs"]] == [run]
        read = await ok(await client.get(f"{at}/runs/{run}"))
        assert read["run"]["input"] == MARK and len(read["approvals"]) == 1
        assert (await client.get(f"{at}/runs/{elsewhere}")).status_code == 404
        r = await client.get(f"/api/platform/workspaces/{d.bob['org']}/runs/{elsewhere}")
        assert r.status_code == 403
        await seed.sql("update support_access set expires_at = now() where org_id = cast(:o as uuid)", o=d.org)
        await closed()
        await seed.sql(
            "update support_access set expires_at = now() + interval '1 hour' where org_id = cast(:o as uuid)", o=d.org
        )
        await d.login(client, d.ann)
        await ok(await client.post(decide, json={"action": "end"}))
        await d.enter(client)
        await closed()
    theirs = [(a, w) for a, w, _ in await d.org_trail()]
    for action, who in (
        ("Asked to read the workspace's runs", "Pat"), ("Let the platform administrator read runs", "Ann"),
        ("Read the list of runs (platform support)", "Pat (platform)"),
        ("Read a run (platform support)", "Pat (platform)"),
        ("Ended the platform administrator's leave to read runs", "Ann"),
    ):  # fmt: skip
        assert (action, who) in theirs, action
        assert action in [t[0] for t in await d.trail()], action
    [(about,)] = await seed.sql(
        "select entity_id::text from audit_events where org_id = cast(:o as uuid) and entity = 'run'", o=d.org
    )
    assert about == run  # so that the workspace's trail links to the run that was read
    assert MARK not in str(await d.trail())


async def test_people(api, d, seed):
    async with api() as client:
        await d.login(client, d.bob, d.org)
        bobs = dict(client.cookies)
        await d.enter(client)
        [bob] = (await ok(await client.get("/api/platform/people", params={"q": d.bob["email"]})))["people"]
        assert {(w["name"], w["role"]) for w in bob["workspaces"]} == {("Acme", "builder"), ("Bob Co", "owner")}
        assert "password" not in json.dumps(bob)
        at = f"/api/platform/people/{d.bob['id']}"
        await ok(await client.post(f"{at}/sign-out"))
        keep, token = dict(client.cookies), client.headers["x-platform-token"]

        async def bob_in() -> int:
            client.cookies.clear()
            client.cookies.update(bobs)
            status = (await client.get("/api/me")).status_code
            client.cookies.clear()
            client.cookies.update(keep)
            client.headers["x-platform-token"] = token
            return status

        assert await bob_in() == 401
        await ok(await client.post(f"{at}/disable"))
        assert (await client.post(f"{at}/disable")).status_code == 409
        client.cookies.clear()
        r = await client.post("/api/auth/login", json={"email": d.bob["email"], "password": PASSWORD})
        assert r.status_code == 403
        client.cookies.update(keep)
        await ok(await client.post(f"{at}/enable"))
        await d.login(client, d.bob)
        await d.enter(client)
        # Not oneself, not another administrator, and nothing that is not one of the three.
        assert (await client.post(f"/api/platform/people/{d.pat['id']}/disable")).status_code == 409
        await d.make_admin(d.ann)
        assert (await client.post(f"/api/platform/people/{d.ann['id']}/disable")).status_code == 409
        assert (await client.post(f"{at}/delete")).status_code == 404
        assert (await client.post(f"/api/platform/people/{uuid.uuid4()}/enable")).status_code == 404
    for org in (d.org, d.bob["org"]):
        assert ("Switched off an account", "Pat (platform)") in [t[:2] for t in await d.org_trail(org)]


async def test_who_administers_the_platform(api, d, seed):
    async with api() as client:
        await d.enter(client)
        r = await client.delete(f"/api/platform/admins/{d.pat['id']}")
        assert r.status_code == 409 and "at least one" in r.json()["detail"]
        assert (await client.post("/api/platform/admins", json={"email": "no@example.test"})).status_code == 404
        out = await ok(await client.post("/api/platform/admins", json={"email": d.ann["email"]}))
        assert {a["name"] for a in out["admins"]} == {"Ann", "Pat"}
        assert (await client.post("/api/platform/admins", json={"email": d.ann["email"]})).status_code == 409
        # An account a workspace's own provider looks after cannot: whoever runs that would run this.
        await seed.sql(
            "update users set managed_by_org = cast(:o as uuid) where id = cast(:u as uuid)",
            o=d.bob["org"], u=d.bob["id"],
        )  # fmt: skip
        assert (await client.post("/api/platform/admins", json={"email": d.bob["email"]})).status_code == 409
        await d.enter(client, d.ann)
        await ok(await client.delete(f"/api/platform/admins/{d.pat['id']}"))
        await d.login(client, d.pat)
        assert (await client.post("/api/platform/enter", json={"password": PASSWORD})).status_code == 403
    said = [(a, w) for a, w, *_ in await d.trail()]
    assert ("Added a platform administrator", "Pat") in said and ("Removed a platform administrator", "Ann") in said


async def test_changing_a_workspaces_name_and_owner(api, d):
    async with api() as client:
        await d.enter(client)
        at = f"/api/platform/workspaces/{d.org}"
        out = await ok(await client.patch(at, json={"name": "Acme Group", "ownerEmail": d.bob["email"]}))
        assert out["name"] == "Acme Group" and out["owner"]["id"] == d.bob["id"]
        r = await client.patch(at, json={"ownerEmail": d.pat["email"]})
        assert r.status_code == 409 and "already be a member" in r.json()["detail"]
        # An administrator cannot give a workspace to themselves by being nobody in it.
        await d.login(client, d.bob, d.org)
        assert (await client.get("/api/me")).json()["is_owner"] is True
    assert ("Changed the workspace's owner", "Pat (platform)") in [t[:2] for t in await d.org_trail()]


async def test_the_trail_can_be_searched_and_downloaded(api, d):
    async with api() as client:
        await d.enter(client)
        await ok(await client.patch(f"/api/platform/workspaces/{d.org}", json={"name": "=cmd()"}))
        await ok(await client.patch(f"/api/platform/workspaces/{d.bob['org']}", json={"name": "Bobs"}))
        found = await ok(await client.get("/api/platform/audit", params={"q": "Renamed"}))
        assert [e["workspace"]["name"] for e in found["events"]] == ["Bobs", "=cmd()"] and found["next"] is None
        only = await ok(await client.get("/api/platform/audit", params={"workspace": d.org}))
        assert [e["action"] for e in only["events"]] == ["Renamed workspace"]
        older = await ok(await client.get("/api/platform/audit", params={"before": found["events"][1]["id"]}))
        assert [e["action"] for e in older["events"]] == ["Opened the platform pages"]
        r = await client.get("/api/platform/audit", params={"format": "csv"})
        assert r.headers["content-type"].startswith("text/csv") and "Renamed workspace" in r.text
        assert ",=cmd()" not in r.text  # nothing a spreadsheet would run


async def test_the_command_line_makes_the_first_administrator(d, seed, monkeypatch, capsys):
    """The way in when there is nobody to ask. Runs against this test's own list."""
    import asyncio

    from app import platform_admin as cli
    from app.db.session import build_engine
    from tests.conftest import TEST_DATABASE_URL

    def own(url: str):
        from sqlalchemy import event

        engine = build_engine(url)

        @event.listens_for(engine.sync_engine, "connect")
        def first(connection, _record) -> None:
            cursor = connection.cursor()
            cursor.execute(f"set search_path to {d.schema}, public, pg_temp")
            cursor.close()
            connection.commit()

        return engine

    monkeypatch.setattr(cli, "build_engine", own)
    monkeypatch.setattr(cli, "get_settings", lambda: make_settings(database_url=TEST_DATABASE_URL))

    def run(*argv: str) -> tuple[int, str]:
        code = cli.main(list(argv))
        said = capsys.readouterr()
        return code, said.out + said.err

    async def go(*argv: str) -> tuple[int, str]:
        return await asyncio.to_thread(run, *argv)

    assert (await go("grant", "nobody@example.test"))[0] == 1
    assert await go("grant", d.ann["email"]) == (0, "Done.\n")
    code, listed = await go("list")
    assert code == 0 and d.ann["email"] in listed and "Command line on the server" in listed
    assert (await go("revoke", d.ann["email"]))[0] == 0
    code, said = await go("revoke", d.pat["email"])
    assert code == 1 and "at least one" in said
    assert [t[:2] for t in await d.trail()] == [
        ("Added a platform administrator", "Command line on the server"),
        ("Removed a platform administrator", "Command line on the server"),
    ]


async def test_the_policy_is_kept_checked_and_on_record(api, d):
    async with api() as client:
        await d.enter(client)
        first = await ok(await client.get("/api/platform/policy"))
        assert first["policy"] == {
            "signUps": "open", "signUpDomains": [], "creators": "admins", "monthlyUsd": None, "providers": None,
            "models": [], "mcp": {"allow": "any", "hosts": []}, "a2a": {"allow": "any", "hosts": []},
        }  # fmt: skip
        assert {"id", "label"} == set(first["providers"][0]) and first["installation"]["mcp"]["off"] is False
        await ok(await client.put("/api/platform/policy", json={"mcp": {"allow": "listed", "hosts": ["*.acme.test"]}}))
        out = await ok(await client.put("/api/platform/policy", json={"creators": "platform"}))
        assert out["policy"]["mcp"]["hosts"] == ["*.acme.test"] and out["policy"]["creators"] == "platform"
        assert (await client.put("/api/platform/policy", json={"signUps": "whoever"})).status_code == 400
        await ok(await client.put("/api/platform/policy", json={"creators": "platform"}))  # no change, no line
        async with client._transport.app.state.sessionmaker() as s:
            assert (await policy(s)).creators == "platform"
    changes = [t[3] for t in await d.trail() if t[0] == "Changed platform policy"]
    assert len(changes) == 2 and changes[1] == {"creators": {"from": "admins", "to": "platform"}}
