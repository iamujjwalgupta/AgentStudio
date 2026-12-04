"""The API other applications call (/api/v1): invoking an agent with a workspace API
key, waiting for the result or asking for it again, the OpenAPI description, and the
refusals, on a real database with the model stood in for. Answers and messages are
those of the Next.js routes (src/app/api/v1)."""

import asyncio
import json
import secrets
from typing import Any

import httpx
import pytest

from app.engine import guardrails
from app.llm import step
from app.repositories.api_keys import hash_key
from app.security.crypto import encrypt
from tests.conftest import PASSWORD, make_settings, needs_db

pytestmark = needs_db

SPEC: dict[str, Any] = {
    "name": "Payment checker",
    "purpose": "Check payment runs.",
    "steps": ["Check the run."],
    "sources": [],
    "tools": [],
    "inputs": [],
    "output": {"format": "markdown", "instructions": ""},
    "guardrails": {"maxSteps": 6},
}


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(step, "BACKOFF_SECONDS", 0)
    guardrails._buckets.clear()


def reply(text: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "candidates": [{"content": {"parts": [{"text": text}]}}],
            "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 10},
        },
    )


@pytest.fixture
async def ws(api, seed):
    ann = await seed.person("Ann", owns="Acme")
    await seed.sql(
        """insert into connections (org_id, name, kind, config, secret_enc)
           values (cast(:o as uuid), 'Gemini', 'gemini', '{}', :s)""",
        o=ann["org"],
        s=encrypt("gk", make_settings().auth_secret.get_secret_value()),
    )
    checker = await seed.agent(ann["org"], "Payment checker", spec=SPEC)
    draft = await seed.agent(ann["org"], "Draft only", status="draft", spec=SPEC)
    retired = await seed.agent(ann["org"], "Old one", status="retired", spec=SPEC)

    async def key(name: str, agents: list[str] | None = None, *, revoked: bool = False, orphan: bool = False) -> str:
        raw = "as_live_" + secrets.token_urlsafe(24)
        await seed.sql(
            """insert into api_keys (org_id, name, prefix, key_hash, agent_ids, created_by, created_by_name, revoked_at)
               values (cast(:o as uuid), :n, :p, :h, cast(:a as uuid[]), cast(:u as uuid), 'Ann',
                       case when :r then now() end)""",
            o=ann["org"], n=name, p=raw[:12], h=hash_key(raw), a=agents, u=None if orphan else ann["id"], r=revoked,
        )  # fmt: skip
        return raw

    return {"ann": ann, "checker": checker, "draft": draft, "retired": retired, "key": key}


def bearer(raw: str) -> dict[str, str]:
    return {"authorization": f"Bearer {raw}"}


async def test_invoking_with_a_key_and_waiting_for_the_answer(api, ws, seed):
    raw = await ws["key"]("Payments bot")
    replies = [reply("Clean."), reply("Final: all clean.")]
    async with api(outside=lambda _r: replies.pop(0)) as client:
        r = await client.post(
            f"/api/v1/agents/{ws['checker']}/invoke?wait=true", headers=bearer(raw), json={"input": "Check run 42"}
        )
    assert r.status_code == 200
    body = r.json()
    run_id = body["runId"]
    assert {k: body[k] for k in ("agentId", "agentName", "version", "status", "message", "output", "error")} == {
        "agentId": ws["checker"],
        "agentName": "Payment checker",
        "version": 1,
        "status": "completed",
        "message": "Finished.",
        "output": "Final: all clean.",
        "error": None,
    }
    assert body["waitingFor"] == [] and body["dryRun"] is False and body["stepsCount"] == 2
    assert body["usage"]["inputTokens"] == 200 and body["usage"]["model"] == "gemini-2.5-flash"
    assert body["statusUrl"] == f"http://test/api/v1/runs/{run_id}" and body["runUrl"] == f"http://test/runs/{run_id}"
    assert body["dlp"] == {"applied": False, "inputDetections": []}
    [(trigger, started_by, key_name)] = await seed.sql(
        """select r.trigger, r.started_by::text, k.name from runs r join api_keys k on k.id = r.api_key_id
            where r.id = cast(:r as uuid)""",
        r=run_id,
    )
    assert (trigger, started_by, key_name) == ("api", ws["ann"]["id"], "Payments bot")
    started = await seed.sql(
        "select actor_name from audit_events where action = 'Started run' and org_id = cast(:o as uuid)",
        o=ws["ann"]["org"],
    )
    assert started == [("API key “Payments bot”",)]


