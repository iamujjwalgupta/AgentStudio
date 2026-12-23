"""The ADK runtime switch (ADK_RUNTIME_ENABLED; docs/adr/evidence/phase-1a-plan.md, WS3).

Off by default: an agent version that asks for ADK is refused at publish, and a run of one
(a draft test run needs no publish) fails with the reason instead of running on ADK. On, the
run goes to the ADK runtime, as before. The ADK runtime itself is stood in for here, so these
checks hold with or without google-adk installed."""

import json
import sys
import types
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.engine import orchestrator
from app.engine.context import Deps
from app.engine.runtime_choice import ADK_OFF, runtime_of, runtime_problem
from tests.conftest import PASSWORD, make_settings, needs_db

SPEC = {
    "name": "Payment checker",
    "archetype": "analyst",
    "purpose": "Check runs.",
    "steps": ["Read the run."],
    "tools": [{"id": "sql_query", "gate": "auto"}],
    "trigger": {"type": "manual"},
}


def test_the_runtime_a_spec_asks_for():
    assert [runtime_of(s) for s in ({}, {"runtime": None}, {"runtime": ""}, {"runtime": "classic"}, None)] == [
        "classic"
    ] * 5
    assert runtime_of({"runtime": "adk"}) == "adk"
    assert runtime_problem({}, False) is None and runtime_problem({"runtime": "classic"}, False) is None
    assert runtime_problem({"runtime": "adk"}, False) == ADK_OFF
    assert runtime_problem({"runtime": "adk"}, True) is None
    assert runtime_problem({"runtime": "langgraph"}, True) == (
        'The runtime "langgraph" does not exist. Use "classic", or leave it out.'
    )


def test_off_unless_switched_on():
    assert make_settings().adk_runtime_enabled is False
    assert make_settings(adk_runtime_enabled=True).adk_runtime_enabled is True


@pytest.fixture
def fake_adk(monkeypatch):
    """Stands in for app.adk.runtime, recording what it was asked to run."""
    calls: list[tuple[str, str]] = []
    owners: list[str | None] = []

    async def execute(deps: Any, run: dict[str, Any], user: dict[str, Any], owner: str | None = None) -> None:
        calls.append(("execute", run["id"]))
        owners.append(owner)

    async def resume(deps: Any, run: dict[str, Any], user: dict[str, Any], owner: str | None = None) -> None:
        calls.append(("resume", run["id"]))
        owners.append(owner)

    module = types.ModuleType("app.adk.runtime")
    module.execute = execute  # type: ignore[attr-defined]
    module.resume = resume  # type: ignore[attr-defined]
    module.owners = owners  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "app.adk.runtime", module)
    return calls


