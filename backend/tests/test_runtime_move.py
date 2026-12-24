"""ADK as what new agents start on, moving the agents that exist to it, moving them back, and Classic
as the fallback while ADK is switched off (app/repositories/runtime_move.py, runtime_choice.py)."""

import asyncio
import json
from typing import Any

import httpx
import pytest

from app import runtime_move as command
from app.engine import orchestrator
from app.engine.runtime_choice import (
    ADK_NOT_HERE,
    ADK_OFF,
    classic_problem,
    fallen_back,
    runtime_of,
    started,
    starting_runtime,
)
from app.security.crypto import encrypt
from tests.conftest import PASSWORD, TEST_DATABASE_URL, make_settings, needs_db
from tests.test_figures import call, no_waiting, say  # noqa: F401 - an autouse fixture

ON = {"adk_runtime_enabled": True, "default_runtime": "adk"}
NOTE = ("write_file", {"filename": "note.md", "content": "Nothing to hold."})
SPEC: dict[str, Any] = {
    "name": "Invoice checker",
    "archetype": "analyst",
    "purpose": "Check invoices.",
    "steps": ["Check the invoices."],
    "sources": [],
    "tools": [{"id": "write_file", "gate": "auto"}],
    "skills": [],
    "inputs": [],
    "output": {"format": "Short answer", "instructions": ""},
    "trigger": {"type": "manual"},
    "guardrails": {"maxSteps": 8},
}
OUTSIDE = {"enabled": True, "strategy": "parallel", "workers": [{"name": "Rates", "toolId": "a2a__rates"}]}
TYPED_IN = {"enabled": True, "strategy": "parallel", "workers": [{"name": "FX", "endpointUrl": "https://x.example"}]}


# ── what is chosen ───────────────────────────────────────────────────────────────


def test_new_agents_start_on_adk_only_where_it_is_enabled():
    def settings(**kw: Any) -> Any:
        from app.core.config import Settings

        return Settings(_env_file=None, env="test", database_url="postgresql+asyncpg://x/y", auth_secret="a" * 40, **kw)  # type: ignore[call-arg]

    assert settings().adk_runtime_enabled is False, "off until someone switches it on"
    assert starting_runtime(settings()) == "classic"
    on = settings(adk_runtime_enabled=True)
    assert starting_runtime(on) == "adk", "the default where it is enabled"
    assert starting_runtime(settings(adk_runtime_enabled=True, default_runtime="classic")) == "classic"
    assert started({"name": "A"}, on) == {"name": "A", "runtime": "adk"}
    assert started({"runtime": "classic"}, on) == {"runtime": "classic"}, "a choice is kept"
    assert started({"name": "A"}, settings()) == {"name": "A"}


def test_what_a_run_falls_back_to_while_adk_is_off():
    adk = {**SPEC, "runtime": "adk"}
    assert fallen_back(adk, True) is adk and fallen_back(SPEC, False) is SPEC
    assert fallen_back(adk, False) == {**SPEC, "runtime": "classic", "runtimeFallback": True}
    # A team that asks an approved outside agent can run nowhere else: it is refused, not changed.
    only_adk = {**adk, "swarm": OUTSIDE}
    assert "only when it runs on ADK" in (classic_problem(only_adk) or "")
    assert fallen_back(only_adk, False) is only_adk
    assert classic_problem({**adk, "swarm": TYPED_IN}) is None


# ── a workspace ──────────────────────────────────────────────────────────────────


