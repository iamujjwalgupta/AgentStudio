"""Swept over the whole platform instead of one example at a time: every route the API has, every
column of every table, everything sent out. A route or a table added later is covered without
being named here; one that has to be left out is named, with the reason."""

import asyncio
import io
import json
import re
import uuid
import zipfile
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.rls_audit import audit_data
from app.db.tenancy import ROWS
from app.domain.spec import empty_spec
from app.llm import step
from app.main import create_app
from app.security import rotate as rotation
from app.security.crypto import decrypt, encrypt, keyring
from tests.conftest import PASSWORD, TEST_DATABASE_URL, make_settings, needs_db
from tests.test_encryption_keys import K1, K2

pytestmark = needs_db
AT = "http://localhost:9000/a2a"
RING = keyring(make_settings().auth_secret.get_secret_value(), K1)

# Not called in the sweeps: they are for no workspace's data, or act on all of them.
LEFT_OUT = {
    "/api/cron": "the scheduler's own door, with its own secret; it works through every workspace",
    "/api/auth/logout": "ends the session the sweep is using",
    "/api/auth/login": "signs in",
    "/api/auth/register": "makes an account",
    "/api/dev/graph-smoke": "not there in production",
}


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(step, "BACKOFF_SECONDS", 0)


def routes() -> list[tuple[str, str]]:
    paths = create_app(make_settings()).openapi()["paths"]
    assert LEFT_OUT.keys() <= paths.keys()
    return [(m.upper(), p) for p, methods in paths.items() for m in methods if p not in LEFT_OUT]


def team(key: Any, strategy: str = "parallel", **more: Any) -> dict[str, Any]:
    worker = {"id": "w", "name": "Rates", "role": "FX", "type": "external", "endpointUrl": AT, "apiKey": key}
    swarm = {"enabled": True, "strategy": strategy, "supervisorRole": "Lead", "workers": [worker]}
    return {
        **empty_spec(),
        "name": "Desk",
        "steps": ["Check."],
        "tools": [{"id": "write_file"}],
        "swarm": swarm,
        **more,
    }


def said(r: httpx.Response) -> bytes:
    """What an answer holds, with a package's files opened."""
    if r.content[:2] != b"PK":
        return r.content
    z = zipfile.ZipFile(io.BytesIO(r.content))
    return b"\n".join(z.read(n) for n in z.namelist())


async def everywhere(engine: Any, words: list[str]) -> list[str]:
    """The tables (whole rows, every column) that hold any of these."""
    found = []
    async with engine.connect() as c:
        tables = await c.execute(
            text(
                "select table_name from information_schema.tables"
                " where table_schema = 'public' and table_type = 'BASE TABLE'"
            )
        )
        for (t,) in tables.all():
            for w in words:
                n = (
                    await c.execute(text(f'select count(*) from "{t}" x where x::text like :w'), {"w": f"%{w}%"})
                ).scalar()
                if n:
                    found.append(f"{t}: {n} ({w[:12]})")
    return found


async def with_key(seed, org: str, kind: str, name: str, secret: str) -> str:
    [(i,)] = await seed.sql(
        "insert into connections (org_id, name, kind, config, secret_enc) values (cast(:o as uuid), :n, :k, '{}', :s)"
        " returning id::text",
        o=org, n=name, k=kind, s=encrypt(secret, RING),
    )  # fmt: skip
    return i


