"""Approvals: the list (who sees what, who may decide and why not) on a real database,
and the hand-off of decisions to the Next.js app, against a stand-in for it."""

import json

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


# ---- handing decisions to the Next.js app -----------------------------------------------


def legacy_app(reply: httpx.Response | Exception, seen: list[httpx.Request]):
    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if isinstance(reply, Exception):
            raise reply
        return reply

    return handle


async def test_a_decision_is_handed_on_with_the_persons_own_session(ws):
    approval, run = await ws["held"]()
    seen: list[httpx.Request] = []
    answer = {"ok": True, "runId": run, "selfApproved": False, "resumeError": None}
    async with ws["as"](ws["ava"], legacy=legacy_app(httpx.Response(200, json=answer), seen)) as client:
        r = await client.post(f"/api/approvals/{approval}", json={"decision": "approved", "comment": "Checked"})
        session = client.cookies.get("as_session")
    assert r.status_code == 200 and r.json() == answer
    (sent,) = seen
    assert sent.method == "POST" and sent.url.path == f"/api/approvals/{approval}"
    assert sent.headers["cookie"] == f"as_session={session}"
    assert json.loads(sent.content) == {"decision": "approved", "comment": "Checked"}


async def test_its_refusals_come_back_as_they_are(ws):
    approval, _ = await ws["held"]()
    refusal = {"error": "That approval has already been decided."}
    async with ws["as"](ws["ava"], legacy=legacy_app(httpx.Response(409, json=refusal), [])) as client:
        r = await client.post(f"/api/approvals/{approval}", json={"decision": "rejected"})
    assert r.status_code == 409 and r.json() == refusal


@pytest.mark.parametrize(
    ("failure", "status", "says"),
    [
        (httpx.ConnectError("refused"), 502, "so nothing was decided"),
        (httpx.ReadTimeout("slow"), 504, "The decision may have been recorded"),
        (
            httpx.Response(500, text="<html>oops</html>", headers={"content-type": "text/html"}),
            502,
            "The decision may have been recorded",
        ),
    ],  # fmt: skip
)
async def test_when_the_current_app_cannot_answer(ws, failure, status, says):
    approval, _ = await ws["held"]()
    async with ws["as"](ws["ava"], legacy=legacy_app(failure, [])) as client:
        r = await client.post(f"/api/approvals/{approval}", json={"decision": "approved"})
    assert r.status_code == status and says in r.json()["detail"]


async def test_nothing_is_handed_on_that_is_not_a_decision(ws, api):
    approval, _ = await ws["held"]()
    seen: list[httpx.Request] = []
    handler = legacy_app(httpx.Response(200, json={}), seen)
    async with ws["as"](ws["ava"], legacy=handler) as client:
        r = await client.post(f"/api/approvals/{approval}", json={"decision": "maybe"})
        assert r.status_code == 400 and r.json() == {"detail": "Decision must be approved or rejected."}
        assert (await client.post("/api/approvals/not-a-uuid", json={"decision": "approved"})).status_code == 404
    async with api(legacy=handler) as anonymous:
        r = await anonymous.post(f"/api/approvals/{approval}", json={"decision": "approved"})
        assert r.status_code == 401
    assert seen == []
