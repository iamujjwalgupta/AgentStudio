"""Usage & limits on a real database: the overview, setting and clearing limits (and
who may), alerts named after the right key, and the monthly CSV in the workspace's
own calendar."""

import csv
import io
from datetime import UTC, datetime

import pytest

from tests.conftest import PASSWORD, needs_db

pytestmark = needs_db


@pytest.fixture
async def ws(api, seed):
    """Acme (Ann's) has a builder, Bob."""
    ann = await seed.person("Ann", owns="Acme Finance")
    bob = await seed.person("Bob")
    await seed.join(bob["id"], ann["org"], "builder")
    await seed.sql(
        "update users set active_org_id = cast(:o as uuid) where id = cast(:u as uuid)", o=ann["org"], u=bob["id"]
    )

    async def call(org, *, provider="gemini", model="gemini-2.5-pro", feature="agent_run", agent=None, run=None,
                   user=None, inp=0, out=0, cr=0, cw=0, usd=0.0, at=None, ago="1 hour", replayed=False):  # fmt: skip
        await seed.sql(
            """insert into usage_events (org_id, provider, model, feature, agent_id, run_id, user_id, input_tokens,
                                         output_tokens, cache_read_tokens, cache_write_tokens, cost_usd, replayed, at)
               values (cast(:o as uuid), :p, :m, :f, cast(:a as uuid), cast(:r as uuid), cast(:u as uuid),
                       :i, :ou, :cr, :cw, :usd, :rp,
                       coalesce(cast(cast(:at as text) as timestamptz),
                                now() - cast(cast(:ago as text) as interval)))""",
            o=org, p=provider, m=model, f=feature, a=agent, r=run, u=user, i=inp, ou=out, cr=cr, cw=cw, usd=usd,
            at=at, ago=ago, rp=replayed,
        )  # fmt: skip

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

    return {"ann": ann, "bob": bob, "call": call, "as": as_}


async def test_the_overview(ws, seed):
    ann, call = ws["ann"], ws["call"]
    org = ann["org"]
    agent = await seed.agent(org, "Invoice matcher")
    run = await seed.run(org, agent)
    await seed.sql(
        "insert into connections (org_id, name, kind, secret_enc)"
        " values (cast(:o as uuid), 'Claude', 'anthropic', 'x')",
        o=org,
    )
    await call(org, agent=agent, run=run, user=ann["id"], inp=1000, out=200, cr=1_000_000, usd=0.5, ago="10 minutes")
    await call(
        org, provider="anthropic", model="claude-sonnet-5-5", feature="drafting", user=ann["id"], inp=300, usd=0.25
    )
    await call(org, provider="openai", model="gpt-4o", inp=50, usd=0.01, ago="2 hours")  # no key any more
    await call(org, inp=999_999, usd=99, ago="400 days")  # long before this month
    await call(org, agent=agent, run=run, inp=5_000_000, ago="5 minutes", replayed=True)  # a replay: left out
    async with ws["as"](ws["bob"]) as client:
        body = (await client.get("/api/usage?days=7")).json()

    assert body["canManage"] is False and body["timezone"] == "UTC"
    by = {p["provider"]: p for p in body["providers"]}
    # Gemini always; Anthropic has a key; OpenAI was used this month.
    assert list(by) == ["gemini", "anthropic", "openai"]
    assert (by["gemini"]["configured"], by["anthropic"]["configured"], by["openai"]["configured"]) == (
        False,
        True,
        False,
    )
    g = by["gemini"]
    assert (g["calls"], g["runs"], g["input"], g["output"], g["cacheRead"], g["tokens"], g["usd"]) == (
        1, 1, 1000, 200, 1_000_000, 1_001_200, 0.5
    )  # fmt: skip
    # A million cached tokens on gemini-2.5-pro ($1.25/M) saved 90% of the input rate.
    assert g["cacheSavingsUsd"] == pytest.approx(1.125)
    assert g["projectedTokens"] >= g["tokens"] and g["today"]["tokens"] in (0, 1_001_200)

    assert len(body["daily"]) == 7 * 5 and body["daily"][0]["provider"] == "gemini"
    assert [a["name"] for a in body["byAgent"]] == ["Invoice matcher"]
    assert {f["feature"]: f["label"] for f in body["byFeature"]} == {
        "agent_run": "Agent runs",
        "drafting": "Drafting agents",
    }
    assert {u["name"] for u in body["byUser"]} == {"Ann", "Scheduled or system"}
    assert body["heaviestRuns"][0]["id"] == run and body["heaviestRuns"][0]["agent"] == "Invoice matcher"
    assert body["monthStart"].endswith("Z") and body["nextMonth"] > body["monthStart"]
    assert [a["name"] for a in body["agents"]] == ["Invoice matcher"]


