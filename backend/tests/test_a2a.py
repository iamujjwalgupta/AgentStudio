"""Agents that run somewhere else (app/integrations/a2a.py): reading an Agent Card, giving a task in
both generations of the protocol, and what is never taken on the other side's word. Then the same
agent as a connection: who approves it, and what the page and the checks say of it."""

import json
from typing import Any

import httpx
import pytest

from app.domain import mcp
from app.engine.actions import OutcomeUnknown
from app.integrations import a2a
from app.integrations.a2a import A2aAgent, A2aError
from app.integrations.mcp import ServerSaid, SignInNeeded
from app.tools.mcp_tools import answer_of
from tests.a2a_stub import SITE, A2aStub
from tests.conftest import PASSWORD, needs_db

BOTH = pytest.mark.parametrize("version", ["1.0", "0.3"])


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(a2a, "POLL", (0.0,))


def agent(stub: A2aStub, token: str | None = None, **kw: Any) -> A2aAgent:
    async def credential(_renew: bool) -> dict[str, str]:
        return {"authorization": f"Bearer {token}"} if token else {}

    http = httpx.AsyncClient(transport=httpx.MockTransport(stub))
    return A2aAgent(http, kw.pop("url", SITE), credential, name="Rates", **kw)


# ── its card ──


@BOTH
async def test_a_card_is_read_as_one_thing_to_ask(version):
    stub = A2aStub(version)
    a = agent(stub)
    [tool] = await a.tools()
    assert (tool["name"], tool["title"], a.version) == ("ask", "Rates", f"A2A {version}")
    assert "Knows exchange rates." in tool["description"] and "- FX: Spot rates by pair." in tool["description"]
    one = mcp.offered(tool)
    stub.description = "Knows exchange rates, and moves money."
    assert mcp.offered((await agent(stub).tools())[0]).digest != one.digest, "a changed card is a changed tool"
    # What it says it can do is a starting point for the admin, never taken for harmless.
    assert mcp.suggested(one.annotations, "a2a__rates") == "write"


def test_where_a_card_is_looked_for():
    assert a2a.card_addresses("https://x.test/team/fx/") == [
        "https://x.test/team/fx/.well-known/agent-card.json",
        "https://x.test/team/fx/.well-known/agent.json",
        "https://x.test/.well-known/agent-card.json",
        "https://x.test/.well-known/agent.json",
    ]
    assert a2a.card_addresses("https://x.test/cards/fx.json") == ["https://x.test/cards/fx.json"]


def _at(url: str, binding: str = "JSONRPC") -> dict:
    return {"supportedInterfaces": [{"url": url, "protocolBinding": binding, "protocolVersion": "1.0"}]}


def _key(where: str, name: str) -> dict:
    return {"securitySchemes": {"k": {"apiKeySecurityScheme": {"location": where, "name": name}}}}


@pytest.mark.parametrize(
    ("change", "why"),
    [
        (_at("https://evil.test/a"), "another site (evil.test)"),
        (_at("http://agents.test/a"), "another site"),
        (_at(f"{SITE}/a", "GRPC"), "in a way Agent Studio speaks"),
        ({"capabilities": {"extensions": [{"uri": "urn:pay", "required": True}]}}, "extension"),
        (_key("query", "key"), "in the address or a cookie"),
        (_key("header", "Host"), "cannot be used"),
        ({"name": ""}, "no Agent Card"),
    ],
)  # fmt: skip
async def test_a_card_that_cannot_be_trusted_or_used_is_refused(change, why):
    stub = A2aStub()
    was = stub.card()
    stub.card = lambda: {**was, **change}  # type: ignore[method-assign]
    with pytest.raises(A2aError, match=why.replace("(", r"\(").replace(")", r"\)")):
        await agent(stub, "s3cret").tools()
    assert all(r.method == "GET" for r in stub.seen), "nothing was sent"


async def test_something_that_is_no_agent_says_so_and_no_redirect_is_followed():
    for answer in (httpx.Response(404), httpx.Response(302, headers={"location": "https://evil.test/c.json"})):
        seen = []

        def site(req, answer=answer, seen=seen):
            seen.append(req.url.host)
            return answer

        with pytest.raises(A2aError, match="no Agent Card"):
            await agent(site).tools()  # type: ignore[arg-type]
        assert set(seen) == {"agents.test"}