async def with_server(seed, org: str, person: str, name: str, secret: str) -> dict[str, str]:
    """An MCP server somebody is signed in to, one of its tools, and a sign-in not yet finished."""
    server = await with_key(seed, org, "mcp", name, f"{secret}-client")
    state = f"state-{uuid.uuid4().hex}"
    await seed.sql(
        """update connections set config = '{"url": "https://mcp.example.com/mcp", "auth": "oauth"}'
            where id = cast(:c as uuid)""",
        c=server,
    )
    [(row,)] = await seed.sql(
        """insert into mcp_tools (org_id, connection_id, name, tool_id, title, description, input_schema, digest)
           values (cast(:o as uuid), cast(:c as uuid), 't', 'mcp__s__t', :n, :n, '{}', 'd') returning id::text""",
        o=org, c=server, n=name,
    )  # fmt: skip
    await seed.sql(
        """insert into oauth_clients (connection_id, org_id, url, redirect_uri, service, client_id, client_secret_enc,
                                      auth_method)
           values (cast(:c as uuid), cast(:o as uuid), 'https://mcp.example.com/mcp', 'x', '{}', :n, :s, 'none')""",
        o=org, c=server, n=name, s=encrypt(f"{secret}-client", RING),
    )  # fmt: skip
    await seed.sql(
        """insert into oauth_tokens (org_id, connection_id, user_id, access_enc, refresh_enc)
           values (cast(:o as uuid), cast(:c as uuid), cast(:u as uuid), :a, :r)""",
        o=org, c=server, u=person, a=encrypt(f"{secret}-access", RING), r=encrypt(f"{secret}-refresh", RING),
    )  # fmt: skip
    await seed.sql(
        """insert into oauth_states (state_digest, org_id, user_id, connection_id, verifier_enc, expires_at)
           values (encode(sha256(cast(cast(:s as text) as bytea)), 'hex'), cast(:o as uuid), cast(:u as uuid),
                   cast(:c as uuid), :v, now() + interval '10 minutes')""",
        s=state, o=org, u=person, c=server, v=encrypt(f"{secret}-verifier", RING),
    )  # fmt: skip
    return {"connection_id": server, "row_id": row, "state": state}


async def with_identity(seed, org: str, name: str, secret: str) -> None:
    """The workspace's own sign-in, with its client secret."""
    await seed.sql(
        """insert into workspace_identity (org_id, sign_in_name, issuer, client_id, client_secret_enc, enabled)
           values (cast(:o as uuid), :n, 'https://idp.example.com', :n, :s, true)""",
        o=org, n=name, s=encrypt(secret, RING),
    )  # fmt: skip


async def finished(client: httpx.AsyncClient, run_id: str) -> dict[str, Any]:
    for _ in range(400):
        run = (await client.get(f"/api/runs/{run_id}")).json()["run"]
        if run["status"] != "running":
            return run
        await asyncio.sleep(0.05)
    raise AssertionError("the run did not end")


