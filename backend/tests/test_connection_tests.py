"""Testing connections, kind by kind, and choosing the workspace AI key. Outside
services are stood in for: HTTP ones by a mock transport, Redis and SMTP by small
local servers; the database test connects to the test database itself."""

import asyncio
import json
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import httpx
import pytest

from app.integrations.s3 import sign_request
from tests.conftest import PASSWORD, TEST_DATABASE_URL, needs_db

VECTORS = json.loads((Path(__file__).parent / "fixtures" / "s3_vectors.json").read_text(encoding="utf-8"))


def test_s3_requests_are_signed_exactly_as_nextjs_signs_them():
    for v in VECTORS:
        i = v["input"]
        url, headers = sign_request(
            method=i["method"],
            path=i["path"],
            config=i["config"],
            secret_access_key=i["secretAccessKey"],
            query=i.get("queryParams"),
            payload=i["payload"].encode(),
            content_type=i.get("contentType"),
            now=datetime.fromisoformat(v["at"].replace("Z", "+00:00")),
        )
        assert (url, headers) == (v["url"], v["headers"])


# ── against a database ─────────────────────────────────────────────────────


@pytest.fixture
def ws(api, seed):
    """Ann owns Acme; Bob is a builder there. `outside` answers for the services."""
    state: dict = {}

    async def setup():
        ann = await seed.person("Ann", owns="Acme Finance")
        bob = await seed.person("Bob")
        await seed.join(bob["id"], ann["org"], "builder")
        await seed.sql(
            "update users set active_org_id = cast(:o as uuid) where id = cast(:u as uuid)", o=ann["org"], u=bob["id"]
        )
        state.update(ann=ann, bob=bob)

    def as_(person, outside: Callable[[httpx.Request], httpx.Response] | None = None, **settings):
        class _C:
            async def __aenter__(self):
                self.ctx = api(outside=outside, **settings)
                client = await self.ctx.__aenter__()
                r = await client.post("/api/auth/login", json={"email": person["email"], "password": PASSWORD})
                assert r.status_code == 200
                return client

            async def __aexit__(self, *exc):
                await self.ctx.__aexit__(*exc)

        return _C()

    state.update(setup=setup, as_=as_)
    return state


async def _add(client, body):
    r = await client.post("/api/connections", json=body)
    assert r.status_code == 200, r.text
    return r.json()["connection"]["id"]


async def _test(client, cid):
    r = await client.post(f"/api/connections/{cid}")
    assert r.status_code == 200, r.text
    return r.json()


