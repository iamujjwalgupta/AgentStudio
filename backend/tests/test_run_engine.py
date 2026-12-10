"""Running an agent through the API: starting a run (and the reasons one is refused),
the engine working in the background on a stood-in model, an action held for a
person, the run page's data, and the live feed. Exact behaviour step by step is
checked against the Next.js engine by the vectors and the parity runs; these check
the routes around it."""

import asyncio
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.engine import guardrails
from app.llm import step
from app.repositories.usage import used_since
from tests.conftest import PASSWORD, needs_db

pytestmark = needs_db

SPEC: dict[str, Any] = {
    "name": "Payment checker",
    "purpose": "Check the payment run.",
    "steps": ["Read the run.", "Report duplicates."],
    "sources": [],
    "tools": [],
    "inputs": [{"key": "period", "label": "Period", "type": "text", "required": True}],
    "output": {"format": "markdown", "instructions": ""},
    "guardrails": {"maxSteps": 8},
}


def answer(text: str | None = None, calls: list[tuple[str, dict]] | None = None) -> httpx.Response:
    parts: list[dict[str, Any]] = [{"text": text}] if text else []
    parts += [{"functionCall": {"name": n, "args": a}} for n, a in calls or []]
    return httpx.Response(
        200,
        json={
            "candidates": [{"content": {"parts": parts}}],
            "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 20},
        },
    )


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(step, "BACKOFF_SECONDS", 0)
    guardrails._buckets.clear()


def _seal(secret: str) -> str:
    from app.security.crypto import encrypt
    from tests.conftest import make_settings

    return encrypt(secret, make_settings().auth_secret.get_secret_value())


@pytest.fixture
async def ws(api, seed):
    ann = await seed.person("Ann", owns="Acme Finance")
    await seed.sql(
        """insert into connections (org_id, name, kind, config, secret_enc)
           values (cast(:o as uuid), 'Gemini', 'gemini', '{}', :s)""",
        o=ann["org"],
        s=_seal("gk"),
    )

    def as_ann(outside: Callable[[httpx.Request], httpx.Response]):
        class _C:
            async def __aenter__(self):
                self.ctx = api(outside=outside)
                client = await self.ctx.__aenter__()
                r = await client.post("/api/auth/login", json={"email": ann["email"], "password": PASSWORD})
                assert r.status_code == 200
                return client

            async def __aexit__(self, *exc):
                await self.ctx.__aexit__(*exc)

        return _C()

    async def agent(spec: dict | None = None, **kw: Any) -> str:
        return await seed.agent(ann["org"], "Payment checker", spec=spec if spec is not None else SPEC, **kw)

    return {"ann": ann, "as": as_ann, "agent": agent}


def scripted(*replies: httpx.Response) -> tuple[Callable[[httpx.Request], httpx.Response], list[dict]]:
    queue = list(replies)
    sent: list[dict] = []

    def outside(req: httpx.Request) -> httpx.Response:
        sent.append(json.loads(req.content))
        return queue.pop(0) if queue else httpx.Response(500, json={"error": {"message": "nothing scripted"}})

    return outside, sent


async def settled(client: httpx.AsyncClient, run_id: str) -> dict:
    """The run page's data once the engine has stopped working on it."""
    for _ in range(200):
        r = await client.get(f"/api/runs/{run_id}")
        body = r.json()
        if body["run"]["status"] != "running":
            return body
        await asyncio.sleep(0.05)
    raise AssertionError("the run did not settle")


async def test_a_run_from_start_to_finish(ws, seed):
    agent = await ws["agent"]()
    outside, sent = scripted(answer("All 14 invoices are clean."), answer("Final: nothing to hold."))
    async with ws["as"](outside) as client:
        r = await client.post("/api/runs", json={"agentId": agent, "values": {"period": "Q3"}, "input": "Hurry."})
        assert r.status_code == 202
        run_id = r.json()["runId"]
        body = await settled(client, run_id)

    run = body["run"]
    assert run["status"] == "completed"
    assert run["output"] == "Final: nothing to hold."
    assert run["input"] == "Here is what you have been given:\nPeriod: Q3\n\nHurry."
    assert run["agent_name"] == "Payment checker" and run["started_by_name"] == "Ann"
    assert run["version"] == 1 and run["trigger"] == "manual" and "state" not in run
    assert run["input_tokens"] == 200 and run["output_tokens"] == 40 and run["model"] == "gemini-2.5-flash"
    assert [(s["kind"], s["title"]) for s in body["steps"]] == [("model", "Reasoning"), ("model", "Deliverable")]
    assert body["approvals"] == [] and body["childRuns"] == [] and body["parentRun"] is None
    assert body["deliverable"] is None
    # The first request: the procedure, the tools every agent has, and the opening message.
    first = sent[0]
    assert "PROCEDURE — follow in order" in first["system_instruction"]["parts"][0]["text"]
    assert [t["name"] for t in first["tools"][0]["functionDeclarations"]] == ["present_result"]
    # The second: told to check what it never tried before finishing.
    assert sent[1]["contents"][-1]["parts"][0]["text"].startswith("Before you finish, check your procedure")
    audit = await seed.sql(
        "select action from audit_events where org_id = cast(:o as uuid) order by at, id", o=ws["ann"]["org"]
    )
    assert [a[0] for a in audit][-2:] == ["Started run", "Run completed"]
    usage = await seed.sql("select feature, input_tokens from usage_events where run_id = cast(:r as uuid)", r=run_id)
    assert usage == [("agent_run", 100), ("agent_run", 100)]


