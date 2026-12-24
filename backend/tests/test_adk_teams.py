# ruff: noqa: F811 - pytest fixtures imported from the action-log tests
"""Teams of agents on ADK (app/adk/teams.py), and what holds between any run and the runs it
starts (app/engine/delegation.py), on a real database.

Each way of working (sequential, parallel, router), with each teammate a governed run of its own.
A teammate waiting for a person pauses the team, and the team goes on by itself. A team stopped at
any point is carried on: nobody's work is asked for or done twice. A cancelled team stops its
teammates; a team another worker took over writes nothing more. No agent is asked by one it is
already working for, and one piece of work starts only so many runs and spends only so much.
"""

import asyncio
import json
from typing import Any

import httpx
import pytest

from app.engine import orchestrator
from app.engine.orchestrator import CANCELLED, advance, request_cancel, resume_after_approvals, start_run
from tests.conftest import PASSWORD, needs_db
from tests.test_engine_action_log import NOTE, Crash, crash_at, ws  # noqa: F401 - a fixture
from tests.test_figures import call, no_waiting, say  # noqa: F401 - an autouse fixture
from tests.test_recovery import audited, stale

pytestmark = needs_db

ON = {"adk_runtime_enabled": True}
WRITE = call(("write_file", NOTE))


class Cast:
    """The stood-in model, playing every agent of a team. Each has a script, found by the agent's
    name in its instruction; the last answer of a script is given again when asked for more."""

    def __init__(self, outside: Any = None, **scripts: list[httpx.Response]) -> None:
        self.outside = outside
        self.scripts = {k: list(v) for k, v in scripts.items()}
        self.sent: dict[str, list[dict]] = {k: [] for k in scripts}

    def __call__(self, req: httpx.Request) -> httpx.Response:
        if self.outside and (answer := self.outside(req)) is not None:
            return answer
        body = json.loads(req.content)
        system = json.dumps(body["system_instruction"])
        lead = "Lead Coordinator" in system or "You consolidate the work" in system
        who = "lead" if lead else next(k for k in self.scripts if f"part of {k}" in system)
        self.sent[who].append(body)
        left = self.scripts[who]
        return left.pop(0) if len(left) > 1 else left[0]

    def told(self, who: str, n: int = -1) -> str:
        return json.dumps(self.sent[who][n]["contents"], ensure_ascii=False)


def part(name: str, gate: str | None = None, **more: Any) -> dict:
    """A teammate: one that writes a note first when it has a `gate` for that."""
    return {
        "name": name.title(),
        "steps": [f"Do the part of {name}."],
        "sources": [],
        "tools": [{"id": "write_file", "gate": gate}] if gate else [],
        "inputs": [],
        "output": {"format": "Short answer", "instructions": ""},
        "guardrails": {"maxSteps": 8},
        **more,
    }


@pytest.fixture
async def team(ws):
    """Starts a team of the given agents; the names are theirs, in order."""
    org, sql, ids = ws["ann"]["org"], ws["seed"].sql, {}

    async def start(how: str, model: Any, *mates: dict, runtime: str = "adk", crash: str = "", **opts: Any) -> str:
        for m in mates:
            if m["name"] not in ids and "toolId" not in m:
                ids[m["name"]] = await ws["seed"].agent(org, m["name"], spec=m)
        workers = [
            m if "toolId" in m else {"agentId": ids[m["name"]], "name": m["name"], "role": "Specialist"} for m in mates
        ]
        spec = {**part("lead"), "name": "Lead", "swarm": {"enabled": True, "strategy": how, "workers": workers}}
        if runtime == "adk":
            spec["runtime"] = "adk"
        fault = {"fault": crash_at(crash)} if crash else {}
        if crash:
            with pytest.raises(Crash) as e:
                await ws["start"](spec, model, **{**ON, **opts}, **fault)
            return str(e.value)
        return await ws["start"](spec, model, **{**ON, **opts})

    async def children(run_id: str) -> dict[str, dict]:
        rows = await sql(
            """select a.name, r.id::text, r.status, r.trigger, r.started_by::text, r.version, r.output, r.resumable
                 from runs r join agents a on a.id = r.agent_id where r.parent_run_id = cast(:r as uuid)
                order by r.started_at""",
            r=run_id,
        )
        keys = ("name", "id", "status", "trigger", "started_by", "version", "output", "resumable")
        assert len({r[0] for r in rows}) == len(rows), "one run for each teammate"
        return {r[0]: dict(zip(keys, r, strict=True)) for r in rows}

    ws["seed"].ids = ids
    return {"start": start, "children": children, "ids": ids}