@needs_db
async def test_http_kinds_and_what_is_recorded(ws, seed):
    await ws["setup"]()
    seen: list[httpx.Request] = []

    def outside(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        u = str(req.url)
        if u.startswith("https://api.example/v1/health"):
            return httpx.Response(204)
        if u.startswith("https://down.example"):
            return httpx.Response(503)
        if u == "https://hooks.slack.test/ok":
            return httpx.Response(200, text="ok")
        if u == "https://hooks.slack.test/bad":
            return httpx.Response(404, text="no_service")
        if u == "https://teams.test/hook":
            return httpx.Response(200)
        if u == "https://org.atlassian.test/rest/api/3/myself":
            return httpx.Response(200, json={"displayName": "Fin Bot"})
        if u == "https://api.github.com/repos/acme/ledger":
            return httpx.Response(200, json={"full_name": "acme/ledger"})
        if u == "https://api.github.com/user":
            return httpx.Response(401, json={"message": "Bad credentials"})
        if u == "https://generativelanguage.googleapis.com/v1beta/models":
            return httpx.Response(200 if req.headers["x-goog-api-key"] == "good" else 400)
        return httpx.Response(500)

    async with ws["as_"](ws["ann"], outside=outside) as client:
        api_ = await _add(
            client,
            {"name": "API", "kind": "http", "config": {"baseUrl": "https://api.example/v1/", "testPath": "/health"},
             "secret": "tok"},
        )  # fmt: skip
        await seed.sql(
            """update connections set config = config || '{"testPath": "/health", "authScheme": "Token"}'
                where id = cast(:i as uuid)""",
            i=api_,
        )
        down = await _add(client, {"name": "Down", "kind": "http", "config": {"baseUrl": "https://down.example"}})
        slack = await _add(client, {"name": "S", "kind": "slack", "secret": "https://hooks.slack.test/ok"})
        slack_bad = await _add(client, {"name": "S2", "kind": "slack", "secret": "https://hooks.slack.test/bad"})
        teams = await _add(client, {"name": "T", "kind": "msteams", "secret": "https://teams.test/hook"})
        jira = await _add(
            client,
            {
                "name": "J",
                "kind": "jira",
                "config": {"host": "https://org.atlassian.test/", "email": "b@x.io"},
                "secret": "t",
            },
        )
        gh = await _add(client, {"name": "G", "kind": "github", "config": {"repo": " acme/ledger "}, "secret": "t"})
        gh_user = await _add(client, {"name": "G2", "kind": "github", "secret": "bad"})
        gem = await _add(client, {"name": "Gem", "kind": "gemini", "secret": "good"})
        results = {name: await _test(client, cid) for name, cid in [
            ("api", api_), ("down", down), ("slack", slack), ("slack_bad", slack_bad), ("teams", teams),
            ("jira", jira), ("gh", gh), ("gh_user", gh_user), ("gem", gem),
        ]}  # fmt: skip
        listed = {c["id"]: c for c in (await client.get("/api/connections")).json()["connections"]}
        activity = (await client.get(f"/api/connections/{down}")).json()["activity"]

    assert results == {
        "api": {"ok": True, "detail": "https://api.example/v1 responded 204"},
        "down": {"ok": False, "detail": "https://down.example responded 503"},
        "slack": {"ok": True, "detail": "Test message posted"},
        "slack_bad": {"ok": False, "detail": "no_service"},
        "teams": {"ok": True, "detail": "Test message posted to Teams"},
        "jira": {"ok": True, "detail": "Jira connected as Fin Bot"},
        "gh": {"ok": True, "detail": "GitHub connected · acme/ledger"},
        "gh_user": {"ok": False, "detail": "Bad credentials"},
        "gem": {"ok": True, "detail": "Key accepted by Google Gemini"},
    }
    by_url = {str(r.url): r for r in seen}
    assert by_url["https://api.example/v1/health"].headers["authorization"] == "Token tok"
    assert json.loads(by_url["https://hooks.slack.test/ok"].content) == {
        "text": "Agent Studio connection test — you can ignore this."
    }
    assert json.loads(by_url["https://teams.test/hook"].content)["@type"] == "MessageCard"
    assert by_url["https://org.atlassian.test/rest/api/3/myself"].headers["authorization"] == "Basic YkB4LmlvOnQ="
    assert by_url["https://api.github.com/repos/acme/ledger"].headers["user-agent"] == "Agent-Studio"

    last = listed[down]["config"]["lastTest"]
    assert (last["ok"], last["detail"], last["by"]) == (False, "https://down.example responded 503", "Ann")
    assert last["at"].endswith("Z") and len(last["at"]) == 24
    assert activity[0]["action"] == "Tested connection: failed"
    assert activity[0]["detail"] == {"detail": "https://down.example responded 503"}


@needs_db
async def test_model_keys_are_tested_the_way_runs_use_them(ws, seed):
    await ws["setup"]()
    seen: list[httpx.Request] = []

    def outside(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        u = str(req.url)
        body = json.loads(req.content)
        if u == "https://api.anthropic.com/v1/messages":
            if body["model"] == "claude-empty":
                return httpx.Response(200, json={"content": []})
            if req.headers["x-api-key"] == "broke":
                return httpx.Response(400, json={"error": {"message": "Your credit balance is too low"}})
            return httpx.Response(200, json={"content": [{"type": "text", "text": "OK"}]})
        if u == "https://api.openai.com/v1/chat/completions":
            return httpx.Response(401, json={"error": {"message": "Incorrect API key provided"}})
        if u.startswith("https://52.0.0.1/openai/deployments/gpt%204o/chat/completions"):
            return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})
        if u == "http://10.0.0.5:11434/v1/chat/completions":
            return httpx.Response(200, json={"choices": [{"message": {"content": ""}, "finish_reason": "length"}]})
        return httpx.Response(500)

    async with ws["as_"](ws["ann"], outside=outside) as client:
        claude = await _add(
            client, {"name": "C", "kind": "anthropic", "config": {"model": "claude-sonnet-5-5"}, "secret": "k"}
        )
        gpt = await _add(client, {"name": "O", "kind": "openai", "secret": "bad"})
        azure = await _add(
            client,
            {"name": "A", "kind": "azure_openai", "config": {"endpoint": "https://52.0.0.1/", "deployment": "gpt 4o"},
             "secret": "az"},
        )  # fmt: skip
        local = await _add(
            client,
            {
                "name": "Ollama",
                "kind": "openai_compatible",
                "config": {"baseUrl": "http://10.0.0.5:11434/v1/", "model": "llama3.1"},
            },
        )
        results = [await _test(client, cid) for cid in (claude, gpt, azure, local)]
        await seed.sql(
            'update connections set config = \'{"model": "claude-empty"}\' where id = cast(:i as uuid)', i=claude
        )
        empty = await _test(client, claude)
    async with ws["as_"](ws["ann"], outside=outside, allow_private_model_urls=True) as client:
        allowed = await _test(client, local)

    assert results[0] == {"ok": True, "detail": "Anthropic (Claude) answered on claude-sonnet-5-5"}
    assert results[1] == {
        "ok": False,
        "detail": "The workspace's OpenAI key was rejected. An admin can check or replace it under Connections.",
    }
    assert results[2] == {"ok": True, "detail": "Azure OpenAI answered on gpt 4o"}
    # A private address is refused unless the platform allows it.
    assert results[3]["ok"] is False
    assert results[3]["detail"].startswith(
        'The model service address is not allowed: Access to private/internal IPv4 address "10.0.0.5" is blocked.'
    )
    assert results[3]["detail"].endswith("the platform admin can set ALLOW_PRIVATE_MODEL_URLS=true.")
    # An empty reply still proves the key, address and model.
    assert empty == {"ok": True, "detail": "Anthropic (Claude) accepted the key on claude-empty"}
    assert allowed == {"ok": True, "detail": "The service accepted the key on llama3.1"}

    sent = {str(r.url).split("?")[0]: (r, json.loads(r.content)) for r in seen}
    req, body = sent["https://api.anthropic.com/v1/messages"]
    assert req.headers["anthropic-version"] == "2023-06-01" and body["max_tokens"] == 4096
    assert body["system"][0]["text"] == "Reply with the single word OK."
    req, body = sent["https://52.0.0.1/openai/deployments/gpt%204o/chat/completions"]
    assert req.url.params["api-version"] == "2024-10-21" and req.headers["api-key"] == "az"
    assert body["max_completion_tokens"] == 8192 and "model" not in body
    req, body = sent["http://10.0.0.5:11434/v1/chat/completions"]
    assert "authorization" not in req.headers and body["temperature"] == 0.2 and body["max_tokens"] == 4096


