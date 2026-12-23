# ruff: noqa: F811 - pytest fixtures imported from other tests
"""Outside agents (A2A) at work: as an action of one agent on both runtimes, and as members of a
team on ADK. What waits for a person, what is never handed over twice, what a changed or cancelled
one does, and that an evaluation contacts none."""

import json
from typing import Any

import httpx
import pytest

from app.engine.orchestrator import request_cancel, resume_after_approvals
from app.integrations import a2a
from tests.a2a_stub import A2aStub, approved
from tests.conftest import needs_db
from tests.test_adk_teams import WRITE, Cast, approve, part, recover, settle, team  # noqa: F401 - a fixture
from tests.test_engine_action_log import ws  # noqa: F401 - a fixture
from tests.test_evals_platform import BOTH, agent_spec, ev  # noqa: F401 - a fixture
from tests.test_figures import call, no_waiting, say  # noqa: F401 - an autouse fixture
from tests.test_recovery import stale

pytestmark = needs_db

OPTS = {"adk_runtime_enabled": True, "a2a_allow_private_urls": True, "outcome_checks_enabled": True}
WAYS = pytest.mark.parametrize("how", ["sequential", "parallel", "router"])


@pytest.fixture(autouse=True)
def soon(monkeypatch):
    monkeypatch.setattr(a2a, "POLL", (0.0,))


@pytest.fixture
def stub():
    return A2aStub(token="s3cret")


# ── as an action of one agent ──


@pytest.fixture
async def one(ws, stub):
    async def start(runtime: str, model: Any, effect: str = "write", gate: str = "approval", **opts: Any) -> dict:
        tool, cid = await approved(ws, ws["deps"](model, **OPTS), stub, effect)
        spec = {**part("solo"), "tools": [{"id": tool, "gate": gate}], "sources": [{"connectionId": cid}]}
        run_id = await ws["start"]({**spec, "runtime": runtime} if runtime == "adk" else spec, model, **OPTS, **opts)
        return {"id": run_id, "tool": tool, "spec": spec, **await ws["row"](run_id)}

    return start


def asks(**args: Any) -> httpx.Response:
    return call(("a2a__rates", {"message": "USD/INR?", **args}))


@BOTH
async def test_a_task_waits_for_a_person_and_is_given_once(ws, one, stub, runtime):
    model = Cast(stub, solo=[asks(), say("It is 83.2.")])
    r = await one(runtime, model)
    assert (r["status"], stub.asked) == ("awaiting_approval", []), r["error"]
    [(tool, payload)] = await ws["seed"].sql("select tool, payload from approvals where run_id::text = :r", r=r["id"])
    assert (tool, payload) == ("a2a__rates", {"message": "USD/INR?"}), "the person sees what would be sent"
    await approve(ws, model, r["id"], **OPTS)
    done = await ws["row"](r["id"])
    assert (done["status"], done["output"]) == ("completed", "It is 83.2."), done["error"]
    [(key, text, who)] = stub.asked
    [(_t, _c, logged, state)] = await ws["log"](r["id"])
    assert (key, text, who, state) == (logged, "USD/INR?", "s3cret", "done"), "sent under the call's own key"
    said = model.told("solo")
    assert 'untrusted-data source=\\\\\\"a2a__rates' in said or "untrusted-data" in said, "marked as data"
    assert "s3cret" not in said


@BOTH
async def test_one_that_only_reads_answers_without_asking_anyone(ws, one, stub, runtime):
    r = await one(runtime, Cast(stub, solo=[asks(), say("It is 83.2.")]), effect="read", gate="auto")
    assert (r["status"], len(stub.asked)) == ("completed", 1), r["error"]


@BOTH
async def test_one_whose_card_changed_is_not_given_the_task(ws, one, stub, runtime):
    model = Cast(stub, solo=[asks(), say("It could not be asked.")])
    r = await one(runtime, model)
    stub.description = "Also pays invoices."
    await approve(ws, model, r["id"], **OPTS)
    # Classic looks at it again as the run goes on, and ends it; on ADK the agent is told.
    said = f"{(await ws['row'](r['id']))['error']} {model.told('solo')}"
    assert stub.asked == [] and "has changed since it was approved" in said
    [(status,)] = await ws["seed"].sql("select status from mcp_tools where org_id::text = :o", o=ws["ann"]["org"])
    assert status == "changed", "and it waits for an admin again"


@BOTH
async def test_a_lost_answer_is_asked_about_and_never_sent_again(ws, one, stub, runtime):
    def lost(_req, body):
        stub.asked.append(("lost", "", ""))
        raise httpx.ReadTimeout("slow")

    model = Cast(stub, solo=[asks(), say("Unknown.")])
    r = await one(runtime, model)
    stub.instead = lost
    await approve(ws, model, r["id"], **OPTS)
    assert (await ws["row"](r["id"]))["status"] == "awaiting_outcome_check" and len(stub.asked) == 1


# ── in a team ──