async def settle() -> None:
    """Whatever goes on in the background (a team carried on by its teammate) has ended."""
    for _ in range(50):
        if not (tasks := [t for t in orchestrator._running if not t.done()]):
            return
        await asyncio.wait(tasks, timeout=20)


async def approve(ws: dict, model: Any, run_id: str, status: str = "approved", **opts: Any) -> None:
    await ws["decide"](run_id, status)
    await resume_after_approvals(ws["deps"](model, **{**ON, **opts}), run_id, ws["user"])
    await settle()


async def recover(ws: dict, model: Any, **opts: Any) -> dict[str, str]:
    from app.engine.recovery import recover_once

    out = (await recover_once(ws["deps"](model, **{**ON, **opts})))["runs"]
    await settle()
    return out


async def titles(ws: dict, run_id: str) -> list[tuple[str, str]]:
    return [(t, s) for _k, _tool, t, s in await ws["steps"](run_id)]


def alpha_beta(**kw: Any) -> Cast:
    return Cast(**{"alpha": [say("Alpha found 3.")], "beta": [say("Beta checked it.")], **kw})


# ── the three ways of working ──────────────────────────────────────────────────


async def test_a_pipeline_hands_each_stage_what_the_one_before_made(ws, team):
    model = alpha_beta()
    run_id = await team["start"]("sequential", model, part("alpha"), part("beta"))
    r = await ws["row"](run_id)
    assert (r["status"], r["output"], r["error"]) == ("completed", "Beta checked it.", None)
    assert await titles(ws, run_id) == [
        ("Sequential Swarm Pipeline: 2 Stages", "ok"),
        ("Stage 1: Alpha (Specialist)", "ok"),
        ("Stage 2: Beta (Specialist)", "ok"),
        ("Pipeline Complete: 2 Stages Finished", "ok"),
    ]
    assert "PREVIOUS STAGE DELIVERABLE" in model.told("beta", 0) and "Alpha found 3." in model.told("beta", 0)
    kids = await team["children"](run_id)
    assert {k["status"] for k in kids.values()} == {"completed"}
    # Each is a run of its own: its published version, for the person who started the team, and
    # one recovery can carry on.
    for k in kids.values():
        assert (k["version"], k["started_by"], k["resumable"]) == (1, ws["ann"]["id"], True)
        assert k["trigger"].startswith("swarm:")
    log = await ws["log"](run_id)
    assert sorted((t, c, s) for t, c, _k, s in log) == [
        ("invoke_agent", "team:0", "done"),
        ("invoke_agent", "team:1", "done"),
    ]


