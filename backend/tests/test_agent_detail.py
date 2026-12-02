"""The quick look (GET /api/agents/{id}/summary) and retire / restore, on a real database."""

import json
from datetime import UTC, datetime

import pytest

from app.domain.schedule import parse_schedule
from tests.conftest import PASSWORD, needs_db

pytestmark = needs_db


@pytest.fixture
async def ws(api, seed):
    """Ann owns Acme; Bob is a builder there. Returns helpers to sign either in."""
    ann = await seed.person("Ann", owns="Acme Finance")
    bob = await seed.person("Bob")
    await seed.join(bob["id"], ann["org"], "builder")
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

    return {"ann": ann, "bob": bob, "as": as_}


SPEC = {
    "domain": "Automobile · P2P (Vendor Payment Excise)",
    "steps": ["Read the file", "Match", "Report"],
    "inputs": [{"label": "Bank file"}, {"label": "Period"}],
    "tools": [
        {"id": "sql_query", "gate": "auto"},
        {"id": "post_message", "gate": "auto"},
        {"id": "send_email", "gate": "approval"},
    ],
    "trigger": {"type": "schedule", "schedule": "every working day at 07:30", "input": "use the latest file"},
}


async def test_quick_look_shows_the_live_version(ws, seed):
    org = ws["ann"]["org"]
    conn = await seed.connection(org, "Ledger DB", "postgres")
    skill = await seed.skill(org, "Matching rules")
    old = await seed.skill(org, "Old rules", status="retired")
    agent = await seed.agent(
        org, "Invoice matcher", spec={**SPEC, "sources": [{"connectionId": conn}], "skills": [skill, old]},
        owner_id=ws["ann"]["id"],
    )  # fmt: skip
    for minutes in (50, 40, 30, 20, 10, 5):
        await seed.run(org, agent, minutes_ago=minutes)
    async with ws["as"](ws["ann"]) as client:
        r = await client.get(f"/api/agents/{agent}/summary")
    assert r.status_code == 200
    d = r.json()
    a = d["agent"]
    assert (a["name"], a["status"], a["published_ver"], a["owner_name"]) == ("Invoice matcher", "published", 1, "Ann")
    assert a["domain"] == SPEC["domain"] and a["steps"] == 3 and a["inputs"] == ["Bank file", "Period"]
    assert a["trigger"] == SPEC["trigger"]
    assert d["tools"] == [
        {"id": "sql_query", "label": "Query a database", "risk": "low", "gate": "auto"},
        # The spec says auto, but posting is medium risk: it always waits for approval.
        {"id": "post_message", "label": "Post to Slack", "risk": "medium", "gate": "approval"},
        {"id": "send_email", "label": "Send an email", "risk": "medium", "gate": "approval"},
    ]
    assert d["sources"] == [{"name": "Ledger DB", "kind": "postgres"}]
    assert d["skills"] == [{"label": "Matching rules", "status": "active"}, {"label": "Old rules", "status": "retired"}]
    assert d["runCount"] == 6 and len(d["runs"]) == 5
    starts = [r["started_at"] for r in d["runs"]]
    assert starts == sorted(starts, reverse=True)  # newest first


async def test_quick_look_of_a_draft_shows_the_draft(ws, seed):
    agent = await seed.agent(ws["ann"]["org"], "Board notes", status="draft", spec={"steps": ["Write"], "tools": []})
    async with ws["as"](ws["ann"]) as client:
        d = (await client.get(f"/api/agents/{agent}/summary")).json()
    assert d["agent"]["published_ver"] is None and d["agent"]["steps"] == 1
    assert d["tools"] == [] and d["runs"] == [] and d["runCount"] == 0


async def test_quick_look_is_scoped_to_the_workspace(ws, seed, api):
    other = await seed.person("Other", owns="Other Org")
    theirs = await seed.agent(other["org"], "Not yours")
    async with ws["as"](ws["ann"]) as client:
        for path in (f"/api/agents/{theirs}/summary", "/api/agents/not-a-uuid/summary",
                     "/api/agents/00000000-0000-4000-8000-000000000000/summary"):  # fmt: skip
            r = await client.get(path)
            assert r.status_code == 404 and r.json() == {"detail": "Not found"}
    async with api() as anonymous:
        assert (await anonymous.get(f"/api/agents/{theirs}/summary")).status_code == 401


async def agent_row(seed, agent_id):
    rows = await seed.sql(
        "select status, schedule, schedule_caveat, next_run_at from agents where id = cast(:a as uuid)", a=agent_id
    )
    return rows[0]


async def test_retire_stops_the_schedule_and_keeps_the_record(ws, seed):
    org = ws["ann"]["org"]
    agent = await seed.agent(org, "Invoice matcher", spec=SPEC, scheduled=True)
    await seed.run(org, agent)
    await seed.run(org, agent)
    # Anyone may retire, a builder included.
    async with ws["as"](ws["bob"]) as client:
        r = await client.post(f"/api/agents/{agent}/retire", json={"action": "retire"})
        assert r.status_code == 200 and r.json() == {"ok": True, "status": "retired"}
        again = await client.post(f"/api/agents/{agent}/retire", json={"action": "retire"})
        assert again.status_code == 409 and again.json() == {"detail": "That agent is already retired."}
    status, schedule, caveat, next_run_at = await agent_row(seed, agent)
    assert (status, schedule, caveat, next_run_at) == ("retired", None, "", None)
    audit = await seed.sql(
        "select actor_name, detail from audit_events where action = 'Retired agent' and entity_id = :a", a=agent
    )
    assert audit[0][0] == "Bob" and audit[0][1] == {"name": "Invoice matcher", "wasVersion": 1, "runsKept": 2}