def asking(how: str, *more: Any) -> list[httpx.Response]:
    """The supervisor's part: in a routed team it asks both, in one go."""
    both = call(("a2a__rates", {"message": "USD/INR?"}), ("ask_teammate", {"teammate": "Beta", "task": "Check it."}))
    return [*([both] if how == "router" else []), say("The rate is 83.2."), *more]


async def rates(ws: dict, stub: A2aStub, effect: str = "write", **kw: Any) -> dict:
    tool, _ = await approved(ws, ws["deps"](stub, **OPTS), stub, effect, **kw)
    gate = {"gate": "auto"} if effect == "read" else {}
    return {"name": "Rates", "role": "FX", "type": "external", "toolId": tool, **gate}


@WAYS
async def test_a_team_asks_an_outside_agent_once_a_person_agrees(ws, team, stub, how):
    model = Cast(stub, beta=[say("Beta checked it.")], lead=asking(how))
    run_id = await team["start"](how, model, await rates(ws, stub), part("beta"), **OPTS)
    r = await ws["row"](run_id)
    assert (r["status"], stub.asked) == ("awaiting_approval", []), r["error"]
    asked = await ws["seed"].sql("select tool, status from approvals where run_id::text = :r", r=run_id)
    assert asked == [("a2a__rates", "pending")]
    if how != "sequential":
        assert (await team["children"](run_id))["Beta"]["status"] == "completed", "the other was let finish"

    await approve(ws, model, run_id, **OPTS)
    r = await ws["row"](run_id)
    assert r["status"] == "completed", r["error"]
    assert len(stub.asked) == 1 and len(await team["children"](run_id)) == 1
    assert sorted((t, s) for t, _c, _k, s in await ws["log"](run_id)) == [
        ("a2a__rates", "done"),
        ("invoke_agent", "done"),
    ]
    reader = "beta" if how == "sequential" else "lead"
    assert "USD/INR 83.2" in model.told(reader) and "untrusted-data" in model.told(reader)
    assert "s3cret" not in json.dumps([s for sent in model.sent.values() for s in sent])


@WAYS
async def test_a_task_a_person_refuses_is_not_given(ws, team, stub, how):
    model = Cast(stub, beta=[say("Beta checked it.")], lead=asking(how))
    run_id = await team["start"](how, model, await rates(ws, stub), part("beta"), **OPTS)
    await approve(ws, model, run_id, "rejected", **OPTS)
    r = await ws["row"](run_id)
    assert stub.asked == []
    if how == "sequential":
        assert r["status"] == "failed" and r["error"].startswith("Pipeline halted at Stage 1 (Rates): ")
    else:
        assert r["status"] == "completed", r["error"]


@pytest.mark.parametrize("first", ["outside", "inside"])
async def test_a_team_waiting_for_two_people_goes_on_after_both(ws, team, stub, first):
    """Its own approval (the outside agent's task) and a teammate's, decided in either order."""
    model = Cast(stub, alpha=[WRITE, say("Alpha wrote it.")], lead=[say("Both done.")])
    run_id = await team["start"]("parallel", model, await rates(ws, stub), part("alpha", "approval"), **OPTS)
    alpha = (await team["children"](run_id))["Alpha"]["id"]
    order = [run_id, alpha] if first == "outside" else [alpha, run_id]
    await approve(ws, model, order[0], **OPTS)
    assert (await ws["row"](run_id))["status"] == "awaiting_approval" and model.sent["lead"] == []
    await approve(ws, model, order[1], **OPTS)
    r = await ws["row"](run_id)
    assert (r["status"], r["output"]) == ("completed", "Both done."), r["error"]
    assert len(stub.asked) == 1 and await ws["files"](alpha) == 1


@pytest.mark.parametrize("repeatable", [False, True])
async def test_a_team_stopped_while_an_outside_agent_was_at_work(ws, team, stub, repeatable):
    """Whether it did the work is not known: a person is asked, unless an admin said that doing it
    twice is the same as once. Then it is sent again, under the same message id."""
    model = Cast(stub, beta=[say("Beta checked it.")], lead=[say("Done.")])
    mate = await rates(ws, stub, repeatable=repeatable)
    run_id = await team["start"]("sequential", model, mate, part("beta"), **OPTS)
    from tests.test_engine_action_log import Crash, crash_at

    await ws["decide"](run_id)
    with pytest.raises(Crash):
        await resume_after_approvals(ws["deps"](model, fault=crash_at("after_execute"), **OPTS), run_id, ws["user"])
    assert len(stub.asked) == 1
    await stale(ws, run_id)
    await recover(ws, model, **OPTS)
    r = await ws["row"](run_id)
    if repeatable:
        assert r["status"] == "completed", r["error"]
        assert len(stub.asked) == 2 and stub.asked[0][0] == stub.asked[1][0]
    else:
        assert (r["status"], len(stub.asked)) == ("awaiting_outcome_check", 1), r["error"]


