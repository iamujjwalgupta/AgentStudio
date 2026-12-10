"""Approvals: the list (who sees what, who may decide and why not), and deciding one:
the decision recorded and audited, then the run resumed with the action carried out
(or the agent told it was rejected), on a real database with the model stood in for."""

import asyncio
import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from app.repositories.approvals import CANNOT_DECIDE
from tests.conftest import PASSWORD, needs_db

pytestmark = needs_db


@pytest.fixture
async def ws(api, seed):
    """Ann owns Acme; Ava approves there; Bob builds there."""
    ann = await seed.person("Ann", owns="Acme Finance")
    ava = await seed.person("Ava")
    bob = await seed.person("Bob")
    for p, role in ((ava, "approver"), (bob, "builder")):
        await seed.join(p["id"], ann["org"], role)
        await seed.sql(
            "update users set active_org_id = cast(:o as uuid) where id = cast(:u as uuid)", o=ann["org"], u=p["id"]
        )

    def as_(person, **kw):
        class _C:
            async def __aenter__(self):
                self.ctx = api(**kw)
                client = await self.ctx.__aenter__()
                r = await client.post("/api/auth/login", json={"email": person["email"], "password": PASSWORD})
                assert r.status_code == 200
                return client

            async def __aexit__(self, *exc):
                await self.ctx.__aexit__(*exc)

        return _C()

    async def held(started_by=None, tool="send_email", status="pending", minutes_ago=0, input_text="Pay the run",
                   parent=None, decided_minutes_ago=None, org=None):  # fmt: skip
        org = org or ann["org"]
        agent = await seed.agent(org, "Invoice matcher")
        run = (await seed.sql(
            "insert into runs (org_id, agent_id, spec, status, input, started_by, parent_run_id)"
            " values (cast(:o as uuid), cast(:a as uuid), '{}', 'awaiting_approval', :i, cast(:u as uuid),"
            " cast(:p as uuid)) returning id::text",
            o=org, a=agent, i=input_text, u=started_by, p=parent,
        ))[0][0]  # fmt: skip
        row = (await seed.sql(
            "insert into approvals"
            " (run_id, org_id, tool, tool_use_id, payload, status, created_at, decided_at, decided_by)"
            " values (cast(:r as uuid), cast(:o as uuid), :t, 'tu-1', cast(:p as jsonb), :s,"
            " now() - make_interval(mins => :m),"
            " case when cast(:d as int) is null then null else now() - make_interval(mins => cast(:d as int)) end,"
            " case when cast(:s as text) = 'pending' then null else cast(:who as uuid) end) returning id::text",
            r=run, o=org, t=tool, p=json.dumps({"to": "x@example.test"}), s=status, m=minutes_ago,
            d=decided_minutes_ago, who=ann["id"],
        ))[0][0]  # fmt: skip
        return row, run

    return {"ann": ann, "ava": ava, "bob": bob, "as": as_, "held": held}


async def test_the_owner_sees_what_waits_oldest_first(ws):
    older, _ = await ws["held"](started_by=ws["bob"]["id"], minutes_ago=30, input_text="x" * 1500)
    newer, _ = await ws["held"](tool="post_message", minutes_ago=5)
    await ws["held"](status="approved", decided_minutes_ago=1)
    async with ws["as"](ws["ann"]) as client:
        body = (await client.get("/api/approvals")).json()
    assert body["canDecide"] is True
    first, second = body["approvals"]
    assert [first["id"], second["id"]] == [older, newer]
    assert (first["tool"], first["tool_label"], first["tool_risk"], first["status"]) == (
        "send_email", "Send an email", "medium", "pending"
    )  # fmt: skip
    assert first["agent_name"] == "Invoice matcher" and first["started_by_name"] == "Bob"
    assert first["payload"] == {"to": "x@example.test"} and first["run_status"] == "awaiting_approval"
    assert len(first["run_input"]) == 1200
    assert (first["canDecide"], first["blocked"], first["selfWouldApprove"]) == (True, None, False)
    assert second["tool_label"] == "Post to Slack" and second["started_by_name"] is None


