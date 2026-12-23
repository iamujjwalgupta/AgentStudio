"""Scheduled agents on a real database: only the scheduler's secret fires them, a due
agent starts a run on its standing inputs and moves to its next firing, one that
cannot start is recorded in the audit trail, and the in-process heartbeat stays off
unless asked for. Answers are compared with the Next.js route by the parity runs."""

import asyncio
import json

import httpx
import pytest

from app.api.cron import secret_matches
from app.domain.schedule import parse_schedule
from tests.conftest import needs_db

pytestmark = needs_db

CRON = "test-cron-secret"
SPEC = {
    "name": "Daily report",
    "archetype": "analyst",
    "purpose": "Reports.",
    "steps": ["Read.", "Report."],
    "inputs": [{"label": "Period", "key": "period"}],
    "trigger": {"type": "schedule", "inputs": {"period": "last week"}},
}


def _no_outside(_req: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("no outside calls in tests")


@pytest.fixture
async def due(seed):
    ann = await seed.person("Ann", owns="Acme")
    daily, _ = parse_schedule("every day at 9:00")

    async def agent(name: str, spec: dict, minutes: int) -> str:
        [(aid,)] = await seed.sql(
            """insert into agents (org_id, name, status, published_ver, draft_spec, owner_id, schedule, next_run_at)
               values (cast(:o as uuid), :n, 'published', 1, cast(:s as jsonb), cast(:u as uuid), cast(:sch as jsonb),
                       now() + make_interval(mins => :m)) returning id::text""",
            o=ann["org"],
            n=name,
            s=json.dumps(spec),
            u=ann["id"],
            sch=json.dumps(daily),
            m=minutes,
        )
        await seed.sql(
            "insert into agent_versions (agent_id, version, spec) values (cast(:a as uuid), 1, cast(:s as jsonb))",
            a=aid,
            s=json.dumps(spec),
        )
        return aid

    return {
        "ann": ann,
        "ready": await agent("Daily report", SPEC, -5),
        "empty": await agent("Empty version", {**SPEC, "steps": []}, -3),
        "later": await agent("Later", SPEC, 600),
    }


async def test_only_the_scheduler_may_fire(api):
    async with api(cron_secret=None) as client:
        r = await client.post("/api/cron", headers={"x-cron-secret": CRON})
        assert (r.status_code, r.json()["error"]) == (503, "Scheduling is not configured: CRON_SECRET is not set.")
    async with api(cron_secret=CRON) as client:
        assert (await client.post("/api/cron")).status_code == 401
        assert (await client.post("/api/cron", headers={"x-cron-secret": "wrong"})).status_code == 401
        assert (await client.get("/api/cron")).json() == {"error": "Not authorised."}
    assert secret_matches(CRON, CRON) and not secret_matches("", CRON) and not secret_matches(CRON + "x", CRON)


async def test_a_tick_fires_what_is_due(api, seed, due):
    async with api(cron_secret=CRON, outside=_no_outside) as client:
        r = await client.post("/api/cron", headers={"x-cron-secret": CRON})
        again = await client.post("/api/cron", headers={"x-cron-secret": CRON})
        await asyncio.sleep(0.5)
    body = r.json()
    assert body["claimed"] == 2 and [s["agent"] for s in body["started"]] == ["Daily report"]
    assert body["failed"] == [{"agent": "Empty version", "error": "The published version has no instructions."}]
    assert again.json() == {"ok": True, "claimed": 0, "started": [], "failed": []}
    [(trigger, version, inputs, started_by, text)] = await seed.sql(
        "select trigger, version, inputs, started_by::text, input from runs where agent_id = cast(:a as uuid)",
        a=due["ready"],
    )
    # The standing values stand in for the form, as nobody is at the keyboard.
    assert (trigger, version, inputs, started_by) == ("schedule", 1, {"period": "last week"}, due["ann"]["id"])
    assert "last week" in text
    # Both moved on to their next firing; the one not yet due is untouched.
    rows = dict(
        await seed.sql(
            "select name, next_run_at > now() and last_run_at is not null from agents where org_id = cast(:o as uuid)",
            o=due["ann"]["org"],
        )
    )
    assert rows == {"Daily report": True, "Empty version": True, "Later": False}
    trail = await seed.sql(
        "select actor_name, detail from audit_events where entity_id = :a and action = 'Scheduled run could not start'",
        a=due["empty"],
    )
    assert trail == [("scheduler", {"agent": "Empty version", "error": "The published version has no instructions."})]


async def test_the_heartbeat_is_off_unless_asked_for(api, seed, due):
    async with api(cron_secret=CRON, outside=_no_outside):
        await asyncio.sleep(0.3)
    assert await seed.sql("select id from runs where agent_id = cast(:a as uuid)", a=due["ready"]) == []
    async with api(scheduler_enabled=True, scheduler_interval_seconds=60, outside=_no_outside):
        for _ in range(50):
            if await seed.sql("select id from runs where agent_id = cast(:a as uuid)", a=due["ready"]):
                break
            await asyncio.sleep(0.1)
    assert len(await seed.sql("select id from runs where agent_id = cast(:a as uuid)", a=due["ready"])) == 1


async def test_whats_due_in_my_workspace(api, due):
    from tests.conftest import PASSWORD

    async with api() as client:
        await client.post("/api/auth/login", json={"email": due["ann"]["email"], "password": PASSWORD})
        r = await client.get("/api/cron")
    assert r.json()["due"] == 2 and r.json()["armed"] == 3 and r.json()["next"].endswith("Z")


async def test_nothing_is_fired_for_a_suspended_workspace(api, seed, due):
    await seed.sql(
        "insert into org_controls (org_id, suspended_at) values (cast(:o as uuid), now())", o=due["ann"]["org"]
    )
    async with api(cron_secret=CRON, outside=_no_outside) as client:
        r = await client.post("/api/cron", headers={"x-cron-secret": CRON})
        assert r.json()["claimed"] == 0
        await seed.sql("delete from org_controls where org_id = cast(:o as uuid)", o=due["ann"]["org"])
        r = await client.post("/api/cron", headers={"x-cron-secret": CRON})
        assert r.json()["claimed"] == 2