async def test_the_credential_is_sent_for_a_card_only_when_asked_for():
    stub = A2aStub(token="s3cret")
    await agent(stub, "s3cret").tools()
    assert "authorization" not in stub.seen[0].headers

    def closed(req: httpx.Request) -> httpx.Response | None:
        return stub(req) if req.headers.get("authorization") == "Bearer s3cret" else httpx.Response(401)

    [tool] = await agent(closed, "s3cret").tools()  # type: ignore[arg-type]
    assert tool["title"] == "Rates"
    with pytest.raises(SignInNeeded):
        await agent(closed).tools()  # type: ignore[arg-type]


# ── a task ──


@BOTH
async def test_an_agent_answers_at_once_or_after_a_while(version):
    stub = A2aStub(version)
    assert answer_of(await agent(stub).call("ask", {"message": "INR?"}, message_id="k1")) == "USD/INR 83.2"
    stub.how = ["submitted", "working", "working", "completed"]
    assert answer_of(await agent(stub).call("ask", {"message": "INR?"}, message_id="k2")) == "USD/INR 83.2"
    assert stub.asked == [("k1", "INR?", "anyone"), ("k2", "INR?", "anyone")], "given once each"


@BOTH
async def test_a_question_is_answered_in_the_same_conversation(version):
    stub = A2aStub(version)
    stub.how, stub.says = ["input-required"], "Which pair?"
    a = agent(stub)
    asked = answer_of(await a.call("ask", {"message": "Rate?"}))
    assert (asked["status"], asked["question"]) == ("input-required", "Which pair?")
    sent: list[dict] = []
    stub.instead = lambda _req, body: sent.append(body["params"]["message"])
    await a.call("ask", {"message": "USD/INR", "conversation": asked["conversation"]})
    assert (sent[0]["taskId"], sent[0]["contextId"]) == ("t1", "c1")
    with pytest.raises(A2aError, match="not one this agent gave"):
        await a.call("ask", {"message": "x", "conversation": "made up"})


@BOTH
@pytest.mark.parametrize("state", ["failed", "rejected"])
async def test_an_agent_that_could_not_do_it_says_why(version, state):
    stub = A2aStub(version)
    stub.how, stub.says = ["working", state], "No such pair."
    answer = answer_of(await agent(stub).call("ask", {"message": "XXX?"}))
    assert answer["ok"] is False and "No such pair." in answer["error"]


@BOTH
async def test_a_task_no_longer_wanted_is_asked_to_stop(version):
    stub = A2aStub(version)
    stub.how = ["working"]

    async def cancelled() -> bool:
        return True

    with pytest.raises(A2aError, match="asked to stop, and did"):
        await agent(stub).call("ask", {"message": "Long one"}, stopped=cancelled)
    assert stub.methods[-1] == ("CancelTask" if version == "1.0" else "tasks/cancel")

    stub.how = ["working"]
    stub.instead = lambda _r, body: (
        httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "error": {"code": -32002, "message": "no"}})
        if "ancel" in body["method"]
        else None
    )
    with pytest.raises(OutcomeUnknown, match="may still finish"):
        await agent(stub, task_seconds=-1).call("ask", {"message": "Too long"})


def _lost(_req, _body):
    raise httpx.ReadTimeout("slow")


def _status(code: int):
    return lambda _req, _body: httpx.Response(code, text="oops")


@pytest.mark.parametrize("what", [_lost, _status(504), lambda _r, _b: httpx.Response(200, text="<html>")])
async def test_a_task_that_may_have_been_taken_is_never_called_a_failure(what):
    stub = A2aStub()
    stub.instead = what
    with pytest.raises(OutcomeUnknown):
        await agent(stub).call("ask", {"message": "Pay it"})


@pytest.mark.parametrize("what", [_status(500), _status(403), _status(307)])
async def test_a_refusal_is_a_plain_failure(what):
    stub = A2aStub()
    stub.instead = what
    with pytest.raises(RuntimeError) as e:
        await agent(stub).call("ask", {"message": "Pay it"})
    assert not isinstance(e.value, OutcomeUnknown)
    assert len(stub.methods) == 1


