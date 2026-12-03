"""The Sandbox's routes on a real database: examples, reading code (and what is refused),
which model a test can use, one test step on the workspace's Gemini key (recorded in
usage, and stopped by a limit), and adding the agent as a draft with its audit entry.
What the code readers and the test step make of their input is checked against the
Next.js code in test_sandbox_vectors.py."""

import json

import httpx
import pytest

from app.security.crypto import encrypt
from tests.conftest import PASSWORD, make_settings, needs_db

pytestmark = needs_db

EXAMPLE = '''from google.adk import Agent

@tool
def lookup_customer_orders(customer_id: str) -> dict:
    """Fetch order history."""

agent = Agent(name="Order helper", instruction="""1. Find the customer's order history.
2. Decide whether a refund is due.""", tools=[lookup_customer_orders])
'''


@pytest.fixture
async def ws(api, seed):
    ann = await seed.person("Ann", owns="Acme Finance")
    bob = await seed.person("Bob")
    await seed.join(bob["id"], ann["org"], "builder")
    await seed.sql(
        "update users set active_org_id = cast(:o as uuid) where id = cast(:u as uuid)", o=ann["org"], u=bob["id"]
    )

    def as_(person, outside=None, **kw):
        class _C:
            async def __aenter__(self):
                self.ctx = api(outside=outside, **kw) if outside else api(**kw)
                client = await self.ctx.__aenter__()
                r = await client.post("/api/auth/login", json={"email": person["email"], "password": PASSWORD})
                assert r.status_code == 200
                return client

            async def __aexit__(self, *exc):
                await self.ctx.__aexit__(*exc)

        return _C()

    async def gemini(model: str | None = None) -> None:
        await seed.sql(
            """insert into connections (org_id, name, kind, config, secret_enc)
               values (cast(:o as uuid), 'Gemini', 'gemini', cast(:c as jsonb), :s)""",
            o=ann["org"],
            c=json.dumps({"model": model} if model else {}),
            s=encrypt("g-key", make_settings().auth_secret.get_secret_value()),
        )

    return {"ann": ann, "bob": bob, "as": as_, "gemini": gemini}


async def test_examples_and_reading_code(ws, seed):
    await seed.connection(ws["ann"]["org"], "Ledger", "postgres")
    async with ws["as"](ws["bob"]) as client:
        examples = (await client.get("/api/sandbox/templates")).json()["examples"]
        empty = await client.post("/api/sandbox/parse", json={"code": "  "})
        huge = await client.post("/api/sandbox/parse", json={"code": "x" * 400_001})
        broken = await client.post("/api/sandbox/parse", json={"code": '{"name": "Broken", "tools": [}'})
        r = await client.post("/api/sandbox/parse", json={"code": EXAMPLE})

    assert len(examples) == 12 and {e["framework"] for e in examples} == {"adk", "langchain", "openai", "foundry"}
    assert examples[0]["prompts"] and examples[0]["code"].startswith("from google.adk import Agent")
    assert (empty.status_code, empty.json()) == (400, {"error": "Paste or upload the agent's code first."})
    assert (huge.status_code, huge.json()) == (413, {"error": "That file is too large to read here."})
    assert broken.status_code == 422
    assert broken.json()["error"] == (
        "The code could not be read: Failed to parse Google ADK JSON code: Invalid JSON syntax: "
        'Unexpected token \'}\', ...""tools": [}" is not valid JSON. Ensure valid JSON structure.'
    )
    body = r.json()
    agent = body["agent"]
    assert (agent["framework"], agent["language"], agent["name"]) == ("adk", "python", "Order helper")
    assert agent["steps"] == ["Find the customer's order history.", "Decide whether a refund is due."]
    assert [t["name"] for t in agent["tools"]] == ["lookup_customer_orders"]
    assert body["suggestions"] == [{"id": None, "match": "none"}]
    assert body["connected"] == ["postgres"]
    assert {"id": "sql_query", "label": "Query a database", "risk": "low", "needs": "postgres"}.items() <= next(
        t for t in body["catalog"] if t["id"] == "sql_query"
    ).items()


async def test_which_model_a_test_can_use(ws, api):
    async with ws["as"](ws["bob"]) as client:
        none = (await client.get("/api/sandbox/bench")).json()
    async with ws["as"](ws["bob"], gemini_api_key="server-key") as client:
        server = (await client.get("/api/sandbox/bench")).json()
    await ws["gemini"](" gemini-2.5-pro ")
    async with ws["as"](ws["bob"]) as client:
        own = (await client.get("/api/sandbox/bench")).json()
    assert none == {"engines": []}
    assert server == {"engines": [{"id": "gemini", "label": "Gemini", "model": "gemini-2.5-flash"}]}
    assert own == {"engines": [{"id": "gemini", "label": "Gemini", "model": "gemini-2.5-pro"}]}