async def _fake_redis(password: str | None):
    """PING answers PONG; AUTH checks the password."""

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        while not reader.at_eof():
            head = await reader.readline()
            if not head:
                break
            args = []
            for _ in range(int(head[1:])):
                await reader.readline()
                args.append((await reader.readline()).decode().strip())
            if args[0] == "AUTH":
                writer.write(b"+OK\r\n" if args[1] == password else b"-WRONGPASS invalid username-password pair\r\n")
            elif args[0] == "PING":
                writer.write(b"+PONG\r\n")
            await writer.drain()
        writer.close()

    return await asyncio.start_server(handle, "127.0.0.1", 0)


async def _fake_smtp(user: str, password: str):
    """Greets, offers AUTH PLAIN/LOGIN (no STARTTLS) and accepts one login."""
    import base64

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(b"220 fake ESMTP\r\n")
        while line := (await reader.readline()).decode().strip():
            verb = line.split(" ")[0].upper()
            if verb in ("EHLO", "HELO"):
                writer.write(b"250-fake\r\n250 AUTH PLAIN LOGIN\r\n")
            elif verb == "AUTH":
                given = base64.b64decode(line.split(" ")[2]).split(b"\0")
                ok = given[1:] == [user.encode(), password.encode()]
                writer.write(b"235 ok\r\n" if ok else b"535 5.7.8 Authentication credentials invalid\r\n")
            elif verb == "QUIT":
                writer.write(b"221 bye\r\n")
                await writer.drain()
                break
            else:
                writer.write(b"250 ok\r\n")
            await writer.drain()
        writer.close()

    return await asyncio.start_server(handle, "127.0.0.1", 0)


