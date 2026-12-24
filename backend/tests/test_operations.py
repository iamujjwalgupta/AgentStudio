# ruff: noqa: F811 - pytest fixtures imported from other test modules
"""Operations and an agent's health: the figures against ones worked out by hand, what needs
attention and when it no longer does, who may change the rules, and that each workspace hears
once, of its own agents only."""

import json
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.domain.alert_rules import KINDS, RulesRefused, checked, defaults, rules_of
from app.engine import alerts as worker
from app.engine.context import Deps
from app.repositories.operations import findings
from tests.conftest import PASSWORD, make_settings, needs_db
from tests.test_engine_action_log import NOTE, WRITER, Model, ws  # noqa: F401 - fixtures
from tests.test_figures import call, say

HOOK = "https://hooks.slack.com/services/T/B/x"


class Shop:
    def __init__(self, seed) -> None:
        self.seed = seed

    async def set_up(self) -> "Shop":
        self.ann, self.bob, self.eve = [await self.seed.person(n) for n in ("Ann", "Bob", "Eve")]
        self.org = self.ann["org"]
        await self.seed.join(self.bob["id"], self.org, "builder")
        self.agent = await self.seed.agent(self.org, "Month end")
        self.other = await self.seed.agent(self.org, "Invoices")
        self.theirs = await self.seed.agent(self.eve["org"], "Eve's own")
        return self

    async def run(self, agent: str | None = None, *, org: str | None = None, ago: float = 2, took: float | None = 60,
                  status: str = "completed", **cols: Any) -> str:  # fmt: skip
        """A run that began `ago` hours ago and took `took` seconds."""
        start = datetime.now(UTC) - timedelta(hours=ago)
        ended = start + timedelta(seconds=took) if took is not None and status not in OPEN else None
        values = {
            "org_id": org or self.org, "agent_id": agent or self.agent, "spec": {}, "status": status,
            "started_at": start, "ended_at": ended, **cols,
        }  # fmt: skip
        types = {"org_id": "uuid", "agent_id": "uuid", "spec": "jsonb", "review": "jsonb", "started_at": "timestamptz",
                 "ended_at": "timestamptz", "cost_usd": "numeric", "locked_at": "timestamptz"}  # fmt: skip
        [(rid,)] = await self.seed.sql(
            f"insert into runs ({', '.join(values)}) values "
            f"({', '.join(f'cast(:{k} as {types[k]})' if k in types else f':{k}' for k in values)}) returning id::text",
            **{k: json.dumps(v) if types.get(k) == "jsonb" else v for k, v in values.items()},
        )
        return rid

    async def approval(self, run: str, *, ago: float, waited: float | None, status: str = "approved") -> None:
        """Asked for `ago` hours ago, answered `waited` seconds later."""
        asked = datetime.now(UTC) - timedelta(hours=ago)
        await self.seed.sql(
            """insert into approvals (run_id, org_id, tool, tool_use_id, payload, status, created_at, decided_at)
               select id, org_id, 'send_email', 't', '{}', :s, :a, cast(:d as timestamptz)
                 from runs where id = cast(:r as uuid)""",
            r=run, s=status, a=asked, d=asked + timedelta(seconds=waited) if waited is not None else None,
        )  # fmt: skip

    async def step(self, run: str, tool: str, status: str = "ok", ms: int = 100, output: Any = None) -> None:
        await self.seed.sql(
            """insert into run_steps (run_id, idx, kind, tool, title, output, status, duration_ms)
               values (cast(:r as uuid), 0, 'tool', :t, :t, cast(:o as jsonb), :s, :ms)""",
            r=run, t=tool, s=status, ms=ms, o=json.dumps(output),
        )  # fmt: skip

    async def spent(self, usd: float, days_ago: float, agent: str | None = None) -> None:
        await self.seed.sql(
            """insert into usage_events (org_id, provider, model, feature, agent_id, input_tokens, output_tokens,
                                         cache_read_tokens, cache_write_tokens, cost_usd, at)
               values (cast(:o as uuid), 'gemini', 'm', 'agent_run', cast(:a as uuid), 1, 1, 0, 0, :c,
                       now() - make_interval(secs => :d * 86400))""",
            o=self.org, a=agent or self.agent, c=usd, d=days_ago,
        )  # fmt: skip

    async def found(self, rules: dict | None = None, *, org: str | None = None, recovering: bool = False) -> list[dict]:
        async with async_sessionmaker(self.seed.engine)() as s:
            return await findings(s, org or self.org, {**defaults(), **(rules or {})}, recovering=recovering)

    async def login(self, client, who) -> None:
        client.cookies.clear()
        assert (
            await client.post("/api/auth/login", json={"email": who["email"], "password": PASSWORD})
        ).status_code == 200
        if who is self.bob:
            assert (await client.post("/api/workspace", json={"orgId": self.org})).status_code == 200