@pytest.fixture
async def ws(api, seed, tmp_path):
    """Ann's workspace. `replies`: what the model says next, whoever asks."""
    ann = await seed.person("Ann", owns="Acme")
    await seed.sql(
        """insert into connections (org_id, name, kind, config, secret_enc)
           values (cast(:o as uuid), 'Gemini', 'gemini', '{}', :s)""",
        o=ann["org"],
        s=encrypt("gk", make_settings().auth_secret.get_secret_value()),
    )
    replies: list[httpx.Response] = []
    asked: list[dict] = []

    def model(req: httpx.Request) -> httpx.Response:
        asked.append(json.loads(req.content))
        return replies.pop(0) if replies else say("All clean.")

    class As:
        def __init__(self, who: dict, **opts: Any) -> None:
            opts.setdefault("storage_dir", str(tmp_path / "storage"))
            self.app = api(outside=model, **{**ON, **opts})
            self.who = who

        async def __aenter__(self) -> httpx.AsyncClient:
            client = await self.app.__aenter__()
            r = await client.post("/api/auth/login", json={"email": self.who["email"], "password": PASSWORD})
            assert r.status_code == 200
            return client

        async def __aexit__(self, *exc: object) -> None:
            await settle()
            await self.app.__aexit__(*exc)

    async def specs(agent: str) -> dict[Any, dict]:
        rows = await seed.sql("select version, spec from agent_versions where agent_id = cast(:a as uuid)", a=agent)
        [(draft, live)] = await seed.sql(
            "select draft_spec, published_ver from agents where id = cast(:a as uuid)", a=agent
        )
        return {**dict(tuple(r) for r in rows), "draft": draft, "live": live}

    return {"ann": ann, "seed": seed, "as": As, "replies": replies, "asked": asked, "specs": specs}


async def settle() -> None:
    for _ in range(50):
        if not (tasks := [t for t in orchestrator._running if not t.done()]):
            return
        await asyncio.gather(*tasks, return_exceptions=True)


async def move(client: httpx.AsyncClient, to: str, *agents: str) -> list[dict]:
    r = await client.post("/api/workspace/runtimes", json={"agents": list(agents), "to": to})
    assert r.status_code == 200, r.text
    return r.json()["results"]


async def run_it(client: httpx.AsyncClient, agent: str) -> str:
    r = await client.post("/api/runs", json={"agentId": agent, "input": "Go."})
    assert r.status_code < 300, r.text
    await settle()
    return r.json()["runId"]


async def ran(seed: Any, run_id: str) -> tuple[str, bool, int]:
    """(how it ended, whether ADK drove it, the version it ran)"""
    [(status, adk, version, error)] = await seed.sql(
        """select r.status, exists(select 1 from adk_events e where e.session_id = r.id::text), r.version, r.error
             from runs r where r.id = cast(:r as uuid)""",
        r=run_id,
    )
    return status, adk, version


# ── moving, and moving back ──────────────────────────────────────────────────────