@needs_db
async def test_database_redis_email_and_s3(ws):
    await ws["setup"]()
    redis = await _fake_redis("pw")
    smtp = await _fake_smtp("bot@x.io", "pw")
    rport, sport = redis.sockets[0].getsockname()[1], smtp.sockets[0].getsockname()[1]

    def outside(req: httpx.Request) -> httpx.Response:
        if str(req.url) == "https://good.s3.amazonaws.com/?max-keys=1":
            assert req.headers["authorization"].startswith("AWS4-HMAC-SHA256 Credential=AK/")
            return httpx.Response(200, text="<ListBucketResult/>")
        return httpx.Response(
            403, text="<Error><Message>The request signature we calculated does not match</Message></Error>"
        )

    dsn = TEST_DATABASE_URL.replace("+asyncpg", "")  # type: ignore[union-attr]
    async with redis, smtp, ws["as_"](ws["ann"], outside=outside) as client:
        local = {"host": "127.0.0.1"}
        mail = {**local, "port": sport, "user": "bot@x.io"}
        bucket = {"region": "us-east-1", "accessKeyId": "AK"}
        cases = {
            "db": {"name": "DB", "kind": "postgres", "secret": dsn},
            "db_bad": {"name": "DB2", "kind": "postgres", "secret": "postgresql://nobody:x@127.0.0.1:1/none"},
            "redis": {"name": "R", "kind": "redis", "config": {**local, "port": rport}, "secret": "pw"},
            "redis_bad": {"name": "R2", "kind": "redis", "config": {**local, "port": rport}, "secret": "no"},
            "mail": {"name": "M", "kind": "smtp", "config": mail, "secret": "pw"},
            "mail_bad": {"name": "M2", "kind": "smtp", "config": mail, "secret": "nope"},
            "s3": {"name": "B", "kind": "s3", "config": {**bucket, "bucket": "good"}, "secret": "sk"},
            "s3_bad": {"name": "B2", "kind": "s3", "config": {**bucket, "bucket": "bad", "region": "eu-west-1"},
                       "secret": "sk"},
        }  # fmt: skip
        results = {k: await _test(client, await _add(client, body)) for k, body in cases.items()}

    assert results["db"]["ok"] is True
    assert results["db"]["detail"].startswith("Connected to agent_studio_v2 · ")
    assert results["db"]["detail"].endswith(" tables visible")
    assert results["db_bad"]["ok"] is False and results["db_bad"]["detail"]
    assert results["redis"] == {"ok": True, "detail": f"Connected to Redis at 127.0.0.1:{rport} (PONG)"}
    assert results["redis_bad"] == {"ok": False, "detail": "WRONGPASS invalid username-password pair"}
    assert results["mail"] == {"ok": True, "detail": "127.0.0.1 accepted the credentials"}
    assert results["mail_bad"] == {"ok": False, "detail": "Invalid login: 535 5.7.8 Authentication credentials invalid"}
    assert results["s3"] == {"ok": True, "detail": 'Bucket "good" accessible (us-east-1)'}
    assert results["s3_bad"] == {"ok": False, "detail": "S3 error: The request signature we calculated does not match"}