async def test_a_replayed_run_costs_nothing_and_counts_against_no_limit(ws, seed, tmp_path, monkeypatch):
    """Record a run, then replay it (ADR-004, Phase 1a WS5): the same answer, no provider
    called, and the run and its usage rows priced at nothing and marked as replayed."""
    agent = await ws["agent"]()
    monkeypatch.setenv("MODEL_CASSETTES", str(tmp_path))
    monkeypatch.setenv("MODEL_MODE", "record")
    outside, _ = scripted(answer("All 14 invoices are clean."), answer("Final: nothing to hold."))
    async with ws["as"](outside) as client:
        r = await client.post("/api/runs", json={"agentId": agent, "values": {"period": "Q3"}})
        recorded = r.json()["runId"]
        assert (await settled(client, recorded))["run"]["status"] == "completed"
    (tmp_path / "pending").mkdir()
    (tmp_path / f"{recorded}.json").rename(tmp_path / "pending" / "case.json")

    monkeypatch.setenv("MODEL_MODE", "replay")
    nothing, sent = scripted()
    async with ws["as"](nothing) as client:
        r = await client.post("/api/runs", json={"agentId": agent, "values": {"period": "Q3"}})
        replayed = r.json()["runId"]
        body = await settled(client, replayed)
    assert body["run"]["status"] == "completed" and body["run"]["output"] == "Final: nothing to hold."
    assert sent == []  # no provider was called

    def cost(run_id: str):
        return seed.sql("select cost_usd::float8 from runs where id = cast(:r as uuid)", r=run_id)

    assert (await cost(recorded))[0][0] > 0 and (await cost(replayed))[0][0] == 0
    usage = await seed.sql(
        "select run_id::text, replayed, cost_usd::float8, input_tokens from usage_events"
        " where run_id in (cast(:a as uuid), cast(:b as uuid)) order by run_id, at",
        a=recorded,
        b=replayed,
    )
    rows = {(run, flag, c == 0, tokens) for run, flag, c, tokens in usage}
    # The tokens are kept, so a replay still shows what the run used; only the price is nothing.
    assert rows == {(recorded, False, False, 100), (replayed, True, True, 100)}

    async with AsyncSession(seed.engine) as session:
        used = await used_since(session, ws["ann"]["org"], "agent", agent, datetime.now(UTC) - timedelta(days=1))
    assert used["tokens"] == 240  # the recorded run's two calls only


