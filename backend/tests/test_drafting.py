"""Drafting a skill on the workspace AI key: the request each provider gets, usage
recorded and metered, limits that stop it, the patience with flaky replies, and the
messages admins and everyone else see when the key cannot be used. The providers are
stood in for; nothing leaves the machine."""

import json
from collections.abc import Callable

import httpx
import pytest

from app.llm import step
from tests.conftest import PASSWORD, needs_db

pytestmark = needs_db
GEMINI = "https://generativelanguage.googleapis.com/v1beta/models/"
REPLY = (
    '```json\n{"label": "Duplicate Invoice Check", "description": "When paying invoices.", '
    '"instructions": "1. Look."}\n```'
)


def gemini_ok(text: str = REPLY, prompt: int = 120, out: int = 30, thoughts: int = 5) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "candidates": [{"content": {"parts": [{"text": "thinking", "thought": True}, {"text": text}]}}],
            "usageMetadata": {"promptTokenCount": prompt, "candidatesTokenCount": out, "thoughtsTokenCount": thoughts},
        },
    )


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(step, "BACKOFF_SECONDS", 0)


@pytest.fixture
async def ws(api, seed):
    ann = await seed.person("Ann", owns="Acme Finance")
    bob = await seed.person("Bob")
    await seed.join(bob["id"], ann["org"], "builder")
    await seed.sql(
        "update users set active_org_id = cast(:o as uuid) where id = cast(:u as uuid)", o=ann["org"], u=bob["id"]
    )

    def as_(person, outside: Callable[[httpx.Request], httpx.Response]):
        class _C:
            async def __aenter__(self):
                self.ctx = api(outside=outside)
                client = await self.ctx.__aenter__()
                r = await client.post("/api/auth/login", json={"email": person["email"], "password": PASSWORD})
                assert r.status_code == 200
                return client

            async def __aexit__(self, *exc):
                await self.ctx.__aexit__(*exc)

        return _C()

    async def key(kind: str, secret: str = "k", config: dict | None = None) -> str:
        """Adds a model key and makes it the workspace's (as an admin choosing it would)."""
        cid = (
            await seed.sql(
                """insert into connections (org_id, name, kind, config, secret_enc)
                   values (cast(:o as uuid), :n, :k, cast(:c as jsonb), :s) returning id::text""",
                o=ann["org"],
                n=kind,
                k=kind,
                c=json.dumps(config or {}),
                s=_seal(secret),
            )
        )[0][0]
        await seed.sql(
            "update orgs set ai_key = cast(:k as jsonb) where id = cast(:o as uuid)",
            k=json.dumps({"provider": kind, "connectionId": cid}),
            o=ann["org"],
        )
        return cid

    return {"ann": ann, "bob": bob, "as": as_, "key": key}


def _seal(secret: str) -> str:
    from app.security.crypto import encrypt
    from tests.conftest import make_settings

    return encrypt(secret, make_settings().auth_secret.get_secret_value())


async def _draft(client, brief="Check for duplicate invoices before paying."):
    r = await client.post("/api/skills/draft", json={"brief": brief})
    return r.status_code, r.json()


async def test_drafting_on_gemini_records_what_it_used(ws, seed):
    await ws["key"]("gemini", config={"model": "gemini-2.5-pro"})
    seen: list[httpx.Request] = []

    def outside(req):
        seen.append(req)
        return gemini_ok()

    async with ws["as"](ws["bob"], outside) as client:
        status, body = await _draft(client)
    assert status == 200
    assert body["draft"] == {
        "label": "Duplicate Invoice Check", "name": "duplicate-invoice-check",
        "description": "When paying invoices.", "instructions": "1. Look.",
    }  # fmt: skip
    (req,) = seen
    assert str(req.url) == GEMINI + "gemini-2.5-pro:generateContent"
    sent = json.loads(req.content)
    assert sent["system_instruction"] == {"parts": [{"text": "Follow the instructions exactly."}]}
    assert sent["generationConfig"] == {"temperature": 0.2, "maxOutputTokens": 8192}
    assert sent["contents"][0]["parts"][0]["text"].endswith("DESCRIPTION\nCheck for duplicate invoices before paying.")
    (row,) = await seed.sql(
        """select provider, model, feature, user_id::text, input_tokens, output_tokens, cost_usd::float8
             from usage_events where org_id = cast(:o as uuid)""",
        o=ws["ann"]["org"],
    )
    assert (row.provider, row.model, row.feature, row.user_id) == (
        "gemini",
        "gemini-2.5-pro",
        "skill_writing",
        ws["bob"]["id"],
    )
    assert (row.input_tokens, row.output_tokens) == (120, 35)  # thinking counts as output
    assert row.cost_usd == pytest.approx(120 * 1.25 / 1e6 + 35 * 10 / 1e6)


async def test_drafting_on_anthropic(ws):
    await ws["key"]("anthropic", config={"model": "claude-sonnet-5-5"})
    seen: list[httpx.Request] = []

    def outside(req):
        seen.append(req)
        return httpx.Response(200, json={"content": [{"type": "text", "text": REPLY}], "usage": {"input_tokens": 9}})

    async with ws["as"](ws["bob"], outside) as client:
        status, body = await _draft(client)
    assert status == 200 and body["draft"]["label"] == "Duplicate Invoice Check"
    sent = json.loads(seen[0].content)
    assert (sent["model"], sent["max_tokens"]) == ("claude-sonnet-5-5", 4096)