@needs_db
async def test_moving_changes_the_runtime_and_nothing_else_and_moving_back_restores_the_agent(ws):
    seed, org = ws["seed"], ws["ann"]["org"]
    bank = await seed.connection(org, "Bank", "postgres")
    skill = await seed.skill(org, "Reading invoices")
    live = {
        **SPEC,
        "steps": ["Prüfe “alles” 😀 — {braces} \\ backslashes", "Then\nreport."],
        "sources": [{"connectionId": bank, "scope": "ledger"}],
        "tools": [{"id": "sql_query", "gate": "auto"}, {"id": "send_email", "gate": "approval"}, *SPEC["tools"]],
        "skills": [skill],
        "inputs": [{"label": "Run", "type": "text", "required": True}],
        "trigger": {"type": "schedule", "schedule": "every Monday at 8am"},
        "guardrails": {"maxSteps": 9, "dlpEnabled": True, "rateLimitRpm": 60, "ratio": 0.30000000000000004},
        "something": {"from": ["another", {"version": 12345678901234567890}], "null": None},
    }
    draft = {**live, "purpose": "Not published yet.", "steps": ["Changed in the draft."]}
    agent = await seed.agent(org, "Invoice checker", spec=live, scheduled=True)
    await seed.sql(
        "update agents set draft_spec = cast(:d as jsonb) where id = cast(:a as uuid)", d=json.dumps(draft), a=agent
    )
    await seed.sql("insert into connections (org_id, name, kind) values (cast(:o as uuid), 'Mail', 'smtp')", o=org)
    [(mail,)] = await seed.sql(
        "select id::text from connections where org_id = cast(:o as uuid) and kind='smtp'", o=org
    )
    # send_email needs its connection attached, as publishing would ask.
    for table, column, key in (("agents", "draft_spec", "id"), ("agent_versions", "spec", "agent_id")):
        await seed.sql(
            f"""update {table} set {column} =
                       jsonb_set({column}, '{{sources}}', {column}->'sources' || cast(:s as jsonb))
                 where {key} = cast(:a as uuid)""",
            s=json.dumps([{"connectionId": mail, "scope": ""}]),
            a=agent,
        )
    [due] = await seed.sql("select next_run_at, schedule, status from agents where id = cast(:a as uuid)", a=agent)
    was = await ws["specs"](agent)

    async with ws["as"](ws["ann"]) as client:
        [done] = await move(client, "adk", agent)
        assert done == {"id": agent, "name": "Invoice checker", "moved": True, "version": 2, "problems": []}
        now = await ws["specs"](agent)
        assert now["live"] == 2 and now[1] == was[1], "the version it had is kept as it was"
        assert now[2] == {**was[1], "runtime": "adk"} and now["draft"] == {**was["draft"], "runtime": "adk"}
        # To the letter, as the database sees it: numbers too, which Python would round.
        [(same,)] = await seed.sql(
            """select (select spec - 'runtime' from agent_versions where agent_id = cast(:a as uuid) and version = 2)
                    = (select spec from agent_versions where agent_id = cast(:a as uuid) and version = 1)""",
            a=agent,
        )
        assert same is True
        assert [due] == await seed.sql(
            "select next_run_at, schedule, status from agents where id = cast(:a as uuid)", a=agent
        ), "its next scheduled run is where it was"

        [again] = await move(client, "adk", agent)
        assert again["moved"] is False and again["version"] is None and again["problems"] == []

        [back] = await move(client, "classic", agent)
        assert back["moved"] is True and back["version"] == 3
        now = await ws["specs"](agent)
        assert now["live"] == 3 and now[3] == was[1] and now["draft"] == was["draft"], "exactly as before the move"

    trail = await seed.sql(
        "select action, actor_name, detail from audit_events where entity_id = :a order by at", a=agent
    )
    assert [tuple(t) for t in trail] == [
        ("Moved agent to ADK", "Ann", {"name": "Invoice checker", "wasVersion": 1, "version": 2}),
        ("Moved agent back to Classic", "Ann", {"name": "Invoice checker", "wasVersion": 2, "version": 3}),
    ]


@needs_db
async def test_one_that_cannot_move_stays_and_the_others_move(ws):
    seed, org = ws["seed"], ws["ann"]["org"]
    bob = await seed.person("Bob")
    good = await seed.agent(org, "Good", spec=SPEC)
    typed = await seed.agent(org, "Typed", spec={**SPEC, "swarm": TYPED_IN})
    broken = await seed.agent(org, "Broken", spec={**SPEC, "tools": [{"id": "sql_query", "gate": "auto"}]})
    retired = await seed.agent(org, "Old", spec=SPEC, status="retired")
    draft = await seed.agent(org, "Draft", spec=SPEC, status="draft")
    theirs = await seed.agent(bob["org"], "Bob's", spec=SPEC)
    async with ws["as"](ws["ann"]) as client:
        got = {r["id"]: r for r in await move(client, "adk", typed, broken, retired, theirs, draft, good)}
        page = (await client.get("/api/workspace/runtimes")).json()
    assert got[good]["version"] == 2 and got[good]["moved"] is True
    assert got[draft] == {"id": draft, "name": "Draft", "moved": True, "version": None, "problems": []}
    assert (await ws["specs"](draft))["draft"]["runtime"] == "adk"
    assert "by address" in got[typed]["problems"][0] or "address" in got[typed]["problems"][0]
    assert "connection" in got[broken]["problems"][0]
    assert got[retired]["problems"] == ["It is retired. Restore it first."]
    assert got[theirs] == {
        "id": theirs, "name": "", "moved": False, "version": None,
        "problems": ["It is not an agent of this workspace."],
    }  # fmt: skip
    for agent in (typed, broken, retired, theirs):
        kept = await ws["specs"](agent)
        assert "runtime" not in kept["draft"] and 2 not in kept, "nothing of it was changed"
    # The page says the same before anyone tries, and lists nobody else's.
    said = {a["id"]: a for a in page["agents"]}
    assert set(said) == {good, typed, broken, draft} and page["adkEnabled"] is True and page["newAgents"] == "adk"
    assert (said[good]["runtime"], said[good]["version"], said[good]["problems"]) == ("adk", 2, [])
    assert said[typed]["problems"] == got[typed]["problems"] and said[typed]["team"] is True
    assert (said[draft]["runtime"], said[draft]["version"]) == ("adk", None)