async def test_invoking_without_waiting_then_asking_again(api, ws):
    raw = await ws["key"]("Bot")
    other = await ws["key"]("Another bot")
    go = asyncio.Event()

    async def slow_model(_req: httpx.Request) -> httpx.Response:
        await go.wait()
        return reply("Done.")

    async with api(outside=slow_model) as client:
        r = await client.post(f"/api/v1/agents/{ws['checker']}/invoke", headers=bearer(raw), json={})
        assert r.status_code == 202
        first = r.json()
        assert first["status"] == "running"
        assert first["message"] == "The agent is still working. Ask the statusUrl again in a few seconds."
        # Only the key that started a run can read it back.
        r = await client.get(f"/api/v1/runs/{first['runId']}", headers=bearer(other))
        assert (r.status_code, r.json()) == (404, {"error": "No such run for this key."})
        go.set()
        for _ in range(200):
            r = await client.get(f"/api/v1/runs/{first['runId']}", headers=bearer(raw))
            if r.status_code == 200:
                break
            await asyncio.sleep(0.05)
    assert r.status_code == 200 and r.json()["output"] == "Done."


async def test_the_openapi_description(api, ws):
    raw = await ws["key"]("Bot")
    async with api() as client:
        r = await client.get(f"/api/v1/agents/{ws['checker']}/invoke", headers=bearer(raw))
        assert (await client.options(f"/api/v1/agents/{ws['checker']}/invoke")).status_code == 204
    doc = r.json()
    assert doc["info"] == {
        "title": "Payment checker - Agent Studio API",
        "description": "Check payment runs.",
        "version": "1",
    }
    assert doc["servers"] == [{"url": "http://test/api/v1"}]
    assert list(doc["paths"]) == [f"/agents/{ws['checker']}/invoke", "/runs/{runId}"]


async def test_who_is_turned_away(api, ws, seed):
    narrow = await ws["key"]("Narrow", [ws["draft"]])
    revoked = await ws["key"]("Gone", revoked=True)
    orphan = await ws["key"]("Orphan", orphan=True)
    wide = await ws["key"]("Wide")
    zed = await seed.person("Zed")
    theirs = await seed.agent(zed["org"], "Theirs", spec=SPEC)
    url = f"/api/v1/agents/{ws['checker']}/invoke"
    async with api() as client:

        async def call(path: str, headers: dict[str, str] | None = None) -> tuple[int, Any]:
            r = await client.post(path, headers=headers or {}, json={})
            return r.status_code, r.json()

        assert await call(url) == (
            401,
            {
                "error": "Send an API key in the Authorization header (Bearer as_live_…). Admins create keys under "
                "Workspace → API keys."
            },
        )
        assert await call(url, bearer("sk-123")) == (
            401,
            {"error": "That is not an Agent Studio API key. Keys start with as_live_."},
        )
        assert await call(url, {"x-api-key": "as_live_nope"}) == (
            401,
            {"error": "That API key is not valid, or has been revoked."},
        )
        assert (await call(url, bearer(revoked)))[0] == 401
        assert await call(url, bearer(orphan)) == (
            401,
            {"error": "The account that created this API key no longer exists. Ask an admin for a new key."},
        )
        assert await call(url, bearer(narrow)) == (
            403,
            {
                "error": "The API key “Narrow” is not allowed to run this agent. An admin can widen it under "
                "Workspace → API keys."
            },
        )
        assert await call(f"/api/v1/agents/{theirs}/invoke", bearer(wide)) == (404, {"error": "Agent not found"})
        assert await call(f"/api/v1/agents/{ws['draft']}/invoke", bearer(wide)) == (
            409,
            {
                "error": "Draft only has no published version yet. API keys run published agents only; publish it in "
                "Agent Studio first."
            },
        )
        assert await call(f"/api/v1/agents/{ws['retired']}/invoke", bearer(wide)) == (
            409,
            {"error": "This agent is retired and cannot be invoked."},
        )


async def test_the_rate_limit_and_a_signed_in_member(api, ws, seed):
    limited = await seed.agent(
        ws["ann"]["org"], "Once a minute", spec={**SPEC, "guardrails": {"maxSteps": 6, "rateLimitRpm": 1}}
    )
    raw = await ws["key"]("Bot")
    replies = [reply("Ok."), reply("Final."), reply("Draft ok."), reply("Final draft.")]
    async with api(outside=lambda _r: replies.pop(0)) as client:
        r = await client.post(f"/api/v1/agents/{limited}/invoke?wait=10", headers=bearer(raw), json={})
        assert r.status_code == 200
        r = await client.post(f"/api/v1/agents/{limited}/invoke", headers=bearer(raw), json={})
        assert r.status_code == 429 and r.json()["error"] == "Too Many Requests"
        assert r.json()["message"] == "Rate limit of 1 RPM exceeded for Once a minute."
        assert r.headers["retry-after"] == str(r.json()["retryAfterSeconds"])
        # A member signed in runs the draft of an agent that has no published version.
        await client.post("/api/auth/login", json={"email": ws["ann"]["email"], "password": PASSWORD})
        r = await client.post(f"/api/v1/agents/{ws['draft']}/invoke?wait=true", json={"input": "Try it"})
        assert r.status_code == 200 and r.json()["version"] is None and r.json()["output"] == "Final draft."
        r = await client.get(f"/api/v1/runs/{r.json()['runId']}")
        assert r.status_code == 200
    assert json.loads(json.dumps(r.json()))["agentName"] == "Draft only"