OPEN = ("running", "awaiting_approval", "awaiting_outcome_check")
REVIEW = {"status": "needs_review", "issues": []}


@pytest.fixture
async def shop(seed) -> Shop:
    return await Shop(seed).set_up()


async def ok(r: httpx.Response) -> dict:
    assert r.status_code == 200, (r.request.url, r.status_code, r.text)
    return r.json()


# ── the figures ──────────────────────────────────────────────────────────────────


@needs_db
async def test_the_figures_are_the_ones_worked_out_by_hand(api, shop):
    first = await shop.run(took=100, cost_usd=0.5)
    # 1000 seconds from start to end, of which 600 waiting: two approvals asked for together, one
    # answered after 600 seconds and one after 300, are one wait of 600.
    waited = await shop.run(took=1000, cost_usd=1.0)
    await shop.approval(waited, ago=2, waited=600)
    await shop.approval(waited, ago=2, waited=300, status="rejected")
    await shop.run(took=200, review=REVIEW, cost_usd=0.25)
    failed = await shop.run(status="failed", took=5, error="The bank file was empty.")
    await shop.run(status="failed", ago=3, took=5, error="The bank file was empty.")
    await shop.run(status="cancelled", took=5)
    held = await shop.run(status="awaiting_approval")
    await shop.approval(held, ago=1, waited=None, status="pending")
    await shop.run(shop.other, took=30)
    # Not counted: a rehearsal, a test, another workspace's, one from before the period.
    await shop.run(dry_run=True, status="failed", trigger="rehearsal")
    await shop.run(trigger="test", status="failed")
    await shop.run(shop.theirs, org=shop.eve["org"], status="failed", error="Eve's words")
    await shop.run(ago=24 * 9, status="failed", error="An old reason")
    for status, ms in (("ok", 100), ("ok", 300), ("error", 200)):
        await shop.step(first, "sql_query", status, ms)
    await shop.step(first, "load_skill", output={"skill": "bank-rec"})
    await shop.step(waited, "load_skill", output={"skill": "bank-rec"})

    async with api() as client:
        await shop.login(client, shop.bob)  # a builder: they see the workspace's runs already
        h = await ok(await client.get(f"/api/agents/{shop.agent}/health?days=7"))
        everyone = await ok(await client.get("/api/operations?days=7"))
    now = h["now"]
    assert {k: now[k] for k in ("runs", "succeeded", "review", "failed", "stopped", "open")} == {
        "runs": 7, "succeeded": 2, "review": 1, "failed": 2, "stopped": 1, "open": 1,
    }  # fmt: skip
    assert now["successRate"] == pytest.approx(2 / 5)
    assert now["costUsd"] == pytest.approx(1.75)
    assert now["seconds"] == pytest.approx(200, abs=0.1), "the middle of 100, 200 and 400 at work"
    assert now["secondsP95"] == pytest.approx(380, abs=0.1)
    assert now["approvals"] == {
        "asked": 3, "approved": 1, "rejected": 1, "waiting": 1, "waitSeconds": pytest.approx(450, abs=0.1),
    }  # fmt: skip
    assert h["before"]["runs"] == 1 and h["before"]["successRate"] == 0
    [query] = [t for t in h["tools"] if t["tool"] == "sql_query"]
    assert (query["calls"], query["errors"], query["runs"], query["ms"]) == (3, 1, 1, 200)
    assert query["label"] != "sql_query"
    assert h["skills"] == [{"skill": "bank-rec", "opened": 2, "runs": 2}]
    assert [(f["reason"], f["runs"], f["runId"]) for f in h["failures"]] == [("The bank file was empty.", 2, failed)]
    assert len(h["daily"]) == 7 and sum(d["runs"] for d in h["daily"]) == 7
    assert sum(d["cost"] for d in h["daily"]) == pytest.approx(1.75)

    assert everyone["now"]["runs"] == 8
    assert [(a["name"], a["runs"]) for a in everyone["agents"]] == [("Month end", 7), ("Invoices", 1)]
    assert everyone["agents"][0]["successRateBefore"] == 0
    assert "Eve" not in json.dumps(everyone) and "old reason" not in json.dumps(everyone)