@needs_db
async def test_only_those_who_may_publish_and_only_where_adk_is_on(ws):
    seed, org = ws["seed"], ws["ann"]["org"]
    bob = await seed.person("Bob")
    await seed.join(bob["id"], org, "builder")
    await seed.sql("update users set active_org_id = cast(:o as uuid) where id = cast(:u as uuid)", o=org, u=bob["id"])
    agent = await seed.agent(org, "Invoice checker", spec=SPEC)
    async with ws["as"](bob) as client:
        assert (await client.get("/api/workspace/runtimes")).status_code == 403
        r = await client.post("/api/workspace/runtimes", json={"agents": [agent], "to": "adk"})
        assert r.status_code == 403
    async with ws["as"](ws["ann"], adk_runtime_enabled=False) as client:
        r = await client.post("/api/workspace/runtimes", json={"agents": [agent], "to": "adk"})
        assert r.status_code == 400 and r.json()["detail"] == ADK_NOT_HERE
        page = (await client.get("/api/workspace/runtimes")).json()
        assert (page["adkEnabled"], page["newAgents"]) == (False, "classic")
    assert (await ws["specs"](agent))["live"] == 1
    async with ws["as"](ws["ann"]) as client:
        await move(client, "adk", agent)
        for body in (
            {"agents": [], "to": "adk"},
            {"agents": [agent], "to": "langgraph"},
            {"agents": ["x"], "to": "adk"},
        ):
            assert (await client.post("/api/workspace/runtimes", json=body)).status_code == 422
    # Moving back never depends on ADK being there.
    async with ws["as"](ws["ann"], adk_runtime_enabled=False) as client:
        [back] = await move(client, "classic", agent)
    assert back["moved"] is True and (await ws["specs"](agent))[3] == SPEC


# ── runs, before, across and after ───────────────────────────────────────────────


@needs_db
async def test_runs_follow_the_move_and_one_under_way_ends_where_it_began(ws):
    seed, org = ws["seed"], ws["ann"]["org"]
    gated = {**SPEC, "tools": [{"id": "write_file", "gate": "approval"}]}
    agent = await seed.agent(org, "Invoice checker", spec=gated)

    async def decide(client: httpx.AsyncClient, run_id: str) -> None:
        [(approval,)] = await seed.sql("select id::text from approvals where run_id = cast(:r as uuid)", r=run_id)
        r = await client.post(f"/api/approvals/{approval}", json={"decision": "approved"})
        assert r.status_code == 200, r.text
        await settle()

    async with ws["as"](ws["ann"]) as client:
        ws["replies"].append(call(NOTE))
        on_classic = await run_it(client, agent)
        assert await ran(seed, on_classic) == ("awaiting_approval", False, 1)

        await move(client, "adk", agent)
        ws["replies"].append(call(NOTE))
        on_adk = await run_it(client, agent)
        assert await ran(seed, on_adk) == ("awaiting_approval", True, 2)

        # Held on Classic, decided after the agent moved: it ends on Classic.
        await decide(client, on_classic)
        assert await ran(seed, on_classic) == ("completed", False, 1)

        await move(client, "classic", agent)
        # Held on ADK, decided after it was moved back: it ends on ADK.
        await decide(client, on_adk)
        assert await ran(seed, on_adk) == ("completed", True, 2)
        after = await run_it(client, agent)
        assert await ran(seed, after) == ("completed", False, 3)
        files = await seed.sql(
            "select run_id::text, count(*) from documents where org_id = cast(:o as uuid) group by run_id", o=org
        )
        assert sorted(tuple(f) for f in files) == sorted([(on_classic, 1), (on_adk, 1)]), "each acted once"

        page = (await client.get("/api/workspace/runtimes")).json()
        assert page["agents"][0]["runs"] == {"total": 1, "failed": 0, "waiting": 0}, "of the live version"
        detail = (await client.get(f"/api/runs/{on_adk}")).json()
        assert detail["run"]["spec"]["runtime"] == "adk"