async def test_no_credential_is_in_any_answer_any_table_or_anything_sent_out(client_for, seed):
    n = uuid.uuid4().hex[:10]
    # Agents saved before keys were sealed, a key given today, a database password, and an AI key.
    old, new, db, ai = f"oldkey-{n}", f"newkey-{n}", f"dbpass-{n}", f"aikey-{n}"
    mcp = f"mcpsecret-{n}"  # an MCP server's client secret, and a person's sign-in to it
    pw = f"pass{n}"  # written into an outside agent's address
    sso = f"ssosecret-{n}"  # the workspace's own at its identity provider
    ann, bob = await seed.person("Ann", owns="A"), await seed.person("Bob", owns="B")
    org = ann["org"]
    await with_key(seed, org, "gemini", "Gemini", ai)
    conn = await with_key(seed, org, "postgres", "DB", f"postgresql://u:{db}@h/db")
    server = await with_server(seed, org, ann["id"], "Desk server", mcp)
    await with_identity(seed, org, f"a-{n}", sso)
    agents = {}
    for strategy in ("parallel", "sequential", "router"):
        spec = team(old, strategy)
        agents[strategy] = await seed.agent(org, f"Desk {strategy}", spec=spec)
        await seed.sql(
            "update agent_versions set spec = cast(:s as jsonb) where agent_id = cast(:a as uuid) returning id",
            a=agents[strategy],
            s=json.dumps(spec),
        )
    sent: list[tuple[str, str, bytes]] = []

    def outside(req: httpx.Request) -> httpx.Response:
        sent.append((req.url.host, req.headers.get("authorization") or "", req.url.raw_path + req.content))
        if req.url.host == "localhost":
            return httpx.Response(200, json={"deliverable": "USD/INR 83.2"})
        body = json.loads(req.content)
        declared = [f for t in body.get("tools") or [] for f in t.get("functionDeclarations") or []]
        answered = "functionResponse" in json.dumps(body["contents"])
        part: dict[str, Any] = {"text": "All clean."}
        if declared and not answered:  # the router hands the work to its outside agent
            args = {"worker_name": "Rates", "task_prompt": "What is the rate?"}
            part = {"functionCall": {"name": declared[0]["name"], "args": args}}
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [part]}}]})

    async with client_for(database_url=TEST_DATABASE_URL, encryption_keys=K1, outside=outside) as client:

        async def ask(method: str, path: str, **k: Any) -> httpx.Response:
            r = await client.request(method, path, **k)
            assert r.status_code < 400, (method, path, r.status_code, r.text[:300])
            for w in (old, new, db, ai, pw, mcp, sso):
                assert w.encode() not in said(r), (method, path)
            return r

        await client.post("/api/auth/login", json={"email": ann["email"], "password": PASSWORD})
        ids: dict[str, str] = {"agent_id": agents["parallel"], "connection_id": conn}
        # Each way of working calls the outside agent with its key, and puts it nowhere else.
        for strategy, agent in agents.items():
            sent.clear()
            ids["run_id"] = (await ask("POST", "/api/runs", json={"agentId": agent, "input": "Check."})).json()["runId"]
            run = await finished(client, ids["run_id"])
            assert run["status"] == "completed", (strategy, run["error"])
            called = [a for host, a, _ in sent if host == "localhost"]
            assert called and set(called) == {f"Bearer {old}"}, strategy
            assert not any(w.encode() in body for w in (old, "sealed:") for _, _, body in sent), strategy
            assert not any(old in a for host, a, _ in sent if host != "localhost"), strategy

        # Every way an agent is saved.
        made = (await ask("POST", "/api/agents", json={"spec": team(new)})).json()["agent"]["id"]
        await ask("PATCH", f"/api/agents/{made}", json={"spec": team(new)})
        await ask("POST", f"/api/agents/{made}/swarm", json={"swarm": team(new)["swarm"]})
        await ask("POST", "/api/sandbox/promote", json={"spec": team(new), "name": "From the Sandbox"})
        await ask("POST", f"/api/agents/{made}/publish", json={})
        await ask("POST", f"/api/agents/{agents['router']}/publish", json={})
        # An evaluation, a conversation and an offer.
        case = await ask("POST", f"/api/agents/{ids['agent_id']}/evals/cases", json={"name": "C", "message": "Check."})
        ids["case_id"] = (case.json().get("case") or case.json())["id"]
        await seed.sql(  # so that the two sides differ
            "update agents set draft_spec = jsonb_set(draft_spec, '{purpose}', '\"Newer\"') where id = cast(:a as uuid)"
            " returning id",
            a=ids["agent_id"],
        )
        body = {"mode": "live", "variants": [{"version": 1}, {"version": None}], "maxUsd": 1}
        batch = (await ask("POST", f"/api/agents/{ids['agent_id']}/evals/run", json=body)).json()
        ids["batch_id"] = batch.get("batchId") or batch["id"]
        for _ in range(400):
            got = (await ask("GET", f"/api/agents/{ids['agent_id']}/evals/batches/{ids['batch_id']}")).json()
            if got["status"] != "running":
                break
            await asyncio.sleep(0.05)
        await ask("POST", "/api/shares", json={"agentId": agents["sequential"], "email": bob["email"]})
        await seed.share(org, bob["id"], bob["org"])  # and one from before keys were left out
        await seed.sql(
            "update agent_shares set spec = cast(:s as jsonb) where from_org_id = cast(:o as uuid) and agent_id is null"
            " returning id",
            o=org,
            s=json.dumps(team(old)),
        )

        async def every_get(ids: dict[str, str]) -> set[str]:
            answered = set()
            for method, path in routes():
                if method != "GET" or path.startswith("/api/apps/"):
                    continue  # an app's page comes from that app's own address
                at = path.format_map(_Ids(ids))
                r = await client.get(at, params={"agentId": ids["agent_id"], "format": "zip"}, timeout=20)
                for w in (old, new, db, ai, pw, mcp, sso):
                    assert w.encode() not in said(r), path
                assert r.status_code < 500, (path, r.text[:300])
                if r.is_success:
                    answered.add(path)
            return answered

        answered = await every_get(ids)
        await every_get({**ids, "agent_id": made})
        assert "/api/connections/{connection_id}/mcp" in await every_get({**ids, **server})

        # An older agent with a password in the address: never shown, and saving what was shown keeps it.
        spec = team(None)
        spec["swarm"]["workers"][0]["endpointUrl"] = f"http://u:{pw}@localhost:9000/a2a"
        older = await seed.agent(org, "Desk with a password", spec=spec)
        await seed.sql(
            "update agent_versions set spec = cast(:s as jsonb) where agent_id = cast(:a as uuid) returning id",
            a=older,
            s=json.dumps(spec),
        )
        shown = (await ask("GET", f"/api/agents/{older}")).json()["agent"]["draft_spec"]
        await ask("PATCH", f"/api/agents/{older}", json={"spec": shown})
        swarm = (await ask("GET", f"/api/agents/{older}/swarm")).json()["swarm"]
        await ask("POST", f"/api/agents/{older}/swarm", json={"swarm": swarm})
        await ask("POST", f"/api/agents/{older}/publish", json={})
        sent.clear()
        run_id = (await ask("POST", "/api/runs", json={"agentId": older, "input": "Check."})).json()["runId"]
        run = await finished(client, run_id)
        signed_in = {a for host, a, _ in sent if host == "localhost"}
        assert run["status"] == "completed" and signed_in == {httpx.BasicAuth("u", pw)._auth_header}
        assert not any(pw.encode() in body for _, _, body in sent)
        of_older = await every_get({**ids, "agent_id": older, "run_id": run_id})
        assert {"/api/runs/{run_id}", "/api/agents/{agent_id}/page", "/api/agents/{agent_id}/export"} <= of_older
        await ask("POST", "/api/shares", json={"agentId": older, "email": bob["email"]})
        # The ones that matter most did answer: this did not pass because everything was refused.
        agent_paths = ("", "/page", "/swarm", "/run-form", "/export", "/evals", "/chat", "/summary")
        assert {f"/api/agents/{{agent_id}}{p}" for p in agent_paths} <= answered
        assert {"/api/runs/{run_id}", "/api/connections", "/api/connections/{connection_id}", "/api/shares"} <= answered
        assert "/api/agents/{agent_id}/evals/batches/{batch_id}" in answered and "/api/audit" in answered
        assert {"/api/workspace/identity", "/api/account/sessions"} <= answered

        # The person the agents are offered to, before and after accepting.
        await client.post("/api/auth/login", json={"email": bob["email"], "password": PASSWORD})
        for s in (await ask("GET", "/api/shares")).json()["incoming"]:
            copy = (await ask("POST", f"/api/shares/{s['id']}", json={"action": "accept"})).json()["agentId"]
            page = await ask("GET", f"/api/agents/{copy}/page")
            assert "Rates" in page.text and "apiKey" not in page.text

    # In the database: today's key nowhere, the older one only where it was put before.
    assert await everywhere(seed.engine, [new, db, ai, mcp, sso]) == []
    left = {x.split(":")[0] for x in await everywhere(seed.engine, [old])}
    assert left <= {"agents", "agent_versions", "agent_shares"}

    # Rotation to a new encryption key clears those too, and the agents still work with it alone.
    ring = keyring(make_settings().auth_secret.get_secret_value(), f"{K2},{K1}")
    report = await rotation.rotate(
        async_sessionmaker(seed.engine, expire_on_commit=False), ring, apply=True, org_id=org
    )
    assert report.done and len(report.given_away) == 1, report.lines(ring)
    assert await everywhere(seed.engine, [old, new, db, ai, mcp, sso]) == []
    [(sealed,)] = await seed.sql(
        "select client_secret_enc from workspace_identity where org_id = cast(:o as uuid)", o=org
    )
    assert decrypt(sealed, keyring(make_settings().auth_secret.get_secret_value(), K2)) == sso
    async with client_for(database_url=TEST_DATABASE_URL, encryption_keys=K2, outside=outside) as client:
        await client.post("/api/auth/login", json={"email": ann["email"], "password": PASSWORD})
        for agent, key in ((agents["parallel"], old), (agents["router"], old), (made, new)):
            sent.clear()
            r = await client.post("/api/runs", json={"agentId": agent, "input": "Check."})
            run = await finished(client, r.json()["runId"])
            assert run["status"] == "completed", run["error"]
            assert {a for host, a, _ in sent if host == "localhost"} == {f"Bearer {key}"}