@needs_db
@pytest.mark.parametrize("runtime", ["classic", "adk"])
async def test_a_real_runs_figures_agree_with_its_record_and_the_usage_page(api, ws, runtime):
    model = Model(call(("write_file", NOTE)), call(("write_file", {"filename": "x"})), say("Done."), say("Done."))
    run_id = await ws["start"]({**WRITER, "runtime": runtime}, model, adk_runtime_enabled=True)
    [(agent, status, cost)] = await ws["seed"].sql(
        "select agent_id::text, status, cost_usd::float8 from runs where id = cast(:r as uuid)", r=run_id
    )
    calls = await ws["seed"].sql(
        "select tool, status from run_steps where run_id = cast(:r as uuid) and kind = 'tool'", r=run_id
    )
    assert status == "completed" and cost > 0 and len(calls) == 2
    async with api() as client:
        login = {"email": ws["ann"]["email"], "password": PASSWORD}
        assert (await client.post("/api/auth/login", json=login)).status_code == 200
        o = await ok(await client.get("/api/operations?days=7"))
        used = await ok(await client.get("/api/usage?days=7"))
    assert o["now"]["runs"] == o["now"]["succeeded"] + o["now"]["review"] == 1
    assert [(a["id"], a["runs"]) for a in o["agents"]] == [(agent, 1)]
    [spent] = [a["usd"] for a in used["byAgent"]]
    assert o["now"]["costUsd"] == pytest.approx(cost) == pytest.approx(spent)
    assert sum(d["cost"] for d in o["daily"]) == pytest.approx(cost)
    [tool] = o["tools"]
    assert (tool["tool"], tool["calls"]) == ("write_file", 2)
    assert tool["errors"] == sum(s == "error" for _, s in calls) == 1


@needs_db
async def test_nothing_has_run_yet_and_odd_requests(api, shop):
    async with api() as client:
        assert (await client.get("/api/operations")).status_code == 401
        await shop.login(client, shop.ann)
        page = await ok(await client.get("/api/operations?days=999"))
        assert (page["days"], page["now"]["runs"], page["now"]["successRate"], page["agents"]) == (7, 0, None, [])
        assert page["attention"] == [] and page["canManage"] is True and page["sending"] is False
        for wrong in (shop.theirs, str(uuid.uuid4()), "not-an-id"):
            assert (await client.get(f"/api/agents/{wrong}/health")).status_code == 404


# ── what needs attention ─────────────────────────────────────────────────────────