async def test_limits_how_far_into_them_and_alerts_named_after_their_key(ws, seed):
    ann, call = ws["ann"], ws["call"]
    org = ann["org"]
    agent = await seed.agent(org, "Invoice matcher")
    gone = "00000000-0000-4000-8000-0000000000aa"
    await call(org, inp=600, usd=1.0, ago="1 minute")
    await call(org, agent=agent, out=100, usd=3.0, ago="1 minute")
    await call(org, agent=agent, inp=900_000, ago="1 minute", replayed=True)
    async with ws["as"](ws["ann"]) as client:
        for body in (
            {"scope": "provider", "target": "gemini", "period": "month", "maxTokens": 1000},
            {"scope": "agent", "target": agent, "period": "day", "maxUsd": 4},
        ):
            r = await client.put("/api/usage/limits", json=body)
            assert r.json() == {"ok": True}
        await seed.sql(
            """insert into usage_limits (org_id, scope, target, period, max_usd)
               values (cast(:o as uuid), 'agent', :t, 'month', 10)""",
            o=org,
            t=gone,
        )
        for scope, target in (("provider", "openai"), ("provider", "anthropic"), ("agent", agent), ("agent", gone)):
            await seed.sql(
                """insert into usage_alerts (org_id, scope, target, period, level, period_start, detail)
                   values (cast(:o as uuid), :s, :t, 'month', 80, now(), 'At 80%')""",
                o=org,
                s=scope,
                t=target,
            )
        body = (await client.get("/api/usage")).json()

    limits = {(x["scope"], x["period"]): x for x in body["limits"]}
    g = limits[("provider", "month")]
    assert (g["name"], g["max_tokens"], g["max_usd"], g["updated_by"]) == ("Google Gemini key", 1000, None, "Ann")
    assert g["used"] == {"tokens": 700, "usd": 4.0} and g["share"] == pytest.approx(0.7)
    a = limits[("agent", "day")]
    assert (a["name"], a["used"]["usd"], a["share"]) == ("Invoice matcher", 3.0, 0.75)
    assert a["resetsAt"] > g["updated_at"]
    assert limits[("agent", "month")]["name"] == "Deleted agent"
    # Next.js called every key that is not Gemini's "Anthropic key".
    assert sorted(x["name"] for x in body["alerts"]) == [
        "Anthropic (Claude) key", "Deleted agent", "Invoice matcher", "OpenAI key"
    ]  # fmt: skip