class _Ids(dict):
    def __missing__(self, key: str) -> str:
        return "json" if key == "fmt" else str(uuid.uuid4())


async def _rows_of(engine: Any, org: str) -> dict[str, Any]:
    """Every row of a workspace, by the rule that says whose it is (app/db/tenancy.py)."""
    out = {}
    async with engine.connect() as c:
        await c.execute(text("select set_config('app.org_id', :o, true)"), {"o": org})
        for t, rule in ROWS.items():
            out[t] = sorted(r[0] for r in (await c.execute(text(f"select x::text from {t} x where {rule}"))).all())
    return out


async def test_another_workspace_reaches_nothing_through_any_route(client_for, seed):
    n = uuid.uuid4().hex[:10]
    mark, key = f"annsown{n}", f"key-{n}"
    ann, bob = await seed.person("Ann", owns=f"A {mark}"), await seed.person("Bob", owns="B")
    cat = await seed.person("Cat", owns="C")
    org = ann["org"]
    conn = await with_key(seed, org, "postgres", f"DB {mark}", f"postgresql://u:{key}@h/db")
    server = await with_server(seed, org, ann["id"], f"Server {mark}", key)
    agent = await seed.agent(org, f"Desk {mark}", spec=team(key, purpose=mark))
    run = await seed.run(org, agent)
    await seed.sql(
        "update runs set input = :m, output = :m, spec = cast(:s as jsonb) where id = cast(:r as uuid) returning id",
        m=mark, r=run, s=json.dumps(team(key)),
    )  # fmt: skip
    waiting = await seed.run(org, agent, status="awaiting_approval")
    await seed.approval(org, waiting)
    await seed.share(org, cat["id"], cat["org"])
    await seed.download_request(org, ann)

    async def one(sql: str, **p: Any) -> str:
        return (await seed.sql(sql + " returning id::text", o=org, **p))[0][0]

    await with_identity(seed, org, f"x{mark}", key)
    ids = {
        "org_id": org,
        "user_id": ann["id"],
        "session_id": (
            await seed.sql(
                """insert into auth_sessions (id, user_id, method, everywhere, expires_at, user_agent)
                   values (gen_random_uuid(), cast(:u as uuid), 'password', true, now() + interval '1 day', :m)
                   returning id::text""",
                u=ann["id"],
                m=mark,
            )
        )[0][0],
        "link_id": await one(
            "insert into sso_identities (org_id, issuer, subject, user_id, email)"
            " values (cast(:o as uuid), 'https://idp.example.com', :m, cast(:u as uuid), :m)",
            m=mark,
            u=ann["id"],
        ),
        "token_id": await one(
            "insert into scim_tokens (org_id, name, prefix, token_hash) values (cast(:o as uuid), :m, 'x', :m)", m=mark
        ),
        "scim_id": await one(
            "insert into scim_users (org_id, user_id, user_name, email)"
            " values (cast(:o as uuid), cast(:u as uuid), :m, :m)",
            m=mark,
            u=ann["id"],
        ),
        "group_id": await one("insert into scim_groups (org_id, display_name) values (cast(:o as uuid), :m)", m=mark),
        "agent_id": agent,
        "run_id": run,
        "connection_id": conn,
        "member_id": ann["id"],
        "skill_id": await seed.skill(org, f"Skill {mark}"),
        "approval_id": (await seed.sql("select id::text from approvals where org_id = cast(:o as uuid)", o=org))[0][0],
        "share_id": (await seed.sql("select id::text from agent_shares where from_org_id = cast(:o as uuid)", o=org))[
            0
        ][0],
        "request_id": (
            await seed.sql("select id::text from skill_download_requests where org_id = cast(:o as uuid)", o=org)
        )[0][0],
        "invitation_id": await one(
            "insert into invitations (org_id, email, role, token, expires_at)"
            " values (cast(:o as uuid), :e, 'builder', :t, now() + interval '1 day')",
            e=f"{mark}@example.com",
            t=n,
        ),
        "deliverable_id": await one(
            "insert into deliverables (org_id, run_id, spec)"
            " values (cast(:o as uuid), cast(:r as uuid), cast(:s as jsonb))",
            r=run,
            s=json.dumps({"title": mark}),
        ),
        "document_id": await one(
            "insert into documents (org_id, name, mime, path) values (cast(:o as uuid), :m, 'text/csv', 'nowhere')",
            m=mark,
        ),
        "chat_id": await one(
            "insert into chats (org_id, agent_id, user_id, title) values (cast(:o as uuid), cast(:a as uuid),"
            " cast(:u as uuid), :m)",
            a=agent,
            u=ann["id"],
            m=mark,
        ),
        "case_id": await one(
            "insert into eval_cases (org_id, agent_id, name, message)"
            " values (cast(:o as uuid), cast(:a as uuid), :m, :m)",
            a=agent,
            m=mark,
        ),
        "batch_id": await one(
            "insert into eval_batches (org_id, agent_id, mode, status, variants, max_usd) values (cast(:o as uuid),"
            " cast(:a as uuid), 'live', 'passed', '[]', 1)",
            a=agent,
        ),
        "key_id": await one(
            "insert into api_keys (org_id, name, prefix, key_hash) values (cast(:o as uuid), :m, 'x', :m)", m=mark
        ),
        "app_id": await one(
            "insert into apps (org_id, name, url) values (cast(:o as uuid), :m, 'https://example.com')", m=mark
        ),
    }
    support = await one(
        "insert into support_access (org_id, reason, requested_by, requested_by_name)"
        " values (cast(:o as uuid), :m, cast(:u as uuid), 'Bob')",
        m=mark,
        u=bob["id"],
    )
    engine = seed.engine
    before, crossing = await _rows_of(engine, org), set(await audit_data(engine))
    # Everything a request might name, in every spelling the API reads.
    spec = team("mine", sources=[{"connectionId": conn, "tables": []}], skills=[ids["skill_id"]])
    spec["swarm"]["workers"].append({"id": "a", "name": "Theirs", "type": "internal", "agentId": agent})
    body = {
        "orgId": org,
        "org_id": org,
        "agentId": agent,
        "agent_id": agent,
        "agentIds": [agent],
        "runId": run,
        "chatId": ids["chat_id"],
        "connectionId": conn,
        "skillId": ids["skill_id"],
        "caseIds": [ids["case_id"]],
        "id": ids["app_id"],
        "ids": [ids["app_id"]],
        "order": [ids["app_id"]],
        "documentIds": [ids["document_id"]],
        "spec": spec,
        "swarm": spec["swarm"],
        "email": cat["email"],
        "name": "Taken",
        "label": "Taken",
        "role": "admin",
        "kind": "postgres",
        "config": {},
        "secret": "postgresql://u:p@h/db",
        "url": "https://example.com",
        "mode": "live",
        "message": "hi",
        "input": "hi",
        "maxUsd": 1,
        "note": "x",
        "reason": "x",
        "instructions": "x",
        "description": "x",
        "decision": "approve",
        "status": "approved",
        "effect": "write",
        "digest": "d",
        "token": n,
    }
    tried = 0

    asked: list[str] = []

    def outside(req: httpx.Request) -> httpx.Response:
        asked.append(f"{req.url} {dict(req.headers)} {req.content.decode(errors='replace')}")
        if "generativelanguage" not in req.url.host:
            return httpx.Response(500)
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "Done."}]}}]})

    async with client_for(database_url=TEST_DATABASE_URL, encryption_keys=K1, outside=outside) as client:
        await client.post("/api/auth/login", json={"email": bob["email"], "password": PASSWORD})
        r = await client.post("/api/api-keys", json={"name": "Bob's"})
        made = r.json()
        bobs = next(v for v in _strings(made) if v.startswith("ask_") or len(v) > 30)
        for method, path in routes():
            theirs = server if path.startswith("/api/connections/") and ("/mcp" in path or "/oauth" in path) else {}
            if "/support-access/" in path:
                theirs = {"request_id": support}
            at = path.format_map(_Ids({**ids, **theirs, "fmt": "json"}))
            actions = ("accept", "approve", "delete") if method in ("POST", "PUT", "PATCH") else ("",)
            for action in actions:
                k: dict[str, Any] = {"params": {"agentId": agent, "orgId": org, "runId": run, "format": "zip"}}
                k["params"] |= {"state": server["state"], "code": "x"}
                if action:
                    k["json"] = {**body, "action": action}
                r = await client.request(method, at, timeout=20, **k)
                tried += 1
                assert mark.encode() not in said(r) and key.encode() not in said(r), (method, path, r.text[:300])
                # An app's id is the workspace's own: naming one that is not there makes his own app.
                own = path == "/api/apps/{app_id}" and method in ("PUT", "DELETE")
                if "{" in path and not own:
                    assert r.status_code >= 400, (method, path, r.status_code, r.text[:300])
                if path == "/api/workspace" and method == "POST":
                    # {"action": "accept", "orgId": theirs}: refused, still looking at his own.
                    assert (await client.get("/api/me")).json()["org_id"] != org
        # He can write their ids into an agent of his own. Running it reaches nothing of theirs.
        await with_key(seed, bob["org"], "gemini", "Bob's Gemini", "bobs-model-key")
        for strategy in ("parallel", "sequential", "router"):
            named = {**spec, "swarm": {**spec["swarm"], "strategy": strategy, "workers": spec["swarm"]["workers"][1:]}}
            his = (await client.post("/api/agents", json={"spec": named})).json()["agent"]["id"]
            for at in ("", "/page", "/run-form", "/export"):
                assert mark.encode() not in said(await client.get(f"/api/agents/{his}{at}", params={"format": "zip"}))
            r = await client.post("/api/runs", json={"agentId": his, "input": "Read their data."})
            done = await finished(client, r.json()["runId"])
            assert mark not in json.dumps(done) and key not in json.dumps(done), strategy
        assert any("Read their data." in a for a in asked)
        assert not any(mark in a or key in a for a in asked)
        for headers in ({"authorization": f"Bearer {bobs}"}, {"x-api-key": bobs}):
            client.cookies.clear()
            for method, at in (("POST", f"/api/v1/agents/{agent}/invoke"), ("GET", f"/api/v1/runs/{run}")):
                r = await client.request(method, at, headers=headers, **({"json": body} if method == "POST" else {}))
                assert r.status_code in (401, 403, 404) and mark not in r.text, (at, r.status_code, r.text[:200])
        await asyncio.sleep(0.5)
    assert tried > 100
    assert await _rows_of(engine, org) == before
    # Nothing of his points at theirs but the ids he wrote into his agents, which found nothing.
    for problem in set(await audit_data(engine)) - crossing:
        assert re.search(r"agents using another workspace's (connection|skill)", problem), problem


def _strings(v: Any) -> list[str]:
    if isinstance(v, dict):
        return [s for x in v.values() for s in _strings(x)]
    return [v] if isinstance(v, str) else []
