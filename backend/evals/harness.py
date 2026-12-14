"""A seeded test workspace and the app in-process, for recording and replaying eval cases.

The workspace is made fresh for each case in the test database: one owner, a **dummy**
Gemini key (replays never call a provider; record mode on a scripted case answers from the
script), the case's skills and files (a suite case), and the case's agent twice, as classic
and as its ADK twin. It is removed after, with the files. A case on the AP ledger also gets
the ledger at its starting state (evals/ledger.py) and a Postgres connection to it, which
the agent's source points at.

The app runs in-process (ASGI) with every outbound request answered by `outside`. On a
replay, `refuse_outside` fails any request loudly, so a run that would reach a provider,
or anything else, cannot pass.
"""

import asyncio
import json
import shutil
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.main import create_app
from app.security.crypto import encrypt
from evals import ledger
from evals.cases import REPO, Case
from tests.conftest import PASSWORD, Seed

Outside = Callable[[httpx.Request], httpx.Response]
MIMES = {
    ".csv": "text/csv",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".md": "text/markdown",
}


@dataclass
class Workspace:
    org: str
    owner: dict[str, Any]
    agents: dict[str, str]  # runtime -> agent id
    ledger_dsn: str | None = None  # a ledger case's ledger, for grading


@asynccontextmanager
async def workspace(engine: AsyncEngine, settings: Settings, case: Case) -> AsyncIterator[Workspace]:
    if case.ledger is None:
        async with _workspace(engine, settings, case, None) as ws:
            yield ws
        return
    async with ledger.ledger(engine.url, case.ledger) as dsn, _workspace(engine, settings, case, dsn) as ws:
        yield ws


@asynccontextmanager
async def _workspace(engine: AsyncEngine, settings: Settings, case: Case, dsn: str | None) -> AsyncIterator[Workspace]:
    seed = Seed(engine)
    org: str | None = None
    try:
        owner = await seed.person("Eval", owns=f"Evals {case.key}")
        org = owner["org"]
        await seed.sql(
            """insert into connections (org_id, name, kind, config, secret_enc)
               values (cast(:o as uuid), 'Gemini', 'gemini', '{}', :s)""",
            o=org,
            s=encrypt("dummy-key-never-sent", settings.auth_secret.get_secret_value()),
        )
        skill_ids = [
            (
                await seed.sql(
                    """insert into skills (org_id, name, label, description, instructions, created_by)
                       values (cast(:o as uuid), :n, :l, :d, :i, cast(:u as uuid)) returning id::text""",
                    o=org,
                    n=k["name"],
                    l=k["label"],
                    d=k["description"],
                    i=k["instructions"],
                    u=owner["id"],
                )  # fmt: skip
            )[0][0]
            for k in case.skills
        ]
        await _upload(seed, settings, owner, case.files)
        spec = {**case.spec, "skills": skill_ids} if case.skills else case.spec
        if dsn:
            [[conn_id]] = await seed.sql(
                """insert into connections (org_id, name, kind, config, secret_enc, created_by)
                   values (cast(:o as uuid), :n, 'postgres', cast(:c as jsonb), :s, cast(:u as uuid))
                   returning id::text""",
                o=org,
                n=ledger.CONNECTION_NAME,
                c=json.dumps({"allowWrites": case.ledger_writes}),
                s=encrypt(dsn, settings.auth_secret.get_secret_value()),
                u=owner["id"],
            )
            spec = {**spec, "sources": [{**s, "connectionId": conn_id} for s in spec.get("sources") or []]}
        agents = {
            "classic": await seed.agent(org, case.key, spec=spec),
            "adk": await seed.agent(org, f"{case.key} (ADK)", spec={**spec, "runtime": "adk"}),
        }
        yield Workspace(org, owner, agents, dsn)
    finally:
        await seed.cleanup()
        if org:
            shutil.rmtree(settings.storage_root / "uploads" / org, ignore_errors=True)


