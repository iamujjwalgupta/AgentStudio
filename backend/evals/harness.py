"""A seeded test workspace and the app in-process, for recording and replaying eval cases.

The workspace is made fresh for each case in the test database: one owner, a **dummy**
Gemini key (replays never call a provider; record mode on a scripted case answers from the
script), and the case's agent twice, as classic and as its ADK twin. It is removed after.

The app runs in-process (ASGI) with every outbound request answered by `outside`. On a
replay, `refuse_outside` fails any request loudly, so a run that would reach a provider,
or anything else, cannot pass.
"""

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.main import create_app
from app.security.crypto import encrypt
from evals.cases import Case
from tests.conftest import PASSWORD, Seed

Outside = Callable[[httpx.Request], httpx.Response]


@dataclass
class Workspace:
    org: str
    owner: dict[str, Any]
    agents: dict[str, str]  # runtime -> agent id


@asynccontextmanager
async def workspace(engine: AsyncEngine, settings: Settings, case: Case) -> AsyncIterator[Workspace]:
    seed = Seed(engine)
    try:
        owner = await seed.person("Eval", owns=f"Evals {case.key}")
        await seed.sql(
            """insert into connections (org_id, name, kind, config, secret_enc)
               values (cast(:o as uuid), 'Gemini', 'gemini', '{}', :s)""",
            o=owner["org"],
            s=encrypt("dummy-key-never-sent", settings.auth_secret.get_secret_value()),
        )
        agents = {
            "classic": await seed.agent(owner["org"], case.spec["name"], spec=case.spec),
            "adk": await seed.agent(owner["org"], f"{case.spec['name']} (ADK)", spec={**case.spec, "runtime": "adk"}),
        }
        yield Workspace(owner["org"], owner, agents)
    finally:
        await seed.cleanup()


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
        return httpx.Response(200, json=queue.pop(0))

    return outside, sent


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