async def test_everyone_sees_them_but_only_approvers_and_the_owner_decide(ws):
    await ws["held"]()
    async with ws["as"](ws["bob"]) as client:
        body = (await client.get("/api/approvals")).json()
    assert body["canDecide"] is False
    (a,) = body["approvals"]
    assert (a["canDecide"], a["blocked"], a["selfWouldApprove"]) == (False, CANNOT_DECIDE, False)


async def test_nobody_decides_on_their_own_run_while_someone_else_can(ws, seed):
    await ws["held"](started_by=ws["ann"]["id"])
    async with ws["as"](ws["ann"]) as client:
        (a,) = (await client.get("/api/approvals")).json()["approvals"]
    assert a["canDecide"] is False
    assert a["blocked"] == (
        "You started this run, so someone else must decide what it does. "
        "There is 1 other person in this workspace who can."
    )
    # With the approver gone, the owner is the only one left: allowed, as a self-approval.
    await seed.sql("delete from memberships where user_id = cast(:u as uuid)", u=ws["ava"]["id"])
    async with ws["as"](ws["ann"]) as client:
        (a,) = (await client.get("/api/approvals")).json()["approvals"]
    assert (a["canDecide"], a["blocked"], a["selfWouldApprove"]) == (True, None, True)


async def test_decided_and_all(ws):
    pending, _ = await ws["held"](minutes_ago=50)
    first, _ = await ws["held"](status="approved", minutes_ago=40, decided_minutes_ago=30)
    last, _ = await ws["held"](status="rejected", minutes_ago=20, decided_minutes_ago=10)
    async with ws["as"](ws["ava"]) as client:
        decided = (await client.get("/api/approvals?status=decided")).json()["approvals"]
        everything = (await client.get("/api/approvals?status=all")).json()["approvals"]
        unknown = (await client.get("/api/approvals?status=nonsense")).json()["approvals"]
    assert [a["id"] for a in decided] == [last, first]  # most recently decided first
    assert decided[0]["decided_by_name"] == "Ann" and decided[0]["status"] == "rejected"
    assert [a["id"] for a in everything] == [last, first, pending]  # newest first
    assert [a["id"] for a in unknown] == [pending]


async def test_only_this_workspace(ws, seed):
    other = await seed.person("Zed", owns="Elsewhere")
    await ws["held"](org=other["org"])
    async with ws["as"](ws["ann"]) as client:
        assert (await client.get("/api/approvals")).json()["approvals"] == []


# ---- deciding ------------------------------------------------------------------------------

SPEC = {
    "name": "Invoice matcher",
    "steps": ["Match the invoices.", "Email AP what to hold."],
    "sources": [],
    "tools": [{"id": "send_email", "gate": "approval"}],
    "inputs": [],
    "output": {"format": "markdown", "instructions": ""},
    "guardrails": {"maxSteps": 8},
}


def model(*replies: dict) -> Callable[[httpx.Request], httpx.Response]:
    """Stands in for Gemini: each reply is text, or a call to send_email."""
    queue = list(replies)

    def answer(_req: httpx.Request) -> httpx.Response:
        r = queue.pop(0)
        part = {"text": r["text"]} if "text" in r else {"functionCall": {"name": "send_email", "args": r["email"]}}
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [part]}}]})

    return answer


@pytest.fixture
async def paused(ws, seed):
    """A run Bob started that holds an email for approval."""
    from app.security.crypto import encrypt
    from tests.conftest import make_settings

    await seed.sql(
        """insert into connections (org_id, name, kind, config, secret_enc)
           values (cast(:o as uuid), 'Gemini', 'gemini', '{}', :s)""",
        o=ws["ann"]["org"],
        s=encrypt("gk", make_settings().auth_secret.get_secret_value()),
    )
    agent = await seed.agent(ws["ann"]["org"], "Invoice matcher", spec=SPEC)
    email = {"to": "ap@acme.test", "subject": "Hold INV-2", "body": "Please hold INV-2."}
    async with ws["as"](ws["bob"], outside=model({"email": email})) as client:
        run = (await client.post("/api/runs", json={"agentId": agent})).json()["runId"]
        for _ in range(200):
            if (await client.get(f"/api/runs/{run}")).json()["run"]["status"] != "running":
                break
            await asyncio.sleep(0.05)
    [(approval,)] = await seed.sql("select id::text from approvals where run_id = cast(:r as uuid)", r=run)
    return approval, run