async def test_setting_and_clearing_a_limit(ws, seed):
    ann = ws["ann"]
    async with ws["as"](ws["ann"]) as client:

        async def put(body):
            r = await client.put("/api/usage/limits", json=body)
            return r.status_code, r.json().get("detail", r.json())

        base = {"scope": "provider", "target": "gemini", "period": "month"}
        assert await put({**base, "maxTokens": "2500.5", "maxUsd": "12.345"}) == (200, {"ok": True})
        (row,) = await seed.sql(
            "select max_tokens, max_usd::text from usage_limits where org_id = cast(:o as uuid)", o=ann["org"]
        )
        assert (row.max_tokens, row.max_usd) == (2501, "12.35")  # Math.round, and cents
        assert await put({**base, "maxTokens": 0}) == (400, "Limits must be greater than zero.")
        assert await put({**base, "maxUsd": "abc"}) == (400, "Limits must be greater than zero.")
        assert await put({**base, "maxTokens": 1e30}) == (400, "That limit is too large.")
        assert await put({**base, "period": "week", "maxTokens": 5}) == (
            400, "Choose what the limit is on and for which period."
        )  # fmt: skip
        assert await put({**base, "target": "bogus", "maxTokens": 5}) == (
            400, "Limits are on a model key (Gemini, Anthropic, OpenAI …) or on one agent."
        )  # fmt: skip
        assert await put({"scope": "agent", "target": "nope", "period": "month", "maxTokens": 5}) == (
            404, "That agent is not in this workspace."
        )  # fmt: skip
        # Neither tokens nor dollars: the limit is cleared.
        assert await put({**base, "maxTokens": "", "maxUsd": None}) == (200, {"ok": True, "removed": True})
        assert await seed.sql("select 1 from usage_limits where org_id = cast(:o as uuid)", o=ann["org"]) == []
    async with ws["as"](ws["bob"]) as client:
        r = await client.put("/api/usage/limits", json={**base, "maxTokens": 5})
    assert r.status_code == 403 and r.json()["detail"] == "Only the workspace owner and admins can change usage limits."

    entries = await seed.sql(
        "select action, entity_id, detail from audit_events where org_id = cast(:o as uuid) and entity = 'usage_limit'"
        " order by id",
        o=ann["org"],
    )
    assert [(e.action, e.entity_id) for e in entries] == [
        ("Set a usage limit", "provider:gemini:month"),
        ("Removed a usage limit", "provider:gemini:month"),
    ]
    assert entries[0].detail == {
        "scope": "provider", "target": "gemini", "period": "month", "maxTokens": 2500.5, "maxUsd": 12.345
    }  # fmt: skip


async def test_the_csv_is_the_workspaces_own_month(ws, seed):
    """In Kolkata, the month starts at 18:30 UTC the day before: the CSV is named
    after the Kolkata month, and a call at 19:00 UTC on the last day of the previous
    UTC month belongs to this one."""
    ann, call = ws["ann"], ws["call"]
    org = ann["org"]
    await seed.sql("update orgs set timezone = 'Asia/Kolkata' where id = cast(:o as uuid)", o=org)
    (b,) = await seed.sql(
        """select to_char(date_trunc('month', now() at time zone 'Asia/Kolkata'), 'YYYY-MM') as this,
                  to_char(date_trunc('month', now() at time zone 'Asia/Kolkata') - interval '1 month', 'YYYY-MM')
                    as prev,
                  (date_trunc('month', now() at time zone 'Asia/Kolkata') at time zone 'Asia/Kolkata') as start"""
    )
    start: datetime = b.start
    just_after = start.astimezone(UTC).replace(microsecond=0).isoformat()  # 18:30 UTC, this Kolkata month
    agent = await seed.agent(org, 'Say "hi", then go')
    await call(org, agent=agent, user=ann["id"], inp=10, out=2, usd=0.000123, at=just_after)
    a_minute_before = datetime.fromtimestamp(start.timestamp() - 60, UTC).isoformat()  # the previous Kolkata month
    await call(org, inp=5, usd=0.5, at=a_minute_before)
    async with ws["as"](ws["bob"]) as client:
        now = await client.get("/api/usage/export")
        prev = await client.get("/api/usage/export?month=previous")
    assert now.headers["content-disposition"] == f'attachment; filename="usage-{b.this}.csv"'
    assert prev.headers["content-disposition"] == f'attachment; filename="usage-{b.prev}.csv"'
    assert "\r" not in now.text
    rows = list(csv.reader(io.StringIO(now.text)))
    assert rows[0][:4] == ["time", "provider", "model", "feature"] and len(rows) == 2
    assert rows[1][4] == 'Say "hi", then go' and rows[1][6] == "Ann" and rows[1][11] == "0.000123"
    prev_rows = list(csv.reader(io.StringIO(prev.text)))
    assert len(prev_rows) == 2 and prev_rows[1][7] == "5" and prev_rows[1][6] == ""