async def _run(seed: Any, status: str, spec: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    ann = await seed.person("Ann", owns="Acme")
    agent = await seed.agent(ann["org"], "Payment checker", spec=spec)
    [(run,)] = await seed.sql(
        "insert into runs (org_id, agent_id, spec, status, input, started_by)"
        " values (cast(:o as uuid), cast(:a as uuid), cast(:s as jsonb), :st, 'Go', cast(:u as uuid))"
        " returning id::text",
        o=ann["org"],
        a=agent,
        s=json.dumps(spec),
        st=status,
        u=ann["id"],
    )
    return run, {"id": ann["id"], "name": "Ann", "org": ann["org"]}


def _deps(seed: Any, enabled: bool) -> Deps:
    return Deps(
        async_sessionmaker(seed.engine, expire_on_commit=False),
        httpx.AsyncClient(),
        make_settings(adk_runtime_enabled=enabled),
    )


@needs_db
async def test_switched_off_an_adk_run_fails_with_the_reason(seed, fake_adk):
    run, user = await _run(seed, "running", {**SPEC, "runtime": "adk"})
    await orchestrator.advance(_deps(seed, False), run, user)
    [(status, error)] = await seed.sql("select status, error from runs where id = cast(:r as uuid)", r=run)
    assert (status, error) == ("failed", ADK_OFF)
    assert fake_adk == []
    trail = await seed.sql(
        "select action, detail from audit_events where entity_id = :r order by at",
        r=run,
    )
    assert ("Refused run on a disabled runtime", {"runtime": "adk"}) in trail


@needs_db
async def test_switched_off_a_paused_adk_run_does_not_resume(seed, fake_adk):
    run, user = await _run(seed, "awaiting_approval", {**SPEC, "runtime": "adk"})
    await orchestrator.resume_after_approvals(_deps(seed, False), run, user)
    [(status, error)] = await seed.sql("select status, error from runs where id = cast(:r as uuid)", r=run)
    assert (status, error) == ("failed", ADK_OFF)
    assert fake_adk == []


@needs_db
async def test_switched_on_an_adk_run_goes_to_the_adk_runtime(seed, fake_adk):
    run, user = await _run(seed, "running", {**SPEC, "runtime": "adk"})
    await orchestrator.advance(_deps(seed, True), run, user)
    paused, _ = await _run(seed, "awaiting_approval", {**SPEC, "runtime": "adk"})
    await orchestrator.resume_after_approvals(_deps(seed, True), paused, user)
    assert fake_adk == [("execute", run), ("resume", paused)]
    # Each is handed the claim it runs under: the lease owner the orchestrator wrote.
    owners = sys.modules["app.adk.runtime"].owners  # type: ignore[attr-defined]
    for run_id, owner in zip((run, paused), owners, strict=True):
        assert owner
        [(held,)] = await seed.sql("select lease_owner::text from runs where id = cast(:r as uuid)", r=run_id)
        assert held == owner


@needs_db
async def test_an_unknown_runtime_is_refused_even_when_adk_is_on(seed, fake_adk):
    run, user = await _run(seed, "running", {**SPEC, "runtime": "langgraph"})
    await orchestrator.advance(_deps(seed, True), run, user)
    [(status, error)] = await seed.sql("select status, error from runs where id = cast(:r as uuid)", r=run)
    assert status == "failed" and '"langgraph" does not exist' in error
    assert fake_adk == []


@needs_db
async def test_publishing_an_adk_version_needs_the_switch(api, seed):
    ann = await seed.person("Ann", owns="Acme")
    agent = await seed.agent(ann["org"], "Payment checker", status="draft", spec={**SPEC, "runtime": "adk"})
    for enabled in (False, True):
        async with api(adk_runtime_enabled=enabled) as client:
            await client.post("/api/auth/login", json={"email": ann["email"], "password": PASSWORD})
            r = await client.post(f"/api/agents/{agent}/publish", json={})
        # The workspace has no model key, so publishing fails either way; the runtime is
        # named first only while ADK is off.
        assert r.status_code == 400
        assert r.json()["error"].startswith(ADK_OFF) is (not enabled)


# --- choosing the runtime in the builder (workstream B) -----------------------------------------


def test_a_draft_may_name_adk_only_where_it_is_enabled_unless_it_already_did():
    from app.engine.runtime_choice import ADK_NOT_HERE, switch_problem

    adk, classic = {"runtime": "adk"}, {}
    assert switch_problem(classic, adk, False) is None, "back to classic, always"
    assert switch_problem(adk, classic, True) is None
    assert switch_problem(adk, classic, False) == ADK_NOT_HERE
    assert switch_problem(adk, None, False) == ADK_NOT_HERE  # a new agent
    assert switch_problem(adk, adk, False) is None, "an ADK draft can still be edited"
    assert switch_problem({"runtime": "langgraph"}, classic, True) == (
        'The runtime "langgraph" does not exist. Use "classic", or leave it out.'
    )


async def _signed_in(client: httpx.AsyncClient, person: dict) -> None:
    r = await client.post("/api/auth/login", json={"email": person["email"], "password": PASSWORD})
    assert r.status_code == 200


@needs_db
async def test_the_builder_saves_a_runtime_switch_only_where_adk_is_enabled(api, seed):
    from app.engine.runtime_choice import ADK_NOT_HERE

    ann = await seed.person("Ann", owns="Acme")
    agent = await seed.agent(ann["org"], "Payment checker", spec=SPEC)
    async with api(adk_runtime_enabled=False) as client:
        await _signed_in(client, ann)
        page = (await client.get(f"/api/agents/{agent}/page")).json()
        assert page["adkEnabled"] is False
        r = await client.patch(f"/api/agents/{agent}", json={"spec": {**SPEC, "runtime": "adk"}})
        assert r.status_code == 400 and r.json()["error"] == ADK_NOT_HERE
        r = await client.post("/api/agents", json={"spec": {**SPEC, "runtime": "adk"}})
        assert r.status_code == 400 and r.json()["error"] == ADK_NOT_HERE
    async with api(adk_runtime_enabled=True) as client:
        await _signed_in(client, ann)
        assert (await client.get(f"/api/agents/{agent}/page")).json()["adkEnabled"] is True
        assert (await client.get("/api/agents/start")).json()["ctx"]["adkEnabled"] is True
        r = await client.patch(f"/api/agents/{agent}", json={"spec": {**SPEC, "runtime": "adk"}})
        assert r.status_code == 200
        # What publishing would change names the switch, for the reviewer.
        diff = (await client.get(f"/api/agents/{agent}/diff")).json()
        assert {"section": "Identity", "label": "Runtime", "before": "Classic", "after": "ADK"} in [
            {k: c[k] for k in ("section", "label", "before", "after")} for c in diff["changes"]
        ]
    # The published version is untouched by the draft: it still runs on classic.
    [(published,)] = await seed.sql(
        "select spec from agent_versions where agent_id = cast(:a as uuid) and version = 1", a=agent
    )
    assert runtime_of(published) == "classic"
    async with api(adk_runtime_enabled=False) as client:
        await _signed_in(client, ann)
        # ADK switched off since: the ADK draft can still be edited, and switched back.
        r = await client.patch(f"/api/agents/{agent}", json={"spec": {**SPEC, "runtime": "adk", "purpose": "x"}})
        assert r.status_code == 200
        r = await client.patch(f"/api/agents/{agent}", json={"spec": {**SPEC, "runtime": "classic"}})
        assert r.status_code == 200


@needs_db
async def test_switching_the_runtime_does_not_let_a_builder_publish(api, seed):
    ann = await seed.person("Ann", owns="Acme")
    bob = await seed.person("Bob")
    await seed.join(bob["id"], ann["org"], "builder")
    await seed.sql(
        "update users set active_org_id = cast(:o as uuid) where id = cast(:u as uuid)", o=ann["org"], u=bob["id"]
    )
    agent = await seed.agent(ann["org"], "Payment checker", spec=SPEC)
    async with api(adk_runtime_enabled=True) as client:
        await _signed_in(client, bob)
        r = await client.patch(f"/api/agents/{agent}", json={"spec": {**SPEC, "runtime": "adk"}})
        assert r.status_code == 200, "a builder may draft it"
        r = await client.post(f"/api/agents/{agent}/publish", json={})
        assert r.status_code == 403, "publishing it is still the owner's and the admins'"
    [(n,)] = await seed.sql("select count(*) from agent_versions where agent_id = cast(:a as uuid)", a=agent)
    assert n == 1