@needs_db
async def test_choosing_the_workspace_ai_key(ws, seed):
    await ws["setup"]()

    def outside(req: httpx.Request) -> httpx.Response:
        if str(req.url) == "https://generativelanguage.googleapis.com/v1beta/models":
            return httpx.Response(200 if req.headers["x-goog-api-key"] in ("good", "server-key") else 403)
        if str(req.url) == "https://api.anthropic.com/v1/messages":
            return httpx.Response(529, json={"error": {"message": "Overloaded"}})
        return httpx.Response(500)

    ann = ws["ann"]
    async with ws["as_"](ws["ann"], outside=outside, gemini_api_key="server-key") as client:
        gem = await _add(
            client, {"name": "Gem", "kind": "gemini", "config": {"model": "gemini-2.5-pro"}, "secret": "good"}
        )
        claude = await _add(client, {"name": "Claude", "kind": "anthropic", "secret": "k"})
        first = (await client.get("/api/workspace/ai-key")).json()
        bad = await client.put("/api/workspace/ai-key", json={"value": claude})
        unknown = await client.put("/api/workspace/ai-key", json={"value": "nope"})
        env = await client.put("/api/workspace/ai-key", json={"value": "env"})
        back = await client.put("/api/workspace/ai-key", json={"value": gem})
    async with ws["as_"](ws["bob"], outside=outside) as client:
        member = await client.get("/api/workspace/ai-key")
        member_put = await client.put("/api/workspace/ai-key", json={"value": gem})

    # The first look records the workspace's Gemini connection as its key.
    assert first["value"] == gem and first["broken"] is False
    assert [(o["value"], o["label"], o["model"]) for o in first["options"]] == [
        ("env", "Server Gemini key (GEMINI_API_KEY)", "gemini-2.5-flash"),
        (gem, "Google Gemini · Gem", "gemini-2.5-pro"),
        (claude, "Anthropic (Claude) · Claude", "claude-sonnet-5-5"),
    ]
    # A key that does not work is not saved.
    assert bad.status_code == 400
    why = "Anthropic is unavailable right now. Try again in a few minutes."
    assert bad.json() == {"detail": f"Not saved: the key did not work. {why}", "test": {"ok": False, "detail": why}}
    assert unknown.status_code == 400 and unknown.json()["detail"] == "Choose one of this workspace's model keys."
    assert env.json() == {
        "ok": True, "value": "env", "test": {"ok": True, "detail": "Google Gemini accepted the key on gemini-2.5-flash"}
    }  # fmt: skip
    assert back.json()["test"]["detail"] == "Google Gemini accepted the key on gemini-2.5-pro"
    for r in (member, member_put):
        assert r.status_code == 403
        assert r.json()["detail"] == "Only the workspace owner and admins can see or change the workspace AI key."

    (org,) = await seed.sql("select ai_key from orgs where id = cast(:o as uuid)", o=ann["org"])
    assert org.ai_key == {"provider": "gemini", "connectionId": gem}
    changes = await seed.sql(
        "select detail from audit_events where org_id = cast(:o as uuid) and action = 'Changed workspace AI key'"
        " order by id",
        o=ann["org"],
    )
    assert [c.detail["to"] for c in changes] == ["Server Gemini key (GEMINI_API_KEY)", "Google Gemini · Gem"]
    assert changes[0].detail["from"] == "Google Gemini · Gem"
