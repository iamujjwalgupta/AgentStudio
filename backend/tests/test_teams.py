"""Teams of agents working in parallel (the other ways of working, and delegation, are
compared with the Next.js engine by the parity runs; parallel workers answer in no
fixed order, so it is checked here): every worker at once, an outside agent among
them, then one result written from all of theirs. And an outside agent's address:
this machine is allowed only while developing."""

import asyncio
import json
from typing import Any

import httpx
import pytest

from app.engine.context import Deps
from app.engine.swarm import dispatch_a2a, task_envelope
from app.llm import step
from app.security.crypto import encrypt
from app.security.ssrf import UnsafeUrl
from tests.conftest import PASSWORD, make_settings, needs_db

WORKER_SPEC: dict[str, Any] = {
    "name": "Checker",
    "steps": ["Check."],
    "sources": [],
    "tools": [],
    "inputs": [],
    "output": {"format": "markdown", "instructions": ""},
    "guardrails": {"maxSteps": 4},
}


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(step, "BACKOFF_SECONDS", 0)


@needs_db
async def test_a_team_working_in_parallel(api, seed, monkeypatch):
    ann = await seed.person("Ann")
    await seed.sql(
        """insert into connections (org_id, name, kind, config, secret_enc)
           values (cast(:o as uuid), 'Gemini', 'gemini', '{}', :s)""",
        o=ann["org"],
        s=encrypt("gk", make_settings().auth_secret.get_secret_value()),
    )
    checker = await seed.agent(ann["org"], "Checker", spec=WORKER_SPEC)
    lead_spec = {
        **WORKER_SPEC,
        "name": "Lead",
        "swarm": {
            "enabled": True,
            "strategy": "parallel",
            "workers": [
                {"agentId": checker, "name": "Vendors", "role": "Checks vendors"},
                {"name": "Rates", "role": "FX", "type": "external", "endpointUrl": "https://example.com/a2a"},
                {"name": "Ghost", "role": "Nothing"},
            ],
        },
    }
    lead = await seed.agent(ann["org"], "Lead", spec=lead_spec)
    sent: list[dict] = []

    def outside(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        sent.append({"url": str(req.url), "headers": dict(req.headers), "body": body})
        if "example.com" in str(req.url):
            return httpx.Response(200, json={"deliverable": "USD/INR 83.2", "metadata": {"source": "rbi"}})
        prompt = body["contents"][-1]["parts"][0]["text"]
        text = "Consolidated: all clean." if "SPECIALIST FINDINGS" in prompt else "Vendors clean."
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": text}]}}]})

    async def public(_url: str) -> None:
        return None

    # example.com stands for any public address; nothing leaves the machine.
    monkeypatch.setattr("app.engine.swarm.assert_safe_url", public)
    monkeypatch.setattr("app.tools.actions_outbound.assert_safe_url", public)
    async with api(outside=outside) as client:
        await client.post("/api/auth/login", json={"email": ann["email"], "password": PASSWORD})
        run_id = (await client.post("/api/runs", json={"agentId": lead, "input": "Check the run."})).json()["runId"]
        for _ in range(300):
            body = (await client.get(f"/api/runs/{run_id}")).json()
            if body["run"]["status"] != "running":
                break
            await asyncio.sleep(0.05)

    assert body["run"]["status"] == "completed" and body["run"]["output"] == "Consolidated: all clean."
    steps = body["steps"]
    assert steps[0]["title"] == "Parallel Swarm Dispatched: 3 Workers"
    workers = {s["title"]: s for s in steps[1:4]}
    assert set(workers) == {"Vendors (Specialist)", "Rates (External A2A)", "Ghost (Specialist)"}
    assert workers["Rates (External A2A)"]["output"]["deliverable"] == "USD/INR 83.2"
    assert workers["Ghost (Specialist)"]["status"] == "error"
    assert steps[4]["title"] == "Consolidated Swarm Deliverable (Lead)"
    [child] = body["childRuns"]
    assert child["agent_name"] == "Checker" and child["output"] == "Vendors clean."
    # One result written from all of theirs, in the order the workers are listed.
    synthesis = next(s for s in sent if "SPECIALIST FINDINGS" in json.dumps(s["body"]))
    prompt = synthesis["body"]["contents"][-1]["parts"][0]["text"]
    # The outside agent's answer is marked as data; the workspace's own agent's is as it was.
    rates = prompt.index('Rates (FX)\n<untrusted-data source="agent Rates"')
    assert prompt.index("Vendors (Checks vendors)\nVendors clean.") < rates < prompt.index("\nUSD/INR 83.2\n")
    assert 'Ghost (Nothing)\n[Failed/Incomplete: Worker "Ghost" is missing a valid agentId' in prompt
    a2a = next(s for s in sent if "example.com" in s["url"])
    assert a2a["headers"]["x-a2a-performative"] == "REQUEST" and a2a["body"]["payload"]["goal"].startswith(
        'You are specialist "Rates" (FX).'
    )


async def test_an_outside_agent_on_this_machine_only_while_developing():
    envelope = task_envelope({"id": "s", "name": "Lead"}, {"id": "w", "name": "W"}, "Go", "conv", 1000)

    def answer(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"deliverable": "local ok"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as http:
        local = Deps(None, http, make_settings(env="local"))  # type: ignore[arg-type]
        got = await dispatch_a2a(local, "http://localhost:9000/a2a", envelope)
        assert got["status"] == "completed" and got["deliverable"] == "local ok"
        servers = Deps(None, http, make_settings(env="production"))  # type: ignore[arg-type]
        with pytest.raises(UnsafeUrl):
            await dispatch_a2a(servers, "http://localhost:9000/a2a", envelope)
        with pytest.raises(RuntimeError, match='Forbidden protocol "ftp:"'):
            await dispatch_a2a(local, "ftp://example.com/a2a", envelope)