@needs_db
async def test_what_needs_attention_and_when_it_no_longer_does(shop):
    assert await shop.found() == []

    # Fails 3 of its last 4: enough of them, and enough of its runs. Two are not.
    for _ in range(2):
        await shop.run(status="failed", error="x")
    await shop.run()
    assert await shop.found() == []
    latest = await shop.run(status="failed", ago=1, error="x")
    [failing] = await shop.found()
    assert (failing["kind"], failing["target"], failing["runId"]) == ("failing", shop.agent, latest)
    assert failing["detail"] == "3 runs failed in the last day: 75% of those that ended."
    assert await shop.found({"failurePercent": 80}) == [] and await shop.found({"failureRuns": 4}) == []
    assert await shop.found({"off": ["failing"]}) == []

    # Waiting for longer than the rule allows, on a run that is still waiting.
    held = await shop.run(shop.other, status="awaiting_approval", ago=6)
    await shop.approval(held, ago=5, waited=None, status="pending")
    [waiting] = [f for f in await shop.found() if f["kind"] == "approval_waiting"]
    assert (waiting["agentId"], waiting["runId"]) == (shop.other, held)
    assert waiting["detail"] == "1 approval waiting for more than 4 hours."
    assert "approval_waiting" not in [f["kind"] for f in await shop.found({"approvalHours": 6})]

    # Stopped responding; while recovery looks after it, it is not.
    still = await shop.run(shop.other, status="running", ago=1, resumable=True)
    assert [f["target"] for f in await shop.found() if f["kind"] == "stuck"] == [still]
    assert "stuck" not in [f["kind"] for f in await shop.found(recovering=True)]

    # Nobody knows whether it happened.
    await shop.seed.sql(
        """insert into action_log (run_id, org_id, tool, tool_call_id, idempotency_key, state, request_digest)
           values (cast(:r as uuid), cast(:o as uuid), 'send_email', 'c', :k, 'uncertain', 'd')""",
        r=latest, o=shop.org, k=str(uuid.uuid4()),
    )  # fmt: skip
    kinds = [f["kind"] for f in await shop.found()]
    assert kinds == [k for k in KINDS if k in kinds], "the most pressing first"
    assert kinds[0] == "outcome_unknown"
    await shop.seed.sql("update action_log set state = 'confirmed_done' where org_id = cast(:o as uuid)", o=shop.org)
    assert "outcome_unknown" not in [f["kind"] for f in await shop.found()]
    assert await shop.found(org=shop.eve["org"]) == [], "another workspace has nothing to see"


@needs_db
async def test_runs_that_started_together_always_name_the_same_one(shop, api):
    at = datetime.now(UTC) - timedelta(hours=1)
    ids = [await shop.run(status="failed", error="x", started_at=at) for _ in range(8)]
    [failing] = await shop.found()
    assert failing["runId"] == max(ids)
    async with api() as client:
        await shop.login(client, shop.ann)
        [reason] = (await ok(await client.get("/api/operations")))["failures"]
    assert reason["runId"] == max(ids)


@needs_db
async def test_a_schedule_that_could_not_start_until_it_does(shop):
    await shop.seed.sql(
        """insert into audit_events (org_id, actor_name, action, entity, entity_id, detail, at)
           values (cast(:o as uuid), 'scheduler', 'Scheduled run could not start', 'agent', :a, '{}',
                   now() - interval '3 hours')""",
        o=shop.org, a=shop.agent,
    )  # fmt: skip
    [f] = await shop.found()
    assert (f["kind"], f["agentName"]) == ("not_started", "Month end")
    await shop.run(ago=1, trigger="schedule")
    assert await shop.found() == []


@needs_db
async def test_an_unusual_days_spend(shop):
    await shop.spent(40, 0.1)
    assert await shop.found() == [], "a new agent has no usual day"
    for day in (1.5, 2.5, 3.5):
        await shop.spent(10, day)
    [f] = await shop.found()
    assert (f["kind"], f["detail"]) == ("cost", "$40.00 in the last day. Its usual day is $10.00.")
    assert await shop.found({"costTimes": 5}) == [] and await shop.found({"costUsd": 41}) == []


# ── the rules ────────────────────────────────────────────────────────────────────


def test_rules_that_cannot_be():
    assert checked({}) == defaults() == rules_of(None) == rules_of({"approvalHours": -1, "off": 3, "notify": "no"})
    assert checked({"off": ["cost", "stuck"], "approvalHours": 8.0}) == {
        **defaults(), "off": ["stuck", "cost"], "approvalHours": 8,
    }  # fmt: skip
    for wrong in (
        [], {"approvalHours": 0}, {"approvalHours": 1.5}, {"approvalHours": True}, {"costUsd": float("nan")},
        {"costTimes": "3"}, {"off": ["everything"]}, {"off": [[]]}, {"off": "cost"}, {"notify": 1}, {"extra": 1},
    ):  # fmt: skip
        with pytest.raises(RulesRefused):
            checked(wrong)