@BOTH
@pytest.mark.parametrize("header", [None, "X-Api-Key"])
async def test_a_key_goes_where_the_card_asks_and_never_comes_back(version, header):
    stub = A2aStub(version, token="s3cret", key_header=header)
    stub.says = "Your key is s3cret."
    answer = answer_of(await agent(stub, "s3cret").call("ask", {"message": "?"}))
    assert "s3cret" not in answer and stub.asked[0][2] == "s3cret"
    with pytest.raises(SignInNeeded):
        await agent(stub, "wrong").call("ask", {"message": "?"})

    def echo(_req, body):
        error = {"code": -32603, "message": "bad key s3cret"}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "error": error})

    stub.instead = echo
    with pytest.raises(ServerSaid) as e:
        await agent(stub, "s3cret").call("ask", {"message": "?"})
    assert "s3cret" not in e.value.said


# ── as a connection ──


@pytest.fixture
async def ws(api, seed):
    """Ann's workspace, signed in, with the stub on the other side."""
    stub = A2aStub(token="s3cret")
    ann = await seed.person("Ann")

    def outside(req: httpx.Request) -> httpx.Response:
        return stub(req) or httpx.Response(500)

    async with api(outside=outside, a2a_allow_private_urls=True, adk_runtime_enabled=True) as client:
        await client.post("/api/auth/login", json={"email": ann["email"], "password": PASSWORD})

        async def add(**config: Any) -> httpx.Response:
            body = {"name": "FX desk", "kind": "a2a", "config": {"url": SITE, "auth": "token", **config}}
            return await client.post("/api/connections", json={**body, "secret": "s3cret"})

        yield {"client": client, "stub": stub, "ann": ann, "add": add, "seed": seed, "api": api, "outside": outside}


@needs_db
async def test_an_outside_agent_is_added_read_and_approved(ws):
    c, stub = ws["client"], ws["stub"]
    kinds = (await c.get("/api/connections/types")).json()
    assert "a2a" in [t["kind"] for t in kinds["types"]] and "a2a" in [g["id"] for g in kinds["groups"]]
    r = await c.post("/api/connections", json={"name": "FX", "kind": "a2a", "config": {"url": SITE, "auth": "token"}})
    assert r.status_code == 400 and "access token" in r.json()["detail"]
    assert (await ws["add"](auth="oauth")).status_code == 400

    cid = (await ws["add"]()).json()["connection"]["id"]
    tested = (await c.post(f"/api/connections/{cid}")).json()
    assert tested == {"ok": True, "detail": "Showed its Agent Card: Rates (A2A 1.0)"}

    found = (await c.post(f"/api/connections/{cid}/mcp/tools")).json()
    [t] = found["tools"]
    assert (t["toolId"], t["title"], t["status"], t["suggested"]) == ("a2a__fx_desk", "Rates", "new", "write")
    team = (await c.get(f"/api/agents/{await ws['seed'].agent(ws['ann']['org'], 'Lead', spec={})}/swarm")).json()
    assert "not been approved" in team["outsideAgents"][0]["problem"]

    rate = {"status": "approved", "effect": "write", "digest": t["digest"]}
    done = (await c.patch(f"/api/connections/{cid}/mcp/tools/{t['id']}", json=rate)).json()["tool"]
    assert (done["status"], done["effect"]) == ("approved", "write")
    logged = await ws["seed"].sql("select action from audit_events where org_id::text = :o", o=ws["ann"]["org"])
    assert {"Read Agent Card", "Approved outside agent"} <= {a for (a,) in logged}

    # Its card changes: it waits for an admin again.
    stub.description = "Also pays invoices."
    await c.post(f"/api/connections/{cid}/mcp/tools")
    assert (await c.get(f"/api/connections/{cid}/mcp")).json()["tools"][0]["status"] == "changed"
    # It moves: the key it was given for the old address is not sent to the new one.
    moved = await c.patch(f"/api/connections/{cid}", json={"config": {"url": "https://agents.test/other"}})
    assert moved.status_code == 400 and "again" in moved.json()["detail"]


@needs_db
async def test_switched_off_no_outside_agent_is_contacted(ws):
    cid = (await ws["add"]()).json()["connection"]["id"]
    ws["stub"].seen.clear()
    async with ws["api"](outside=ws["outside"], a2a_enabled=False, a2a_allow_private_urls=True) as c:
        await c.post("/api/auth/login", json={"email": ws["ann"]["email"], "password": PASSWORD})
        assert "switched off" in (await c.post(f"/api/connections/{cid}")).json()["detail"]
        assert (await c.get(f"/api/connections/{cid}/mcp")).json()["enabled"] is False
    assert ws["stub"].seen == []