async def test_why_a_run_does_not_start(ws, seed):
    agent = await ws["agent"]()
    retired = await seed.agent(ws["ann"]["org"], "Old one", status="retired", spec=SPEC)
    empty = await seed.agent(ws["ann"]["org"], "Empty", spec={**SPEC, "steps": []})
    once_a_minute = {**SPEC, "guardrails": {"maxSteps": 8, "rateLimitRpm": 1}}
    limited = await seed.agent(ws["ann"]["org"], "Limited", spec=once_a_minute)
    outside, _ = scripted(answer("ok"), answer("ok"), answer("ok"), answer("ok"))
    async with ws["as"](outside) as client:

        async def start(**body: Any) -> tuple[int, dict]:
            r = await client.post("/api/runs", json=body)
            return r.status_code, r.json()

        assert await start(agentId="00000000-0000-0000-0000-000000000000") == (404, {"error": "Agent not found"})
        assert await start(agentId="not-an-id") == (404, {"error": "Agent not found"})
        assert await start(agentId=retired, values={"period": "Q3"}) == (
            409,
            {"error": "That agent is retired. Restore it before running it again."},
        )
        assert await start(agentId=empty) == (400, {"error": "Add instructions before running this agent."})
        assert await start(agentId=agent, values={"period": "  "}) == (
            400,
            {"error": "Fill in Period before running this agent.", "missing": ["Period"]},
        )
        code, first = await start(agentId=limited, values={"period": "Q3"})
        assert code == 202
        code, second = await start(agentId=limited, values={"period": "Q3"})
        assert code == 429 and second["error"].startswith("Rate limit exceeded for agent (1 RPM). Please retry in")
        await settled(client, first["runId"])

        await seed.sql(
            """insert into usage_limits (org_id, scope, target, period, max_tokens)
               values (cast(:o as uuid), 'agent', :a, 'month', 10)""",
            o=ws["ann"]["org"],
            a=agent,
        )
        await seed.sql(
            """insert into usage_events (org_id, provider, feature, agent_id, input_tokens)
               values (cast(:o as uuid), 'gemini', 'agent_run', cast(:a as uuid), 50)""",
            o=ws["ann"]["org"],
            a=agent,
        )
        code, body = await start(agentId=agent, values={"period": "Q3"})
        assert code == 402 and "has reached its monthly usage limit" in body["error"]
    await seed.sql("delete from usage_limits where org_id = cast(:o as uuid)", o=ws["ann"]["org"])
    await seed.sql("delete from usage_alerts where org_id = cast(:o as uuid)", o=ws["ann"]["org"])


async def test_an_action_held_for_a_person(ws, seed):
    spec = {**SPEC, "inputs": [], "tools": [{"id": "send_email", "gate": "auto"}]}
    agent = await ws["agent"](spec)
    outside, _ = scripted(answer("Emailing AP.", [("send_email", {"to": "ap@x.test", "subject": "Hold", "body": "b"})]))
    async with ws["as"](outside) as client:
        r = await client.post("/api/runs", json={"agentId": agent})
        body = await settled(client, r.json()["runId"])
    assert body["run"]["status"] == "awaiting_approval"
    [held] = body["approvals"]
    assert held["tool"] == "send_email" and held["status"] == "pending"
    assert held["payload"] == {"to": "ap@x.test", "subject": "Hold", "body": "b"}
    assert held["tool_label"] == "Send an email" and held["tool_risk"] == "medium"
    # Ann started the run, but nobody else could decide it: she may, and it is stamped as hers.
    assert held["canDecide"] is True and held["blocked"] is None and held["selfWouldApprove"] is True
    assert [s["title"] for s in body["steps"]] == ["Reasoning", "Send an email — waiting for approval"]
    audit = await seed.sql(
        "select actor_name, detail from audit_events where action = 'Requested approval' and org_id = cast(:o as uuid)",
        o=ws["ann"]["org"],
    )
    assert audit == [("agent", {"tool": "send_email", "enforcedByFloor": True})]


async def test_the_live_feed(ws):
    agent = await ws["agent"]({**SPEC, "inputs": []})
    outside, _ = scripted(answer("Clean."), answer("Final: clean."))
    async with ws["as"](outside) as client:
        r = await client.post("/api/runs", json={"agentId": agent})
        run_id = r.json()["runId"]
        events: list[tuple[str, Any]] = []
        async with client.stream("GET", f"/api/runs/{run_id}/stream") as res:
            assert res.status_code == 200
            assert res.headers["content-type"] == "text/event-stream; charset=utf-8"
            name = None
            async for line in res.aiter_lines():
                if line.startswith("event: "):
                    name = line[7:]
                elif line.startswith("data: "):
                    events.append((name, json.loads(line[6:])))
    kinds = [e[0] for e in events]
    assert kinds[0] == "init" and kinds[-1] == "done"
    assert events[0][1]["run"]["agent_name"] == "Payment checker"
    assert events[-1][1] == {"status": "completed", "output": "Final: clean.", "error": None}
    seen = events[0][1]["steps"] + [d for k, d in events if k == "step"]
    assert [s["title"] for s in seen] == ["Reasoning", "Deliverable"]


async def test_another_workspaces_run_is_not_there(ws, seed):
    other = await seed.person("Zed")
    other_agent = await seed.agent(other["org"], "Theirs", spec=SPEC)
    their_run = await seed.run(other["org"], other_agent)
    outside, _ = scripted()
    async with ws["as"](outside) as client:
        for path in (f"/api/runs/{their_run}", f"/api/runs/{their_run}/stream", "/api/runs/nope"):
            r = await client.get(path)
            assert (r.status_code, r.json()) == (404, {"error": "Not found"})
        listed = (await client.get("/api/runs")).json()["runs"]
        assert their_run not in [x["id"] for x in listed]