@needs_db
async def test_who_changes_the_rules_and_says_what_is_known(api, shop):
    for _ in range(3):
        await shop.run(status="failed", error="x")
    about = {"kind": "failing", "target": shop.agent}
    async with api() as client:
        await shop.login(client, shop.bob)
        assert (await client.put("/api/operations/alerts", json={})).status_code == 403
        assert (await client.post("/api/operations/attention/known", json=about)).status_code == 403
        await shop.login(client, shop.eve)
        assert (await client.post("/api/operations/attention/known", json=about)).status_code == 404

        await shop.login(client, shop.ann)
        assert (await client.put("/api/operations/alerts", json={"approvalHours": 0})).status_code == 400
        rules = (await ok(await client.put("/api/operations/alerts", json={"approvalHours": 8})))["rules"]
        assert rules["approvalHours"] == 8
        await ok(await client.put("/api/operations/alerts", json={"approvalHours": 8}))  # no change, no entry
        await ok(await client.post("/api/operations/attention/known", json=about))
        [f] = (await ok(await client.get("/api/operations")))["attention"]
        assert (f["kind"], f["known"]["by"]) == ("failing", "Ann")
        [f] = (await ok(await client.get(f"/api/agents/{shop.agent}/health")))["attention"]
        assert f["known"]["by"] == "Ann"
        assert (await client.post("/api/operations/attention/known", json={**about, "target": "x"})).status_code == 404
    said = await shop.seed.sql(
        """select action, actor_name, detail from audit_events
            where org_id = cast(:o as uuid) and action <> 'Signed in' order by id""",
        o=shop.org,
    )
    assert [tuple(r) for r in said] == [
        ("Changed alert settings", "Ann", {"approvalHours": {"from": 4, "to": 8}}),
        ("Acknowledged an alert", "Ann", {"alert": KINDS["failing"], "agent": "Month end"}),
    ]


# ── telling people ───────────────────────────────────────────────────────────────


class Slack:
    def __init__(self) -> None:
        self.said: list[str] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.said.append(json.loads(req.content)["text"])
        return httpx.Response(200)


@pytest.fixture
async def told(shop):
    """Looks at the workspace as the worker does, with a stood-in Slack."""
    from app.security.crypto import encrypt

    settings = make_settings(alerts_enabled=True)
    await shop.seed.sql(
        """insert into connections (org_id, name, kind, config, secret_enc)
           values (cast(:o as uuid), 'S', 'slack', '{}', :s)""",
        o=shop.org,
        s=encrypt(HOOK, settings.auth_secret.get_secret_value()),
    )
    slack = Slack()
    async with httpx.AsyncClient(transport=httpx.MockTransport(slack)) as http:
        deps = Deps(async_sessionmaker(shop.seed.engine, expire_on_commit=False), http, settings)
        yield SimpleNamespace(deps=deps, slack=slack, look=lambda org=shop.org: worker.look_at(deps, org))


async def rows(shop: Shop) -> list[tuple]:
    return [
        tuple(r)
        for r in await shop.seed.sql(
            """select kind, notified_at is not null, resolved_at is not null from health_alerts
                where org_id = cast(:o as uuid) order by found_at""",
            o=shop.org,
        )
    ]


@needs_db
async def test_each_thing_is_announced_once_while_it_lasts(shop, told):
    assert await told.look() == 0 and told.slack.said == []
    failed = [await shop.run(status="failed", error="x") for _ in range(3)]
    assert await told.look() == 1
    [said] = told.slack.said
    assert said.startswith("*Month end: an agent keeps failing*") and "3 runs failed" in said
    assert await told.look() == 0, "said once"
    assert await rows(shop) == [("failing", True, False)]

    # Over; then back within the day: a new alert, but no new message.
    await shop.seed.sql("update runs set status = 'completed' where id = any(cast(:r as uuid[]))", r=failed)
    assert await told.look() == 0
    assert await rows(shop) == [("failing", True, True)]
    await shop.seed.sql("update runs set status = 'failed' where id = any(cast(:r as uuid[]))", r=failed)
    assert await told.look() == 0
    assert await rows(shop) == [("failing", True, True), ("failing", True, False)]
    # A day later it is news again.
    await shop.seed.sql("update health_alerts set resolved_at = now(), notified_at = now() - interval '25 hours'"
                        " where org_id = cast(:o as uuid)", o=shop.org)  # fmt: skip
    assert await told.look() == 1 and len(told.slack.said) == 2