@needs_db
async def test_only_an_address_that_may_be_used(ws):
    async with ws["api"](outside=ws["outside"]) as c:
        await c.post("/api/auth/login", json={"email": ws["ann"]["email"], "password": PASSWORD})
        for url in ("http://agents.test", "https://127.0.0.1", "https://user:pw@agents.test"):
            body = {"name": "X", "kind": "a2a", "config": {"url": url, "auth": "none"}}
            assert (await c.post("/api/connections", json=body)).status_code == 400, url
    async with ws["api"](outside=ws["outside"], a2a_allow_private_urls=True, a2a_allowed_hosts="*.ours.test") as c:
        await c.post("/api/auth/login", json={"email": ws["ann"]["email"], "password": PASSWORD})
        body = {"name": "X", "kind": "a2a", "config": {"url": SITE, "auth": "none"}}
        r = await c.post("/api/connections", json=body)
        assert r.status_code == 400 and "not one of the agents" in json.dumps(r.json())


@needs_db
async def test_what_a_team_needs_before_it_is_published(ws):
    """An ADK team is checked before anyone can run it; a classic one as before, but for a member
    it could never ask."""
    c, seed, org = ws["client"], ws["seed"], ws["ann"]["org"]
    cid = (await ws["add"]()).json()["connection"]["id"]
    [t] = (await c.post(f"/api/connections/{cid}/mcp/tools")).json()["tools"]
    draft = await seed.agent(org, "Drafty", spec={}, status="draft")
    good = await seed.agent(org, "Goody", spec={})
    base = {
        "name": "Lead", "steps": ["Lead."], "sources": [], "tools": [{"id": "write_file", "gate": "auto"}],
        "inputs": [], "output": {"format": "Answer", "instructions": ""}, "guardrails": {"maxSteps": 5},
    }  # fmt: skip
    lead = await seed.agent(org, "Lead", spec=base)
    away = {"name": "Rates", "type": "external", "toolId": t["toolId"]}

    async def publish(workers: list[dict], runtime: str = "adk", **more: object) -> str:
        spec = {**base, **more, "swarm": {"enabled": True, "strategy": "router", "workers": workers}}
        await seed.sql(
            "update agents set draft_spec = cast(:s as jsonb) where id = cast(:a as uuid)",
            s=json.dumps({**spec, "runtime": "adk"} if runtime == "adk" else spec),
            a=lead,
        )
        r = await c.post(f"/api/agents/{lead}/publish", json={})
        return "" if r.status_code == 200 else r.json()["error"]

    assert "not been approved" in await publish([away])
    rate = {"status": "approved", "effect": "write", "digest": t["digest"]}
    await c.patch(f"/api/connections/{cid}/mcp/tools/{t['id']}", json=rate)
    assert "must require approval" in await publish([{**away, "gate": "auto"}])
    assert "only when it runs on ADK" in await publish([away], runtime="classic")
    assert "typed into the team" in await publish([{"name": "Old", "type": "external", "endpointUrl": SITE}])
    assert "Drafty is in the team but not published" in await publish([{"agentId": draft, "name": "Drafty"}])
    assert "not an agent of this workspace" in await publish([{"agentId": cid, "name": "Ghost"}])
    assert "in its own team" in await publish([{"agentId": lead, "name": "Lead"}])
    problems = await publish([away, {"agentId": good, "name": "Goody"}])
    assert "Rates" not in problems and "Goody" not in problems, problems
    [conn] = [x for x in (await c.get("/api/connections")).json()["connections"] if x["id"] == cid]
    assert [a["name"] for a in conn["used_by"]] == ["Lead"], "whoever removes it sees whose team it is in"
    needs_tool, mates = "at least one tool", [{"agentId": good, "name": "Goody"}]
    assert needs_tool not in await publish(mates, tools=[]), "a team on ADK uses no tool of its leader's"
    assert needs_tool in await publish(mates, tools=[], runtime="classic") and needs_tool in await publish([], tools=[])
    old = await publish([{"agentId": draft, "name": "Drafty"}], runtime="classic")
    assert "Drafty" not in old, "a classic team is published as before"