async def test_approving_carries_out_the_action_and_the_run_carries_on(ws, paused, seed):
    approval, run = paused
    async with ws["as"](
        ws["ava"], outside=model({"text": "AP could not be emailed."}, {"text": "Final: hold INV-2."})
    ) as c:
        r = await c.post(f"/api/approvals/{approval}", json={"decision": "approved", "comment": "Checked"})
        assert r.status_code == 200
        assert r.json() == {"ok": True, "runId": run, "selfApproved": False, "resumeError": None}
        body = (await c.get(f"/api/runs/{run}")).json()
    assert body["run"]["status"] == "completed" and body["run"]["output"] == "Final: hold INV-2."
    [held] = body["approvals"]
    assert (held["status"], held["comment"], held["decided_by_name"]) == ("approved", "Checked", "Ava")
    # Carried out once approved: here the workspace has no mailbox, so the agent was told it failed.
    titles = [s["title"] for s in body["steps"]]
    assert titles[:3] == ["Send an email — waiting for approval", "Send an email — failed", "Reasoning"]
    assert body["steps"][1]["output"]["error"].startswith("No smtp connection is available to this agent.")
    trail = await seed.sql(
        "select action, actor_name, detail from audit_events where entity_id = :a order by at", a=approval
    )
    assert trail == [("Approved action", "Ava", {"tool": "send_email", "runId": run, "comment": "Checked"})]


def metered(*replies: dict) -> Callable[[httpx.Request], httpx.Response]:
    """As model(), each reply also reporting the tokens it used, cached ones included."""
    plain = model(*replies)

    def answer(req: httpx.Request) -> httpx.Response:
        body = plain(req).json()
        body["usageMetadata"] = {
            "promptTokenCount": 12000,
            "cachedContentTokenCount": 4000,
            "candidatesTokenCount": 800,
        }
        return httpx.Response(200, json=body)

    return answer


async def test_a_run_held_for_approval_keeps_the_cost_of_every_call(ws, seed):
    """Phase 0: the calls before an approval were metered but left out of the run's cost,
    which showed a third to two thirds of what approval runs cost."""
    from app.security.crypto import encrypt
    from tests.conftest import make_settings

    await seed.sql(
        """insert into connections (org_id, name, kind, config, secret_enc)
           values (cast(:o as uuid), 'Gemini', 'gemini', '{}', :s)""",
        o=ws["ann"]["org"],
        s=encrypt("gk", make_settings().auth_secret.get_secret_value()),
    )
    agent = await seed.agent(ws["ann"]["org"], "Invoice matcher", spec=SPEC)
    email = {"to": "ap@acme.test", "subject": "Hold INV-2", "body": "Please hold INV-2."}

    async def run_and_meter(run: str) -> tuple[Any, ...]:
        [row] = await seed.sql(
            """select r.status, r.cost_usd, r.input_tokens, r.cache_read_tokens,
                      (select sum(cost_usd) from usage_events where run_id = r.id),
                      (select sum(cache_read_tokens) from usage_events where run_id = r.id)
                 from runs r where r.id = cast(:r as uuid)""",
            r=run,
        )
        return row

    async with ws["as"](ws["bob"], outside=metered({"email": email})) as client:
        run = (await client.post("/api/runs", json={"agentId": agent})).json()["runId"]
        for _ in range(200):
            if (await client.get(f"/api/runs/{run}")).json()["run"]["status"] != "running":
                break
            await asyncio.sleep(0.05)
    status, cost, tokens_in, cache, meter_cost, meter_cache = await run_and_meter(run)
    assert status == "awaiting_approval"
    assert cost > 0 and cost == meter_cost and cache == meter_cache == 4000 and tokens_in == 8000

    [(approval,)] = await seed.sql("select id::text from approvals where run_id = cast(:r as uuid)", r=run)
    async with ws["as"](
        ws["ava"], outside=metered({"text": "AP could not be emailed."}, {"text": "Final: hold INV-2."})
    ) as c:
        assert (await c.post(f"/api/approvals/{approval}", json={"decision": "approved"})).status_code == 200
    status, total, tokens_in, cache, meter_cost, meter_cache = await run_and_meter(run)
    assert status == "completed"
    assert total == meter_cost == 3 * cost and cache == meter_cache == 12000 and tokens_in == 24000