@needs_db
async def test_switched_off_agents_on_adk_run_on_classic_and_say_so(ws):
    seed, org = ws["seed"], ws["ann"]["org"]
    agent = await seed.agent(org, "Invoice checker", spec={**SPEC, "runtime": "adk"})
    only_adk = await seed.agent(org, "Rates", spec={**SPEC, "runtime": "adk", "swarm": OUTSIDE})
    async with ws["as"](ws["ann"], adk_runtime_enabled=False) as client:
        ws["replies"].append(call(NOTE))
        run_id = await run_it(client, agent)
        assert await ran(seed, run_id) == ("completed", False, 1)
        body = (await client.get(f"/api/runs/{run_id}")).json()["run"]
        assert body["spec"]["runtime"] == "classic" and body["spec"]["runtimeFallback"] is True
        refused = await run_it(client, only_adk)
    [(detail,)] = await seed.sql(
        "select detail from audit_events where entity_id = :r and action = 'Started run'", r=run_id
    )
    assert detail["runtime"] == "Classic, because ADK is switched off"
    [(status, error)] = await seed.sql("select status, error from runs where id = cast(:r as uuid)", r=refused)
    assert (status, error) == ("failed", ADK_OFF)
    # The agent itself was not touched: switched on again, it is on ADK.
    assert (await ws["specs"](agent))[1]["runtime"] == "adk"
    async with ws["as"](ws["ann"]) as client:
        assert await ran(seed, await run_it(client, agent)) == ("completed", True, 1)


# ── new agents, and the builder ──────────────────────────────────────────────────


@needs_db
async def test_a_new_agent_starts_on_adk_and_a_page_opened_before_a_move_does_not_undo_it(ws):
    seed, org = ws["seed"], ws["ann"]["org"]
    agent = await seed.agent(org, "Invoice checker", spec=SPEC)
    async with ws["as"](ws["ann"]) as client:
        assert (await client.get("/api/agents/start")).json()["ctx"]["newAgents"] == "adk"

        async def made(**body: Any) -> str:
            return runtime_of((await client.post("/api/agents", json=body)).json()["agent"]["draft_spec"])

        assert await made() == "adk" and await made(spec=SPEC) == "adk"
        assert await made(spec={**SPEC, "runtime": "classic"}) == "classic", "chosen in the builder"
        assert (await ws["specs"](agent))["draft"] == SPEC, "agents that exist are not touched"

        await move(client, "adk", agent)
        # Opened before the move, saved after it: it says nothing about the runtime.
        r = await client.patch(f"/api/agents/{agent}", json={"spec": {**SPEC, "purpose": "Edited."}})
        assert r.status_code == 200
        draft = (await ws["specs"](agent))["draft"]
        assert (draft["runtime"], draft["purpose"]) == ("adk", "Edited.")
        r = await client.patch(f"/api/agents/{agent}", json={"spec": {**SPEC, "runtime": "classic"}})
        assert r.status_code == 200 and runtime_of((await ws["specs"](agent))["draft"]) == "classic"
    async with ws["as"](ws["ann"], adk_runtime_enabled=False) as client:
        assert (await client.get("/api/agents/start")).json()["ctx"]["newAgents"] == "classic"
        made_off = (await client.post("/api/agents", json={"spec": SPEC})).json()["agent"]
        assert "runtime" not in made_off["draft_spec"]


@needs_db
async def test_a_later_message_of_a_conversation_is_answered_alike_on_both_runtimes(ws):
    seed, org = ws["seed"], ws["ann"]["org"]
    asked = {}
    async with ws["as"](ws["ann"]) as client:
        for runtime in ("classic", "adk"):
            agent = await seed.agent(org, "Invoice checker", spec={**SPEC, "runtime": runtime})
            ws["replies"][:] = [call(NOTE), say("Done."), say("Done, all clean."), say("It was March.")]
            ws["asked"].clear()
            chat = (await client.post("/api/chats", json={"agentId": agent, "message": "Check them"})).json()["chatId"]
            await settle()
            r = await client.post(f"/api/chats/{chat}", json={"message": "Which month was that?"})
            assert r.status_code < 300, r.text
            await settle()
            [(status, output, adk)] = await seed.sql(
                """select status, output, exists(select 1 from adk_events e where e.session_id = r.id::text)
                     from runs r where id = cast(:r as uuid)""",
                r=r.json()["runId"],
            )
            assert (status, output, adk) == ("completed", "It was March.", runtime == "adk"), [
                a["contents"][-1] for a in ws["asked"]
            ]
            # The first message was sent back once, for the actions it did not use; the next is not.
            assert len(ws["asked"]) == 4
            asked[runtime] = [json.dumps(a["system_instruction"], sort_keys=True) for a in ws["asked"]]
    assert asked["adk"] == asked["classic"], "the same instructions, for the first message and the next"
    assert asked["adk"][0] != asked["adk"][3]