async def test_a_test_step_on_the_workspace_key(ws, seed):
    await ws["gemini"]()
    sent: list[httpx.Request] = []

    def outside(req: httpx.Request) -> httpx.Response:
        sent.append(req)
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [
                    {"text": "Let me check."},
                    {"functionCall": {"name": "lookup_order", "args": {"order_id": "O-1"}}},
                ]}}],
                "usageMetadata": {"promptTokenCount": 50, "candidatesTokenCount": 10},
            },
        )  # fmt: skip

    step = {
        "engine": "gemini",
        "agent": {"name": "Order helper", "purpose": "", "instruction": "Help.", "steps": ["Look"]},
        "tools": [{"name": "lookup_order", "description": "Find an order", "parameters": {}}],
        "transcript": [{"role": "user", "text": "Where is O-1?"}],
    }
    async with ws["as"](ws["bob"], outside) as client:
        wrong_engine = await client.post("/api/sandbox/bench", json={**step, "engine": "claude"})
        nothing = await client.post("/api/sandbox/bench", json={**step, "transcript": []})
        too_long = await client.post("/api/sandbox/bench", json={**step, "transcript": step["transcript"] * 81})
        r = await client.post("/api/sandbox/bench", json=step)

    assert (wrong_engine.status_code, wrong_engine.json()) == (
        400, {"error": "Testing runs on Gemini: add a Gemini key under Connections."}
    )  # fmt: skip
    assert (nothing.status_code, nothing.json()) == (400, {"error": "Nothing to send yet."})
    assert too_long.json() == {"error": "This test has gone on long enough. Start a new one."}
    (req,) = sent
    assert req.headers["x-goog-api-key"] == "g-key"
    assert str(req.url).endswith("/models/gemini-2.5-flash:generateContent")
    body = r.json()
    assert (body["text"], body["model"], body["engine"]) == ("Let me check.", "gemini-2.5-flash", "gemini")
    (call,) = body["calls"]
    assert (call["name"], call["args"]) == ("lookup_order", {"order_id": "O-1"})
    assert call["sample"]["order_id"] == "O-1"
    (used,) = await seed.sql(
        "select feature, provider, input_tokens, output_tokens from usage_events where org_id = cast(:o as uuid)",
        o=ws["ann"]["org"],
    )
    assert tuple(used) == ("sandbox", "gemini", 50, 10)


async def test_a_usage_limit_stops_a_test(ws, seed):
    await ws["gemini"]()
    # 20 tokens used of a 10-token monthly limit on the Gemini key.
    await seed.sql(
        """insert into usage_limits (org_id, scope, target, period, max_tokens)
           values (cast(:o as uuid), 'provider', 'gemini', 'month', 10)""",
        o=ws["ann"]["org"],
    )
    await seed.sql(
        """insert into usage_events (org_id, provider, model, feature, input_tokens, output_tokens)
           values (cast(:o as uuid), 'gemini', 'gemini-2.5-flash', 'sandbox', 15, 5)""",
        o=ws["ann"]["org"],
    )
    calls: list[httpx.Request] = []
    async with ws["as"](ws["bob"], lambda req: calls.append(req) or httpx.Response(200, json={})) as client:
        r = await client.post(
            "/api/sandbox/bench",
            json={"engine": "gemini", "agent": {"name": "A"}, "transcript": [{"role": "user", "text": "Hi"}]},
        )
    assert r.status_code == 429 and "usage limit" in r.json()["error"] and not calls


async def test_adding_the_agent_as_a_draft(ws, seed):
    org = ws["ann"]["org"]
    spec = {"name": "Order helper", "archetype": "operator", "purpose": "Help with orders.", "steps": ["Look"],
            "tools": [{"id": "sql_query", "gate": "auto"}]}  # fmt: skip
    async with ws["as"](ws["bob"]) as client:
        bad = await client.post("/api/sandbox/promote", json={"spec": {}})
        odd = await client.post("/api/sandbox/promote", json={"spec": spec, "framework": 5})
        r = await client.post(
            "/api/sandbox/promote", json={"name": " Orders ", "spec": spec, "sourceCode": EXAMPLE, "framework": "ADK"}
        )
    assert (bad.status_code, bad.json()) == (400, {"error": "Invalid agent specification to promote."})
    assert (odd.status_code, odd.json()) == (500, {"error": "framework.toLowerCase is not a function"})
    body = r.json()
    assert body["ok"] is True and body["name"] == "Orders"
    (row,) = await seed.sql(
        "select name, description, archetype, status, owner_id::text, draft_spec from agents"
        " where org_id = cast(:o as uuid)",
        o=org,
    )  # the odd framework stored nothing
    assert (row.name, row.description, row.archetype, row.status, row.owner_id) == (
        "Orders", "Help with orders.", "operator", "draft", ws["bob"]["id"]
    )  # fmt: skip
    d = row.draft_spec
    assert (d["name"], d["domain"], d["brief"], d["trigger"], d["tools"]) == (
        "Orders", "General", "Help with orders.", {"type": "manual"}, [{"id": "sql_query", "gate": "auto"}]
    )  # fmt: skip
    assert d["guardrails"]["maxSteps"] == 12 and d["output"]["format"] == "Markdown summary report"
    (entry,) = await seed.sql(
        "select action, actor_name, entity_id, detail from audit_events where org_id = cast(:o as uuid)"
        " and entity = 'agent'",
        o=org,
    )
    assert (entry.action, entry.actor_name, entry.entity_id) == (
        "Promoted Google ADK agent to workspace",
        "Bob",
        body["agentId"],
    )
    assert entry.detail == {"name": "Orders", "archetype": "operator", "framework": "Google ADK", "toolsCount": 1,
                            "hasSource": True}  # fmt: skip