@needs_db
async def test_several_at_once_are_one_message_and_only_ones_own(shop, told):
    for agent in (shop.agent, shop.other):
        for _ in range(3):
            await shop.run(agent, status="failed", error="secret words of the run")
    for _ in range(3):
        await shop.run(shop.theirs, org=shop.eve["org"], status="failed")
    assert await told.look() == 2
    [said] = told.slack.said
    assert "2 things need attention" in said and "Month end" in said and "Invoices" in said
    assert "Eve" not in said and "secret words" not in said
    [(status, detail)] = await shop.seed.sql(
        "select status, detail from notifications where org_id = cast(:o as uuid) and event = 'needs_attention'"
        " and channel = 'email'",
        o=shop.org,
    )
    assert (status, detail) == ("skipped", "No email connection in this workspace."), "tried, and on record"


@needs_db
async def test_who_does_not_hear(shop, told, api):
    for _ in range(3):
        await shop.run(status="failed", error="x")
    async with api() as client:
        await shop.login(client, shop.ann)
        await ok(await client.post("/api/operations/attention/known", json={"kind": "failing", "target": shop.agent}))
        assert await told.look() == 0, "somebody knows already"
        await ok(await client.put("/api/operations/alerts", json={"notify": False}))
        for _ in range(3):
            await shop.run(shop.other, status="failed", error="x")
        assert await told.look() == 0 and told.slack.said == []
        # Switched on again, what was found meanwhile is announced.
        await ok(await client.put("/api/operations/alerts", json={"notify": True}))
        assert await told.look() == 1 and "Invoices" in told.slack.said[0]


@needs_db
async def test_one_instance_at_a_time_and_which_workspaces_are_looked_at(shop, told):
    from app.repositories import alerts

    for _ in range(3):
        await shop.run(status="failed", error="x")
    looked = {r["id"] for r in await told.deps.q(worker.LOOK_AT)}
    assert shop.org in looked and shop.bob["org"] not in looked, "only where something runs"
    async with told.deps.session() as s:
        assert await alerts.hold(s, shop.org)
        assert await told.look() == 0, "another instance is at it"
    assert await told.look() == 1
    await shop.seed.sql("insert into org_controls (org_id, suspended_at) values (cast(:o as uuid), now())", o=shop.org)
    assert shop.org not in {r["id"] for r in await told.deps.q(worker.LOOK_AT)}


# ── the platform's own health ────────────────────────────────────────────────────


@needs_db
async def test_the_platforms_health_is_counts_alone(api, shop, own_platform):
    await shop.run(status="failed", error="secret words")
    await shop.run(status="running", ago=1)
    pat = await shop.seed.person("Pat")
    await shop.seed.sql(
        f"insert into {own_platform}.platform_admins (user_id, granted_by_name) values (cast(:u as uuid), 'Test')",
        u=pat["id"],
    )
    async with api() as client:
        await shop.login(client, shop.ann)
        assert (await client.get("/api/platform/health")).status_code == 403
        await shop.login(client, pat)
        assert (await client.get("/api/platform/health")).status_code == 403, "not before the password"
        token = (await ok(await client.post("/api/platform/enter", json={"password": PASSWORD})))["token"]
        body = await ok(await client.get("/api/platform/health", headers={"x-platform-token": token}))
    assert body["lastDay"]["failed"] >= 1 and body["now"]["stuck"] >= 1 and body["lastDay"]["workspaces"] >= 1
    assert body["workers"] == {
        "schedules": False, "recovery": False, "reminders": False, "alerts": False, "tracing": False,
    }  # fmt: skip
    assert all(isinstance(n, int) for part in ("lastDay", "now") for n in body[part].values())
    said = json.dumps(body)
    assert "secret words" not in said and shop.org not in said and "Month end" not in said