# ── what the page shows, and the command ─────────────────────────────────────────


@needs_db
async def test_the_page_shows_how_the_live_version_did_when_tested_on_adk(ws):
    seed, org, ann = ws["seed"], ws["ann"]["org"], ws["ann"]["id"]
    agent = await seed.agent(org, "Invoice checker", spec=SPEC)

    async def batch(version: int, ended: str, *results: tuple[str, str]) -> None:
        variants = [
            {"key": "a", "version": version, "runtime": "classic"},
            {"key": "b", "version": version, "runtime": "adk"},
        ]
        [(b,)] = await seed.sql(
            """insert into eval_batches (org_id, agent_id, mode, status, variants, started_by, ended_at)
               values (cast(:o as uuid), cast(:a as uuid), 'recorded', 'failed', cast(:v as jsonb), cast(:u as uuid),
                       now() - cast(cast(:e as text) as interval)) returning id::text""",
            o=org, a=agent, v=json.dumps(variants), u=ann, e=ended,
        )  # fmt: skip
        for variant, status in results:
            await seed.sql(
                """insert into eval_results (batch_id, case_name, case_data, variant, status)
                   values (cast(:b as uuid), 'Case', '{}', :v, :s)""",
                b=b, v=variant, s=status,
            )  # fmt: skip

    async with ws["as"](ws["ann"]) as client:

        async def tested() -> Any:
            [a] = (await client.get("/api/workspace/runtimes")).json()["agents"]
            return a["tested"] and (a["tested"]["cases"], a["tested"]["passed"])

        assert await tested() is None
        await batch(7, "1 minute", ("b", "passed"))
        assert await tested() is None, "of another version"
        await batch(1, "2 hours", ("b", "failed"))
        await batch(1, "1 hour", ("a", "failed"), ("b", "passed"), ("b", "passed"))
        assert await tested() == (2, 2), "the latest, and only what ran on ADK"


@needs_db
async def test_the_command_rehearses_and_then_moves(ws, capsys):
    seed, org = ws["seed"], ws["ann"]["org"]
    good = await seed.agent(org, "Good", spec=SPEC)
    typed = await seed.agent(org, "Typed", spec={**SPEC, "swarm": TYPED_IN})
    settings = make_settings(database_url=TEST_DATABASE_URL, **ON)

    assert await command.run(settings, "adk", org, [], False) == 1
    said = capsys.readouterr().out
    assert "moved   Good: version 2" in said and "kept    Typed: " in said
    assert "1 moved, 1 kept where they are, 0 there already." in said and "nothing was changed" in said
    assert (await ws["specs"](good))["live"] == 1, "a rehearsal"

    assert await command.run(settings, "adk", org, ["Good"], True) == 0
    assert (await ws["specs"](good))[2]["runtime"] == "adk" and (await ws["specs"](typed))["live"] == 1
    assert await command.run(settings, "list", org, [], False) == 0
    listed = capsys.readouterr().out.splitlines()
    assert any(x.startswith("adk     v2     Good") for x in listed)
    assert any(x.startswith("classic v1     Typed") and "cannot move" in x for x in listed)

    off = make_settings(database_url=TEST_DATABASE_URL)
    assert await command.run(off, "classic", org, [], True) == 0
    assert (await ws["specs"](good))[3] == SPEC
    assert await command.run(off, "adk", org, ["Nobody"], True) == 1
    assert "Not an agent in use here: Nobody" in capsys.readouterr().err
    [(who,)] = await seed.sql(
        "select distinct actor_name from audit_events where entity_id = :a and action like 'Moved%'", a=good
    )
    assert who == "Command line on the server"