async def test_rejecting_tells_the_agent_why_and_it_carries_on(ws, paused):
    approval, run = paused
    async with ws["as"](ws["ava"], outside=model({"text": "Not sent."}, {"text": "Final: not sent."})) as c:
        r = await c.post(f"/api/approvals/{approval}", json={"decision": "rejected", "comment": "Wrong vendor"})
        assert r.json()["resumeError"] is None
        body = (await c.get(f"/api/runs/{run}")).json()
    assert body["run"]["status"] == "completed"
    rejected = body["steps"][1]
    assert (rejected["title"], rejected["status"], rejected["output"]) == (
        "Send an email — rejected",
        "rejected",
        {"comment": "Wrong vendor"},
    )


async def test_who_may_decide(ws, seed):
    # Bob builds: he cannot decide at all.
    approval, run = await ws["held"](started_by=ws["ava"]["id"])
    async with ws["as"](ws["bob"]) as client:
        r = await client.post(f"/api/approvals/{approval}", json={"decision": "approved"})
    assert (r.status_code, r.json()) == (403, {"error": CANNOT_DECIDE})
    refused = await seed.sql(
        "select detail from audit_events where action = 'Approval decision refused' and org_id = cast(:o as uuid)",
        o=ws["ann"]["org"],
    )
    assert refused == [({"tool": "send_email", "runId": run, "reason": CANNOT_DECIDE},)]
    # Ava started that run, and Ann could decide it instead.
    async with ws["as"](ws["ava"]) as client:
        r = await client.post(f"/api/approvals/{approval}", json={"decision": "approved"})
    assert r.status_code == 403 and r.json()["error"].startswith("You started this run, so someone else must decide")


async def test_deciding_alone_is_stamped_as_self_approved(api, seed):
    solo = await seed.person("Sol", owns="Solo Ltd")
    agent = await seed.agent(solo["org"], "Matcher")
    [(run,)] = await seed.sql(
        """insert into runs (org_id, agent_id, spec, status, started_by)
           values (cast(:o as uuid), cast(:a as uuid), '{}', 'awaiting_approval', cast(:u as uuid))
           returning id::text""",
        o=solo["org"], a=agent, u=solo["id"],
    )  # fmt: skip
    [(approval,)] = await seed.sql(
        """insert into approvals (run_id, org_id, tool, tool_use_id, payload)
           values (cast(:r as uuid), cast(:o as uuid), 'send_email', 'tu', '{}') returning id::text""",
        r=run, o=solo["org"],
    )  # fmt: skip
    async with api() as client:
        await client.post("/api/auth/login", json={"email": solo["email"], "password": PASSWORD})
        r = await client.post(f"/api/approvals/{approval}", json={"decision": "approved"})
    assert r.json() == {"ok": True, "runId": run, "selfApproved": True, "resumeError": None}
    [(self_approved,)] = await seed.sql("select self_approved from approvals where id = cast(:a as uuid)", a=approval)
    assert self_approved is True
    trail = await seed.sql(
        "select detail from audit_events where action = 'Approved action' and org_id = cast(:o as uuid)", o=solo["org"]
    )
    assert trail == [({"tool": "send_email", "runId": run, "selfApproved": True},)]


async def test_what_cannot_be_decided(ws, api):
    approval, _ = await ws["held"](status="approved", decided_minutes_ago=1)
    pending, _ = await ws["held"]()
    async with ws["as"](ws["ava"]) as client:
        r = await client.post(f"/api/approvals/{approval}", json={"decision": "approved"})
        assert (r.status_code, r.json()) == (409, {"error": "That approval has already been decided."})
        r = await client.post(f"/api/approvals/{pending}", json={"decision": "maybe"})
        assert (r.status_code, r.json()) == (400, {"error": "Decision must be approved or rejected."})
        for missing in ("not-a-uuid", "00000000-0000-0000-0000-000000000000"):
            r = await client.post(f"/api/approvals/{missing}", json={"decision": "approved"})
            assert (r.status_code, r.json()) == (404, {"error": "Not found"})
    async with api() as anonymous:
        assert (await anonymous.post(f"/api/approvals/{pending}", json={"decision": "approved"})).status_code == 401