async def test_what_admins_and_others_are_told_when_the_key_cannot_be_used(ws, seed):
    def rejected(req):
        return httpx.Response(400, json={"error": {"message": "API key not valid. Please pass a valid API key."}})

    # No key at all: nothing to record as a default, so drafting is off.
    async with ws["as"](ws["ann"], rejected) as client:
        none_admin = await _draft(client)
    async with ws["as"](ws["bob"], rejected) as client:
        none_member = await _draft(client)
        empty = await _draft(client, "  ")
    off = "No workspace AI key is chosen, so drafting is off. Choose one under Connections → Workspace AI key."
    assert none_admin == (400, {"detail": off})
    member_msg = "Drafting is unavailable because the workspace AI key isn't working. Ask a workspace admin."
    assert none_member == (400, {"detail": member_msg})
    assert empty == (400, {"detail": "Describe the skill you want drafted."})

    await ws["key"]("gemini")
    async with ws["as"](ws["ann"], rejected) as client:
        bad_admin = await _draft(client)
    async with ws["as"](ws["bob"], rejected) as client:
        bad_member = await _draft(client)
    assert bad_admin[1]["detail"] == (
        "The workspace AI key (Google Gemini) is unavailable: The workspace's Gemini key was rejected. An admin "
        "can check or replace it under Connections. Change it under Connections → Workspace AI key."
    )
    assert bad_member == (400, {"detail": member_msg})
    assert await seed.sql("select 1 from usage_events where org_id = cast(:o as uuid)", o=ws["ann"]["org"]) == []


async def test_a_usage_limit_stops_drafting_and_warns_once(ws, seed):
    org = ws["ann"]["org"]
    await ws["key"]("gemini")
    calls: list[httpx.Request] = []

    def outside(req):
        calls.append(req)
        return gemini_ok(prompt=700, out=100, thoughts=0)

    await seed.sql(
        """insert into usage_limits (org_id, scope, target, period, max_tokens)
           values (cast(:o as uuid), 'provider', 'gemini', 'month', 1000)""",
        o=org,
    )
    async with ws["as"](ws["bob"], outside) as client:
        first = await _draft(client)  # 800 of 1,000: past 80%
        second = await _draft(client)  # 1,600: allowed (checked before), and now over
        third = await _draft(client)  # refused before calling Gemini
    assert first[0] == 200 and second[0] == 200
    assert third == (400, {"detail": (
        "The Google Gemini key has reached its monthly usage limit, so the call was stopped. An admin can raise it "
        "under Usage & limits, or it resets next month."
    )})  # fmt: skip
    assert len(calls) == 2
    alerts = await seed.sql(
        "select level, detail from usage_alerts where org_id = cast(:o as uuid) order by level", o=org
    )
    assert [(a.level, a.detail) for a in alerts] == [
        (80, "800 tokens · $0.00 of 1,000 tokens"),
        (100, "1,600 tokens · $0.00 of 1,000 tokens"),
    ]


async def test_patience_with_flaky_replies(ws, seed):
    await ws["key"]("gemini")  # gemini-2.5-flash by default
    answers = iter(
        [
            httpx.Response(503, json={"error": {"message": "overloaded"}}),
            httpx.Response(200, json={"candidates": [{"content": {"parts": []}, "finishReason": "STOP"}]}),
            gemini_ok(),
        ]
    )
    seen: list[httpx.Request] = []

    def outside(req):
        seen.append(req)
        return next(answers)

    async with ws["as"](ws["bob"], outside) as client:
        status, _ = await _draft(client)
    assert status == 200 and len(seen) == 3
    # After an empty reply it is asked again with a note to carry on.
    assert json.loads(seen[2].content)["contents"][-1]["parts"][0]["text"].startswith(
        "Your last reply could not be used"
    )


async def test_flash_steps_up_to_pro_when_it_keeps_failing(ws, seed):
    await ws["key"]("gemini")
    seen: list[str] = []

    def outside(req):
        seen.append(str(req.url).removeprefix(GEMINI))
        if "flash" in str(req.url):
            return httpx.Response(200, json={"candidates": [{"content": {"parts": []}, "finishReason": "STOP"}]})
        return gemini_ok()

    async with ws["as"](ws["bob"], outside) as client:
        status, _ = await _draft(client)
    assert status == 200
    assert seen == ["gemini-2.5-flash:generateContent"] * 3 + ["gemini-2.5-pro:generateContent"]
    (row,) = await seed.sql("select model from usage_events where org_id = cast(:o as uuid)", o=ws["ann"]["org"])
    assert row.model == "gemini-2.5-pro"


async def test_a_reply_that_is_not_a_skill(ws):
    await ws["key"]("gemini")
    async with ws["as"](ws["bob"], lambda req: gemini_ok("Sorry, I can't help with that.")) as client:
        status, body = await _draft(client)
    assert (status, body) == (400, {"detail": "The model did not return a specification."})