async def test_restore_puts_it_back_live_and_rearms_the_schedule(ws, seed):
    org = ws["ann"]["org"]
    agent = await seed.agent(org, "Invoice matcher", spec=SPEC)
    async with ws["as"](ws["ann"]) as client:
        await client.post(f"/api/agents/{agent}/retire", json={"action": "retire"})
        before = datetime.now(UTC)
        r = await client.post(f"/api/agents/{agent}/retire", json={"action": "restore"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["status"] == "published"
    assert body["schedule"]["schedule"] == {"freq": "weekdays", "time": "07:30"}
    assert body["schedule"]["description"] == "Every working day at 07:30 UTC"
    status, schedule, caveat, next_run_at = await agent_row(seed, agent)
    assert status == "published" and schedule == parse_schedule(SPEC["trigger"]["schedule"])[0]
    assert next_run_at > before and next_run_at.weekday() < 5
    assert (next_run_at.hour, next_run_at.minute) == (7, 30)
    # A standing input is set, so no warning about missing inputs.
    assert caveat == ""
    audit = await seed.sql(
        "select detail from audit_events where action = 'Restored agent' and entity_id = :a", a=agent
    )
    assert audit[0][0]["status"] == "published"
    # Written as the Next.js app writes it (Date.toISOString()), since both read the trail.
    assert audit[0][0]["nextRun"] == next_run_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


async def test_restore_warns_when_a_scheduled_run_would_lack_inputs(ws, seed):
    spec = {**SPEC, "trigger": {"type": "schedule", "schedule": "every monday at 09:00"}}
    agent = await seed.agent(ws["ann"]["org"], "Weekly report", spec=spec)
    async with ws["as"](ws["ann"]) as client:
        await client.post(f"/api/agents/{agent}/retire", json={"action": "retire"})
        r = await client.post(f"/api/agents/{agent}/retire", json={"action": "restore"})
    assert "asks for 2 inputs at run time" in r.json()["schedule"]["caveat"]
    _, _, caveat, _ = await agent_row(seed, agent)
    assert "asks for 2 inputs at run time" in caveat


async def test_restore_with_a_schedule_nobody_can_parse(ws, seed):
    spec = {**SPEC, "trigger": {"type": "schedule", "schedule": "whenever it feels right"}}
    agent = await seed.agent(ws["ann"]["org"], "Vague", spec=spec)
    async with ws["as"](ws["ann"]) as client:
        await client.post(f"/api/agents/{agent}/retire", json={"action": "retire"})
        r = await client.post(f"/api/agents/{agent}/retire", json={"action": "restore"})
    assert (
        r.json()["schedule"]["caveat"] == "This schedule could not be understood, so the agent will not run on its own."
    )
    _, schedule, _, next_run_at = await agent_row(seed, agent)
    assert schedule is None and next_run_at is None


async def test_a_draft_that_was_retired_comes_back_as_a_draft(ws, seed):
    agent = await seed.agent(ws["ann"]["org"], "Board notes", status="draft", spec=SPEC)
    async with ws["as"](ws["ann"]) as client:
        await client.post(f"/api/agents/{agent}/retire", json={"action": "retire"})
        r = await client.post(f"/api/agents/{agent}/retire", json={"action": "restore"})
    assert r.json()["status"] == "draft"
    status, schedule, _, next_run_at = await agent_row(seed, agent)
    # Only a published agent is ever due.
    assert (status, schedule, next_run_at) == ("draft", None, None)


async def test_only_owners_and_admins_restore(ws, seed):
    agent = await seed.agent(ws["ann"]["org"], "Invoice matcher", spec=SPEC)
    async with ws["as"](ws["bob"]) as client:
        await client.post(f"/api/agents/{agent}/retire", json={"action": "retire"})
        r = await client.post(f"/api/agents/{agent}/retire", json={"action": "restore"})
    assert r.status_code == 403
    assert r.json()["detail"] == "Only the workspace owner and admins can restore an agent, because it goes live again."
    assert (await agent_row(seed, agent))[0] == "retired"


async def test_bad_requests(ws, seed):
    agent = await seed.agent(ws["ann"]["org"], "Invoice matcher", spec=SPEC)
    async with ws["as"](ws["ann"]) as client:
        r = await client.post(f"/api/agents/{agent}/retire", json={"action": "delete"})
        assert r.status_code == 400 and r.json() == {"detail": "Choose retire or restore."}
        r = await client.post(f"/api/agents/{agent}/retire", json={"action": "restore"})
        assert r.status_code == 409 and r.json() == {"detail": "That agent is not retired."}
        r = await client.post("/api/agents/not-a-uuid/retire", json={"action": "retire"})
        assert r.status_code == 404


def test_spec_fixture_is_json_serialisable():
    json.dumps(SPEC)