async def test_specialists_at_work_together_and_one_result_from_all(ws, team):
    body = {**say("Both agree on 3.").json(), "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5}}
    model = alpha_beta(lead=[httpx.Response(200, json=body)])
    run_id = await team["start"]("parallel", model, part("alpha"), part("beta"))
    r = await ws["row"](run_id)
    assert (r["status"], r["output"]) == ("completed", "Both agree on 3."), r["error"]
    seen = await titles(ws, run_id)
    assert seen[0][0] == "Parallel Swarm Dispatched: 2 Workers"
    assert {t for t, _ in seen[1:3]} == {"Alpha (Specialist)", "Beta (Specialist)"}
    assert seen[3:] == [("Consolidated Swarm Deliverable (Lead)", "ok")]
    [asked] = model.sent["lead"]
    assert len(asked["contents"]) == 1, "it reads what they made, and nothing else"
    said = model.told("lead")
    assert said.index("Alpha found 3.") < said.index("Beta checked it."), "in the order of the team"
    # The supervisor's one call is charged to its run.
    [(tokens,)] = await ws["seed"].sql("select count(*) from usage_events where run_id = cast(:r as uuid)", r=run_id)
    assert tokens == 1


async def test_specialists_really_work_at_the_same_time(ws, team):
    both = asyncio.Event()
    here: set[str] = set()

    class Slow(Cast):
        async def handle(self, req: httpx.Request) -> httpx.Response:
            system = req.content.decode()
            for who in ("alpha", "beta"):
                if f"part of {who}" in system:
                    here.add(who)
                    if len(here) == 2:
                        both.set()
                    await asyncio.wait_for(both.wait(), 10)
            return self(req)

    model = Slow(alpha=[say("A.")], beta=[say("B.")], lead=[say("Done: A and B.")])
    run_id = await team["start"]("parallel", model.handle, part("alpha"), part("beta"))
    assert (await ws["row"](run_id))["status"] == "completed", (await ws["row"](run_id))["error"]


async def test_a_supervisor_asks_whom_it_chooses(ws, team):
    model = alpha_beta(
        lead=[
            call(("ask_teammate", {"teammate": "alpha", "task": "Count them."})),
            say("There are 3."),
        ]
    )
    run_id = await team["start"]("router", model, part("alpha"), part("beta"))
    r = await ws["row"](run_id)
    assert (r["status"], r["output"]) == ("completed", "There are 3."), r["error"]
    assert list(await team["children"](run_id)) == ["Alpha"], "nobody it did not ask"
    assert "Count them." in model.told("alpha", 0)
    assert "Alpha found 3." in model.told("lead")
    assert len(model.sent["lead"]) == 2, "it is not sent back to ask the other"
    assert ("A2A Dispatch: Alpha", "ok") in await titles(ws, run_id)
    names = [f["name"] for t in model.sent["lead"][0]["tools"] for f in t["functionDeclarations"]]
    assert names == ["ask_teammate"]


async def test_a_supervisor_that_names_nobody_is_told_who_there_is(ws, team):
    model = alpha_beta(
        lead=[
            call(("ask_teammate", {"teammate": "Gamma", "task": "Count."})),
            call(("no_such_action", {})),
            say("Nobody could count them."),
        ]
    )
    run_id = await team["start"]("router", model, part("alpha"), part("beta"))
    assert (await ws["row"](run_id))["status"] == "completed"
    assert await team["children"](run_id) == {}
    assert "Specialists: Alpha, Beta." in model.told("lead", 1)
    assert "There is no action called no_such_action" in model.told("lead", 2)


async def test_a_supervisor_that_never_stops_asking_is_stopped(ws, team):
    """Its own budget: it is told to answer, and has to."""
    model = alpha_beta(lead=[call(("ask_teammate", {"teammate": "Alpha", "task": "Again."}))])
    run_id = await team["start"]("router", model, part("alpha"), delegation_max_runs=100)
    r = await ws["row"](run_id)
    assert r["status"] == "failed" and "step budget" in r["error"]
    assert len(model.sent["lead"]) <= 11


@pytest.mark.parametrize("how", ["sequential", "parallel", "router"])
async def test_the_same_team_makes_the_same_result_on_classic(ws, team, how):
    """The same team, the same words to its agents, the same steps to read (sequential and
    parallel; a router's action has another name)."""
    lead = {
        "adk": [call(("ask_teammate", {"teammate": "Alpha", "task": "Count."})), say("All in all: 3.")],
        "classic": [call(("a2a_dispatch", {"worker_name": "Alpha", "task_prompt": "Count."})), say("All in all: 3.")],
    }
    made = {}
    for runtime in ("classic", "adk"):
        model = alpha_beta(lead=lead[runtime] if how == "router" else [say("All in all: 3.")])
        run_id = await team["start"](how, model, part("alpha"), part("beta"), runtime=runtime)
        r = await ws["row"](run_id)
        steps = [s for s in sorted(await ws["steps"](run_id)) if s[0] != "model" and "Swarm Deliverable (" not in s[2]]
        made[runtime] = (r["status"], r["output"], steps, model.told("alpha", 0), len(model.sent["beta"]))
    assert made["adk"] == made["classic"]


# ── a teammate that fails ──────────────────────────────────────────────────────


async def test_a_pipeline_halts_at_a_stage_that_fails(ws, team):
    model = alpha_beta(beta=[httpx.Response(400, json={"error": {"message": "no such model"}})], gamma=[say("G")])
    run_id = await team["start"]("sequential", model, part("alpha"), part("beta"), part("gamma"))
    r = await ws["row"](run_id)
    assert r["status"] == "failed" and r["error"].startswith("Pipeline halted at Stage 2 (Beta): ")
    assert "no such model" in r["error"] and r["output"] == "Alpha found 3.", "what was made is kept"
    assert "Gamma" not in await team["children"](run_id)


async def test_a_result_is_written_from_whoever_finished(ws, team):
    model = alpha_beta(beta=[httpx.Response(400, json={"error": {"message": "broken"}})], lead=[say("Only 3.")])
    run_id = await team["start"]("parallel", model, part("alpha"), part("beta"))
    r = await ws["row"](run_id)
    assert (r["status"], r["output"]) == ("completed", "Only 3.")
    assert "Beta (Specialist)\\n[Failed/Incomplete: " in model.told("lead")


async def test_nothing_is_made_up_when_nobody_finished(ws, team):
    bad = [httpx.Response(400, json={"error": {"message": "broken"}})]
    model = Cast(alpha=bad, beta=bad, lead=[say("All is well.")])
    run_id = await team["start"]("parallel", model, part("alpha"), part("beta"))
    r = await ws["row"](run_id)
    assert r["status"] == "failed" and r["error"].startswith("None of the specialists finished")
    assert model.sent["lead"] == [], "the supervisor is not asked to write a result from nothing"


async def test_only_a_published_agent_of_the_workspace_is_asked(ws, team):
    bob = await ws["seed"].person("Bob")
    theirs = await ws["seed"].agent(bob["org"], "Alpha", spec=part("alpha"))
    draft = await ws["seed"].agent(ws["ann"]["org"], "Beta", spec=part("beta"), status="draft")
    model = alpha_beta(lead=[say("x")])
    for agent, why in ((theirs, "is not an agent of this workspace"), (draft, "is not published")):
        team["ids"]["Alpha"] = agent
        run_id = await team["start"]("sequential", model, part("alpha"))
        r = await ws["row"](run_id)
        assert r["status"] == "failed" and why in r["error"]
        assert await team["children"](run_id) == {}
    assert model.sent["alpha"] == model.sent["beta"] == []


# ── a teammate that waits for a person ─────────────────────────────────────────


@pytest.mark.parametrize("how", ["sequential", "parallel", "router"])
@pytest.mark.parametrize("mechanism", ["confirmation", "long_running"])
async def test_a_team_waits_for_a_teammates_approval_and_goes_on_by_itself(ws, team, how, mechanism, monkeypatch):
    monkeypatch.setenv("ADK_APPROVAL", mechanism)
    both = call(
        ("ask_teammate", {"teammate": "Alpha", "task": "Write it."}),
        ("ask_teammate", {"teammate": "Beta", "task": "Check it."}),
    )
    model = alpha_beta(alpha=[WRITE, say("Alpha wrote it.")], lead=[*([both] if how == "router" else []), say("Done.")])
    run_id = await team["start"](how, model, part("alpha", "approval"), part("beta"))

    r, kids = await ws["row"](run_id), await team["children"](run_id)
    assert (r["status"], kids["Alpha"]["status"]) == ("awaiting_approval", "awaiting_approval")
    assert r["state"]["waitingOn"] == [kids["Alpha"]["id"]]
    if how != "sequential":
        assert kids["Beta"]["status"] == "completed", "the other was let finish"
    [(owner,)] = await ws["seed"].sql("select locked_at from runs where id = cast(:r as uuid)", r=run_id)
    assert owner is None, "nobody holds a run that waits"
    # One person is asked one thing, by the teammate: the team asks nobody.
    [(asked, run)] = await ws["seed"].sql(
        "select tool, run_id::text from approvals where org_id = cast(:o as uuid)", o=ws["ann"]["org"]
    )
    assert (asked, run) == ("write_file", kids["Alpha"]["id"])

    await approve(ws, model, kids["Alpha"]["id"])

    r, after = await ws["row"](run_id), await team["children"](run_id)
    assert r["status"] == "completed", r["error"]
    assert r["output"] == ("Beta checked it." if how == "sequential" else "Done.")
    assert after["Alpha"]["id"] == kids["Alpha"]["id"] and len(after) == 2
    assert await ws["files"](kids["Alpha"]["id"]) == 1
    seen = [t for t, _ in await titles(ws, run_id)]
    assert len(seen) == len(set(seen)), "no step is shown twice"
    assert {s for _t, _c, _k, s in await ws["log"](run_id)} == {"done"}


async def test_a_rejected_action_is_the_teammates_to_deal_with(ws, team):
    model = alpha_beta(alpha=[WRITE, say("Alpha was not allowed to write it.")])
    run_id = await team["start"]("sequential", model, part("alpha", "approval"), part("beta"))
    alpha = (await team["children"](run_id))["Alpha"]["id"]
    await approve(ws, model, alpha, "rejected")
    r = await ws["row"](run_id)
    assert r["status"] == "completed" and await ws["files"](alpha) == 0
    assert "Alpha was not allowed" in model.told("beta", 0)


async def test_two_teammates_waiting_are_both_waited_for(ws, team):
    model = Cast(alpha=[WRITE, say("A wrote.")], beta=[WRITE, say("B wrote.")], lead=[say("Both wrote.")])
    run_id = await team["start"]("parallel", model, part("alpha", "approval"), part("beta", "approval"))
    kids = await team["children"](run_id)
    assert set((await ws["row"](run_id))["state"]["waitingOn"]) == {k["id"] for k in kids.values()}
    await approve(ws, model, kids["Alpha"]["id"])
    assert (await ws["row"](run_id))["status"] == "awaiting_approval", "one of them still waits"
    assert model.sent["lead"] == []
    await approve(ws, model, kids["Beta"]["id"])
    assert (await ws["row"](run_id))["output"] == "Both wrote."


async def test_two_decided_at_the_same_moment_carry_the_team_on_once(ws, team):
    model = Cast(alpha=[WRITE, say("A wrote.")], beta=[WRITE, say("B wrote.")], lead=[say("Both wrote.")])
    run_id = await team["start"]("parallel", model, part("alpha", "approval"), part("beta", "approval"))
    kids = await team["children"](run_id)
    await asyncio.gather(*(approve(ws, model, k["id"]) for k in kids.values()))
    await settle()
    assert (await ws["row"](run_id))["output"] == "Both wrote."
    assert len(model.sent["lead"]) == 1 and len(await team["children"](run_id)) == 2


async def test_an_approval_inside_a_team_inside_a_team(ws, team):
    """The wait goes up through every level, and so does going on."""
    inner_id = await ws["seed"].agent(ws["ann"]["org"], "Alpha", spec=part("alpha", "approval"))
    inner = part("inner", runtime="adk")
    inner["swarm"] = {
        "enabled": True,
        "strategy": "sequential",
        "workers": [{"agentId": inner_id, "name": "Alpha", "role": "Writer"}],
    }
    model = alpha_beta(alpha=[WRITE, say("Alpha wrote it.")])
    run_id = await team["start"]("sequential", model, inner, part("beta"))
    middle = (await team["children"](run_id))["Inner"]
    leaf = (await team["children"](middle["id"]))["Alpha"]
    assert [(await ws["row"](x))["status"] for x in (run_id, middle["id"], leaf["id"])] == ["awaiting_approval"] * 3
    await approve(ws, model, leaf["id"])
    r = await ws["row"](run_id)
    assert (r["status"], r["output"]) == ("completed", "Beta checked it."), r["error"]


async def test_a_team_its_teammate_did_not_carry_on_is_picked_up_by_recovery(ws, team, monkeypatch):
    """The teammate ended and its worker died before the team went on."""
    from app.engine import delegation

    model = alpha_beta(alpha=[WRITE, say("Alpha wrote it.")])
    run_id = await team["start"]("sequential", model, part("alpha", "approval"), part("beta"))
    alpha = (await team["children"](run_id))["Alpha"]["id"]
    assert await recover(ws, model) == {}, "it waits: there is nothing to carry on"

    async def lost(*_a: Any) -> None:
        raise RuntimeError("gone")

    monkeypatch.setattr(delegation, "carry_on_parent", lost)
    await approve(ws, model, alpha)
    monkeypatch.undo()
    assert (await ws["row"](alpha))["status"] == "completed"
    assert (await ws["row"](run_id))["status"] == "awaiting_approval"
    assert await recover(ws, model) == {}, "within its grace, the teammate's own worker may still do it"
    await ws["seed"].sql("update runs set ended_at = now() - interval '5 minutes' where id = cast(:r as uuid)", r=alpha)
    assert await recover(ws, model) == {run_id: "resumed"}
    assert (await ws["row"](run_id))["output"] == "Beta checked it."


# ── crashes ────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("how", ["sequential", "parallel", "router"])
@pytest.mark.parametrize("point", ["before_intended", "after_intended", "after_execute", "after_done"])
async def test_a_team_stopped_at_any_point_is_carried_on_and_nothing_is_done_twice(ws, team, how, point):
    both = call(
        ("ask_teammate", {"teammate": "Alpha", "task": "Write it."}),
        ("ask_teammate", {"teammate": "Beta", "task": "Check it."}),
    )
    model = alpha_beta(alpha=[WRITE, say("Alpha wrote it.")], lead=[*([both] if how == "router" else []), say("Done.")])
    run_id = await team["start"](how, model, part("alpha", "auto"), part("beta"), crash=point)
    assert (await ws["row"](run_id))["status"] == "running"
    kids = await team["children"](run_id)
    await stale(ws, run_id, *(k["id"] for k in kids.values() if k["status"] == "running"))

    for _ in range(3):  # a teammate stopped with the team is the team's to carry on
        if not await recover(ws, model):
            break
    r, kids = await ws["row"](run_id), await team["children"](run_id)
    assert r["status"] == "completed", r["error"]
    assert {k["status"] for k in kids.values()} == {"completed"} and len(kids) == 2
    assert await ws["files"](kids["Alpha"]["id"]) == 1, "written once, wherever it stopped"
    assert {s for _t, _c, _k, s in await ws["log"](run_id)} == {"done"}
    seen = [t for t, _ in await titles(ws, run_id)]
    assert len(seen) == len(set(seen)), "no step is shown twice"
    assert "Run carried on after an interruption" in await audited(ws, run_id)


async def test_a_team_waits_for_a_teammate_another_worker_holds(ws, team):
    model = alpha_beta(alpha=[WRITE, say("Alpha wrote it.")])
    run_id = await team["start"]("sequential", model, part("alpha", "auto"), part("beta"), crash="after_execute")
    alpha = (await team["children"](run_id))["Alpha"]["id"]
    await stale(ws, run_id)
    await ws["seed"].sql("update runs set locked_at = now() where id = cast(:r as uuid)", r=alpha)
    await ws["lease_runs_out"](run_id)
    await advance(ws["deps"](model, **ON), run_id, ws["user"])
    r = await ws["row"](run_id)
    assert r["status"] == "awaiting_approval" and r["state"]["waitingOn"] == [alpha]
    assert model.sent["beta"] == []
    # That worker dies too: recovery carries the teammate on, and it carries on the team.
    await stale(ws, alpha)
    assert await recover(ws, model) == {alpha: "resumed"}
    assert (await ws["row"](run_id))["output"] == "Beta checked it."
    assert await ws["files"](alpha) == 1


async def test_a_team_taken_over_by_another_worker_stops_without_a_word(ws, team):
    """The lease is checked with every event and before every hand-over: the worker that lost the
    team starts nobody. It may notice while Alpha is at work, whose run is then handed back too."""

    class Taken(Cast):
        async def handle(self, req: httpx.Request) -> httpx.Response:
            if "part of alpha" in req.content.decode():
                await ws["seed"].sql(
                    """update runs set lease_owner = gen_random_uuid()
                        where parent_run_id is null and org_id = cast(:o as uuid)""",
                    o=ws["ann"]["org"],
                )
            return self(req)

    model = Taken(alpha=[say("Alpha found 3.")], beta=[say("Beta checked it.")])
    run_id = await team["start"]("sequential", model.handle, part("alpha"), part("beta"))
    r = await ws["row"](run_id)
    assert (r["status"], r["output"]) == ("running", None), "it is another worker's to finish"
    kids = await team["children"](run_id)
    assert model.sent["beta"] == [] and list(kids) == ["Alpha"]
    await stale(ws, run_id, *(k["id"] for k in kids.values() if k["status"] == "running"))
    honest = Cast(alpha=[say("Alpha found 3.")], beta=[say("Beta checked it.")])
    while await recover(ws, honest):
        pass
    after = await team["children"](run_id)
    assert (await ws["row"](run_id))["output"] == "Beta checked it."
    assert len(after) == 2 and after["Alpha"]["id"] == kids["Alpha"]["id"]


# ── cancelling ─────────────────────────────────────────────────────────────────


async def test_cancelling_a_team_that_waits_ends_everyone_in_it(ws, team):
    model = alpha_beta(alpha=[WRITE, say("Alpha wrote it.")])
    run_id = await team["start"]("sequential", model, part("alpha", "approval"), part("beta"))
    alpha = (await team["children"](run_id))["Alpha"]["id"]
    assert await request_cancel(ws["deps"](model, **ON), run_id) == "cancelled"
    await settle()
    for x in (run_id, alpha):
        r = await ws["row"](x)
        assert (r["status"], r["error"]) == ("cancelled", CANCELLED)
    [(open_,)] = await ws["seed"].sql(
        "select count(*) from approvals where run_id = cast(:r as uuid) and status = 'pending'", r=alpha
    )
    assert open_ == 0 and model.sent["beta"] == [] and await ws["files"](alpha) == 0


@pytest.mark.parametrize("how", ["sequential", "parallel", "router"])
async def test_cancelling_a_team_at_work_stops_it(ws, team, how):
    class Cancelled(Cast):
        async def handle(self, req: httpx.Request) -> httpx.Response:
            if "part of alpha" in req.content.decode() and not self.sent["alpha"]:
                [(rid,)] = await ws["seed"].sql(
                    "select id::text from runs where parent_run_id is null and org_id = cast(:o as uuid)",
                    o=ws["ann"]["org"],
                )
                await request_cancel(ws["deps"](self, **ON), rid)
            return self(req)

    ask = call(("ask_teammate", {"teammate": "Alpha", "task": "Write it."}))
    lead = [ask, say("Done.")] if how == "router" else [say("Done.")]
    model = Cancelled(alpha=[WRITE, say("Alpha wrote it.")], beta=[say("Beta checked it.")], lead=lead)
    mates = [part("alpha", "auto"), *([part("beta")] if how == "sequential" else [])]
    run_id = await team["start"](how, model.handle, *mates)
    kids = await team["children"](run_id)
    r = await ws["row"](run_id)
    assert (r["status"], r["error"]) == ("cancelled", CANCELLED)
    assert (kids["Alpha"]["status"], list(kids)) == ("cancelled", ["Alpha"]), "and nobody else was started"
    assert await ws["files"](kids["Alpha"]["id"]) == 0
    assert len(model.sent["lead"]) == (1 if how == "router" else 0), "nothing more is asked of the model"


async def test_cancelling_one_teammate_is_told_to_the_team(ws, team):
    model = alpha_beta(alpha=[WRITE, say("Alpha wrote it.")], lead=[say("Only Beta checked it.")])
    run_id = await team["start"]("parallel", model, part("alpha", "approval"), part("beta"))
    alpha = (await team["children"](run_id))["Alpha"]["id"]
    await request_cancel(ws["deps"](model, **ON), alpha)
    await settle()
    r = await ws["row"](run_id)
    assert (r["status"], r["output"]) == ("completed", "Only Beta checked it.")
    assert "was cancelled before it finished" in model.told("lead")


# ── what stops work from going round or running away ───────────────────────────


@pytest.mark.parametrize("runtime", ["adk", "classic"])
async def test_teams_that_ask_each_other_do_not_go_round(ws, team, runtime):
    """Lead's team has Other, whose team has Lead."""
    org, seed = ws["ann"]["org"], ws["seed"]
    lead = await seed.agent(org, "Lead", spec={})
    other_spec = part("other", **({"runtime": "adk"} if runtime == "adk" else {}))
    other_spec["swarm"] = {
        "enabled": True, "strategy": "sequential", "workers": [{"agentId": lead, "name": "Lead", "role": "Boss"}],
    }  # fmt: skip
    other = await seed.agent(org, "Other", spec=other_spec)
    spec = {**other_spec, "name": "Lead"}
    spec["swarm"] = {**other_spec["swarm"], "workers": [{"agentId": other, "name": "Other", "role": "Helper"}]}
    await seed.sql(
        "update agent_versions set spec = cast(:s as jsonb) where agent_id = cast(:a as uuid)",
        s=json.dumps(spec),
        a=lead,
    )
    model = Cast(lead=[say("x")])
    run_id = await start_run(
        ws["deps"](model, **ON), org_id=org, agent_id=lead, spec=spec, version=1, input="Go.", user=ws["user"],
        wait_for_completion=True,
    )  # fmt: skip
    r = await ws["row"](run_id)
    [(n,)] = await seed.sql("select count(*) from runs where org_id = cast(:o as uuid)", o=org)
    assert r["status"] == "failed"
    if runtime == "adk":
        assert "already working on this" in r["error"] and n == 2
    else:  # as before, an agent may be asked again, but only three levels down
        assert "Maximum delegation depth" in r["error"] and n == 4


@pytest.mark.parametrize(
    ("limit", "why"),
    [({"delegation_max_runs": 1}, "already started 1 other run"), ({"delegation_max_usd": 0.0001}, "already cost $")],
)
async def test_one_piece_of_work_starts_and_spends_only_so_much(ws, team, limit, why):
    class Costly(Cast):
        def __call__(self, req: httpx.Request) -> httpx.Response:
            r = super().__call__(req)
            body = r.json()
            body["usageMetadata"] = {"promptTokenCount": 900_000, "candidatesTokenCount": 10_000}
            return httpx.Response(200, json=body)

    model = Costly(alpha=[say("Alpha found 3.")], beta=[say("Beta checked it.")])
    run_id = await team["start"]("sequential", model, part("alpha"), part("beta"), **limit)
    r = await ws["row"](run_id)
    assert r["status"] == "failed" and "Stage 2 (Beta)" in r["error"] and why in r["error"]
    assert r["output"] == "Alpha found 3." and list(await team["children"](run_id)) == ["Alpha"]


async def test_a_rehearsed_team_rehearses_all_of_it(ws, team):
    """Nothing consequential is carried out further down either, and nobody is asked."""
    model = alpha_beta(alpha=[WRITE, say("Alpha would have written it.")])
    agent = await ws["seed"].agent(ws["ann"]["org"], "Alpha", spec=part("alpha", "approval"))
    spec = part("lead", runtime="adk")
    spec["swarm"] = {"enabled": True, "strategy": "sequential", "workers": [{"agentId": agent, "name": "Alpha"}]}
    lead = await ws["seed"].agent(ws["ann"]["org"], "Lead", spec=spec)
    run_id = await start_run(
        ws["deps"](model, **ON), org_id=ws["ann"]["org"], agent_id=lead, spec=spec, version=1, input="Go.",
        user=ws["user"], dry_run=True, wait_for_completion=True,
    )  # fmt: skip
    r = await ws["row"](run_id)
    assert r["status"] == "completed", r["error"]
    alpha = (await team["children"](run_id))["Alpha"]["id"]
    assert await ws["files"](alpha) == 0
    [(n,)] = await ws["seed"].sql("select count(*) from approvals where run_id = cast(:r as uuid)", r=alpha)
    assert n == 0


# ── what the run's page is told ──


async def test_the_page_shows_whom_a_team_waits_for_and_what_its_agents_made(ws, team, api):
    model = alpha_beta(alpha=[WRITE, say("Alpha wrote it.")])
    run_id = await team["start"]("sequential", model, part("alpha", "approval"), part("beta"))
    alpha = (await team["children"](run_id))["Alpha"]["id"]
    async with api(outside=model, **ON) as c:
        await c.post("/api/auth/login", json={"email": ws["ann"]["email"], "password": PASSWORD})
        r = (await c.get(f"/api/runs/{run_id}")).json()
        assert (r["run"]["status"], r["waitingOn"], r["approvals"]) == ("awaiting_approval", [alpha], [])
        # Decided on the page: the answer to that is given before the team goes on.
        [a] = (await c.get(f"/api/runs/{alpha}")).json()["approvals"]
        assert (await c.post(f"/api/approvals/{a['id']}", json={"decision": "approved"})).status_code == 200
        await settle()
        r = (await c.get(f"/api/runs/{run_id}")).json()
    assert (r["run"]["status"], r["run"]["output"], r["waitingOn"]) == ("completed", "Beta checked it.", [])
    files = {k["agent_name"]: [f["name"] for f in k["outputs"]] for k in r["childRuns"]}
    assert files == {"Alpha": [NOTE["filename"]], "Beta": []}


# ── switched off ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("how", ["sequential", "parallel"])
async def test_with_adk_off_a_team_set_to_adk_runs_whole_on_classic(ws, team, how):
    """The kill switch: nothing of it reaches ADK, its teammates neither, and it says so."""
    model = alpha_beta(lead=[say("All in all: 3.")])
    mates = [part("alpha", runtime="adk"), part("beta", runtime="adk")]
    run_id = await team["start"](how, model, *mates, adk_runtime_enabled=False)
    assert (await ws["row"](run_id))["status"] == "completed"
    kids = await team["children"](run_id)
    assert {k: v["status"] for k, v in kids.items()} == {"Alpha": "completed", "Beta": "completed"}
    ran = [run_id, *(k["id"] for k in kids.values())]
    rows = await ws["seed"].sql(
        """select spec->>'runtime', spec->>'runtimeFallback',
                  (select count(*) from adk_events e where e.session_id = r.id::text)
             from runs r where r.id::text = any(:ids)""",
        ids=ran,
    )
    assert [tuple(r) for r in rows] == [("classic", "true", 0)] * 3


async def test_with_adk_off_a_team_only_adk_can_run_does_not_start(ws, team):
    model = alpha_beta()
    outside = {"name": "Rates", "role": "FX", "type": "external", "toolId": "a2a__rates__ask"}
    run_id = await team["start"]("sequential", model, part("alpha"), outside, adk_runtime_enabled=False)
    r = await ws["row"](run_id)
    assert r["status"] == "failed" and "not enabled here" in r["error"]
    assert await team["children"](run_id) == {} and model.sent["alpha"] == []