async def _upload(seed: Seed, settings: Settings, owner: dict[str, Any], files: tuple[str, ...]) -> None:
    """The case's files, as the owner's uploads, in the order the case lists them."""
    folder = settings.storage_root / "uploads" / owner["org"]
    folder.mkdir(parents=True, exist_ok=True)
    for rel in files:
        src = REPO / rel
        dest = folder / src.name
        shutil.copyfile(src, dest)
        await seed.sql(
            """insert into documents (org_id, name, mime, path, size_bytes, uploaded_by)
               values (cast(:o as uuid), :n, :m, :p, :s, cast(:u as uuid))""",
            o=owner["org"], n=src.name, m=MIMES.get(src.suffix.lower(), "application/octet-stream"),
            p=str(dest), s=dest.stat().st_size, u=owner["id"],
        )  # fmt: skip


@asynccontextmanager
async def signed_in(settings: Settings, ws: Workspace, outside: Outside) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        await app.state.http.aclose()
        app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(outside), follow_redirects=True)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            r = await client.post("/api/auth/login", json={"email": ws.owner["email"], "password": PASSWORD})
            r.raise_for_status()
            yield client


def scripted(replies: tuple[dict[str, Any], ...]) -> tuple[Outside, list[dict[str, Any]]]:
    """Answers model calls from a case's script, in order; records what was sent."""
    queue = list(replies)
    sent: list[dict[str, Any]] = []

    def outside(req: httpx.Request) -> httpx.Response:
        sent.append(json.loads(req.content) if req.content else {})
        if not queue:
            return httpx.Response(500, json={"error": {"message": "the case's script has run out"}})
        body = queue.pop(0)
        return httpx.Response(int(body.get("_status", 200)), json={k: v for k, v in body.items() if k != "_status"})

    return outside, sent


def replies_of(cassette: dict[str, Any]) -> tuple[dict[str, Any], ...]:
    """A recording's replies as the provider sent them, so a run can be recorded again from
    them (a script): the same parts (thought signatures included) and the same usage."""
    out = []
    for call in cassette["calls"]:
        if call.get("error"):
            e = call["error"]
            out.append({"_status": e.get("status") or 500, "error": {"message": e["message"]}})
            continue
        r = call["reply"]
        parts = r.get("gemini") or [
            {"text": b["text"]}
            if b.get("type") == "text"
            else {"functionCall": {"name": b["name"], "args": b["input"]}}
            for b in r["content"]
            if b.get("type") in ("text", "tool_use")
        ]
        u = r.get("usage") or {}
        out.append(
            {
                "candidates": [{"content": {"role": "model", "parts": parts}}],
                "usageMetadata": {
                    "promptTokenCount": (u.get("input") or 0) + (u.get("cache_read") or 0),
                    "cachedContentTokenCount": u.get("cache_read") or 0,
                    "candidatesTokenCount": u.get("output") or 0,
                },
            }
        )
    return tuple(out)


def refuse_outside() -> tuple[Outside, list[str]]:
    refused: list[str] = []

    def outside(req: httpx.Request) -> httpx.Response:
        refused.append(f"{req.method} {req.url.host}")
        return httpx.Response(599, json={"error": {"message": f"network off: {req.url.host}"}})

    return outside, refused


async def run_case(client: httpx.AsyncClient, agent_id: str, case: Case, limit_seconds: float = 60) -> str:
    """Starts the case's run, decides its approvals as the case says, and waits for it to end."""
    r = await client.post("/api/runs", json={"agentId": agent_id, "values": case.values, "input": case.input})
    r.raise_for_status()
    run_id: str = r.json()["runId"]
    decisions = list(case.decisions)
    loop = asyncio.get_running_loop()
    started = loop.time()
    while True:
        body = (await client.get(f"/api/runs/{run_id}")).json()
        status = body["run"]["status"]
        if status == "awaiting_approval":
            for a in [a for a in body["approvals"] if a["status"] == "pending"]:
                d = decisions.pop(0) if decisions else {"decision": "reject"}
                decision = "approved" if d["decision"] == "approve" else "rejected"
                res = await client.post(
                    f"/api/approvals/{a['id']}", json={"decision": decision, "comment": d.get("note", "")}
                )
                res.raise_for_status()
        elif status != "running":
            return run_id
        if loop.time() - started > limit_seconds:
            raise TimeoutError(f"{case.key}: still {status} after {limit_seconds:.0f}s (run {run_id})")
        await asyncio.sleep(0.05)