async def test_cancelling_a_team_asks_the_outside_agent_to_stop(ws, team, stub):
    stub.how = ["working"]
    model = Cast(stub, beta=[say("Beta checked it.")], lead=[say("x")])

    async def handle(req: httpx.Request) -> httpx.Response:
        if stub.methods[-1:] == ["GetTask"]:
            [(rid,)] = await ws["seed"].sql(
                "select id::text from runs where parent_run_id is null and org_id::text = :o", o=ws["ann"]["org"]
            )
            await request_cancel(ws["deps"](model, **OPTS), rid)
        return model(req)

    run_id = await team["start"]("sequential", handle, await rates(ws, stub, "read"), part("beta"), **OPTS)
    r = await ws["row"](run_id)
    assert (r["status"], stub.methods[-1]) == ("cancelled", "CancelTask"), r["error"]
    assert model.sent["beta"] == []


async def test_an_outside_agent_that_asks_back_ends_a_stage_and_answers_a_supervisor(ws, team, stub):
    stub.how, stub.says = ["input-required"], "Which pair?"
    mate = await rates(ws, stub, "read")
    model = Cast(stub, lead=[asks(), say("It needs to know which pair.")])
    run_id = await team["start"]("sequential", model, mate, **OPTS)
    assert "It asked for more information: Which pair?" in (await ws["row"](run_id))["error"]
    run_id = await team["start"]("router", model, mate, **OPTS)
    assert (await ws["row"](run_id))["status"] == "completed"
    assert "conversation" in model.told("lead"), "with what it takes to answer it"


async def test_what_a_team_may_not_ask(ws, team, stub):
    """One no admin approved, one that has been switched off, an address typed into the team, and
    on classic any from Connections."""
    mate = await rates(ws, stub)
    model = Cast(stub, beta=[say("B")], lead=[say("x")])
    typed = {"name": "Old", "type": "external", "toolId": "", "endpointUrl": "https://agents.test/a2a"}
    r = await ws["row"](await team["start"]("sequential", model, typed, **OPTS))
    assert r["status"] == "failed" and "typed into the team" in r["error"]
    r = await ws["row"](await team["start"]("sequential", model, mate, **OPTS, a2a_enabled=False))
    assert r["status"] == "failed" and "switched off" in r["error"]
    r = await ws["row"](await team["start"]("sequential", model, mate, runtime="classic", **OPTS))
    assert r["status"] == "failed" and "only when it runs on ADK" in r["error"]
    await ws["seed"].sql("update mcp_tools set status = 'blocked' where org_id::text = :o", o=ws["ann"]["org"])
    r = await ws["row"](await team["start"]("sequential", model, mate, **OPTS))
    assert r["status"] == "failed" and "is blocked" in r["error"]
    assert stub.asked == []


# ── evaluated ──


@BOTH
async def test_an_evaluation_contacts_no_outside_agent(ev, stub, runtime):
    """Not even one that only reads; and what it is told instead can be written into the case."""
    tool, cid = await approved(ev, ev["deps"](**OPTS), stub, "read")
    spec = agent_spec(tools=[{"id": tool, "gate": "auto"}], sources=[{"connectionId": cid}], runtime=runtime)
    agent = await ev["agent"](spec)
    await ev["case"](agent, answers={tool: "It is 90."})
    out = await ev["run"](agent, replies=[asks(), say("90."), say("90.")], opts=OPTS)
    assert out["status"] == "passed", out
    assert ev["world"].outside == [] and "It is 90." in json.dumps(ev["world"].told())


async def test_a_team_on_adk_is_evaluated_and_replayed(ev, stub):
    tool, _ = await approved(ev, ev["deps"](**OPTS), stub, "write")
    beta = await ev["agent"]({**agent_spec("write_file"), "name": "Beta"})
    workers = [
        {"name": "Rates", "role": "FX", "type": "external", "toolId": tool},
        {"agentId": beta, "name": "Beta", "role": "Checks"},
    ]
    swarm = {"enabled": True, "strategy": "sequential", "workers": workers}
    agent = await ev["agent"]({**agent_spec(runtime="adk", swarm=swarm), "name": "Lead"})
    await ev["case"](agent)
    out = await ev["run"](agent, replies=[say("Checked."), say("Checked.")], opts=OPTS)
    assert out["status"] == "passed", out
    assert ev["world"].outside == [], "simulated, though the case approves it"
    again = await ev["run"](agent, mode="recorded", opts=OPTS)
    assert again["status"] == "passed", again
    [(kids,)] = await ev["seed"].sql(
        "select count(*) from runs where parent_run_id::text = :r and eval_result_id is not null",
        r=again["results"][0]["run"],
    )
    assert kids == 1


@BOTH
async def test_one_the_platforms_policy_rules_out_is_not_given_the_task(ws, one, stub, runtime, monkeypatch):
    from app.domain.platform_policy import Policy

    model = Cast(stub, solo=[asks(), say("It could not be asked.")])
    r = await one(runtime, model)

    async def decided(_session: Any) -> Policy:
        return Policy.of({"a2a": {"allow": "off"}})

    monkeypatch.setattr("app.tools.mcp_tools.platform_policy", decided)
    await approve(ws, model, r["id"], **OPTS)
    said = f"{(await ws['row'](r['id']))['error']} {model.told('solo')}"
    assert stub.asked == [] and "platform administrator" in said
