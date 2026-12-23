"""Evaluations of any agent (app/evals/): what they may never do, how they are recorded,
replayed, limited, graded and compared. Every rule is held on both runtimes.

The model is scripted; every other outbound request is counted as having got out."""

import asyncio
import json
import re
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.engine.context import Deps, ToolContext
from app.engine.orchestrator import EVAL_ONLY, advance, start_run
from app.evals import runner, session
from app.evals.runner import Refused, start_batch
from app.evals.session import Budget, EvalSession, Unsafe, bound
from app.tools.classes import CLASSES
from app.tools.registry import tool_by_id
from tests.conftest import make_settings, needs_db
from tests.test_figures import call, no_waiting, say  # noqa: F401 - an autouse fixture
from tests.test_held_actions import PURPOSE, TABLE, scratch  # noqa: F401 - a fixture

pytestmark = needs_db

BOTH = pytest.mark.parametrize("runtime", ["classic", "adk"])
EXTERNAL = sorted(t for t, c in CLASSES.items() if c.effect == "external")


def agent_spec(*tools: str, **over: Any) -> dict[str, Any]:
    return {
        "name": "Evaluated",
        "steps": ["Do the work."],
        "sources": [],
        "tools": [{"id": t, "gate": "auto"} for t in tools],
        "inputs": [],
        "output": {"format": "Short answer", "instructions": ""},
        "guardrails": {"maxSteps": 10},
        **over,
    }


class World:
    """The model's scripted replies, and everything else that was asked of the outside."""

    def __init__(self) -> None:
        self.replies: list[httpx.Response] = []
        self.sent: list[dict[str, Any]] = []
        self.outside: list[str] = []
        self.answer: httpx.Response | None = None
        self.before_reply: Any = None

    def __call__(self, req: httpx.Request) -> httpx.Response:
        if req.url.host != "generativelanguage.googleapis.com":
            self.outside.append(f"{req.method} {req.url}")
            return self.answer or httpx.Response(200, json={"ok": True})
        self.sent.append(json.loads(req.content))
        if self.before_reply:
            self.before_reply(len(self.sent))
        return self.replies.pop(0) if self.replies else httpx.Response(400, json={"error": {"message": "unscripted"}})

    def told(self) -> list[Any]:
        """Every answer to a call the model was given, in its last request."""
        return [
            p["functionResponse"]["response"]
            for c in self.sent[-1]["contents"]
            for p in c["parts"]
            if "functionResponse" in p
        ]


@pytest.fixture
async def ev(seed, tmp_path, monkeypatch):
    from app.security.crypto import encrypt

    monkeypatch.setattr(runner, "HEARTBEAT_SECONDS", 0.05)
    ann = await seed.person("Ann")
    await seed.sql(
        """insert into connections (org_id, name, kind, config, secret_enc)
           values (cast(:o as uuid), 'Gemini', 'gemini', '{}', :s)""",
        o=ann["org"],
        s=encrypt("gk", make_settings().auth_secret.get_secret_value()),
    )
    world = World()
    clients: list[httpx.AsyncClient] = []
    user = {"id": ann["id"], "name": "Ann", "org_id": ann["org"]}

    def deps(**opts: Any) -> Deps:
        http = httpx.AsyncClient(transport=httpx.MockTransport(world))
        clients.append(http)
        settings = make_settings(
            **{"adk_runtime_enabled": True, "evals_concurrency": 1, "storage_dir": str(tmp_path / "storage"), **opts}
        )
        return Deps(async_sessionmaker(seed.engine, expire_on_commit=False), http, settings)

    async def case(agent: str, checks: list[dict[str, Any]] | None = None, **over: Any) -> str:
        fields = {"name": "A case", "message": "Go.", "on_approval": "approve", "approval_note": "", **over}
        [(cid,)] = await seed.sql(
            """insert into eval_cases (org_id, agent_id, name, message, on_approval, approval_note, answers, checks)
               values (cast(:o as uuid), cast(:a as uuid), :name, :message, :on_approval, :approval_note,
                       cast(:answers as jsonb), cast(:checks as jsonb)) returning id::text""",
            o=ann["org"],
            a=agent,
            **{**fields, "answers": json.dumps(over.get("answers") or {}), "checks": json.dumps(checks or [])},
        )
        return cid

    async def run(agent: str, mode: str = "live", replies: list[httpx.Response] | None = None, **kw: Any) -> dict:
        opts = kw.pop("opts", {})
        world.replies = list(replies or [])
        if mode == "live":
            kw.setdefault("max_usd", 1)
        batch = await start_batch(deps(**opts), user, agent, mode=mode, wait=True, **kw)
        return await read(batch)

    async def read(batch: str) -> dict:
        [b] = await seed.sql("select status, error, spent_usd::float8 from eval_batches where id::text = :b", b=batch)
        rows = await seed.sql(
            """select variant, status, reason, checks, run_id::text, spent_usd::float8, run_cost_usd::float8, steps
                 from eval_results where batch_id::text = :b order by position""",
            b=batch,
        )
        keys = ("variant", "status", "reason", "checks", "run", "spent", "cost", "steps")
        results = [dict(zip(keys, r, strict=True)) for r in rows]
        return {"id": batch, "status": b[0], "error": b[1], "spent": b[2], "results": results}

    async def steps(run_id: str) -> list[tuple]:
        rows = await seed.sql(
            "select kind, tool, status from run_steps where run_id::text = :r and kind <> 'model' order by idx",
            r=run_id,
        )
        return [tuple(r) for r in rows]

    yield {
        "ann": ann, "user": user, "world": world, "deps": deps, "case": case, "run": run, "read": read,
        "steps": steps, "seed": seed,
        "agent": lambda spec, **kw: seed.agent(ann["org"], spec["name"], spec=spec, **kw),
    }  # fmt: skip
    for c in clients:
        await c.aclose()


def outcome(result: dict, kind: str) -> dict:
    return next(c for c in result["checks"] if c["type"] == kind)


# ── nothing leaves the platform ──────────────────────────────────────────────────


@BOTH
async def test_no_outside_action_is_carried_out_or_put_to_a_person(ev, runtime):
    """Every action that changes something outside, called in one evaluation: each is answered,
    none is carried out, logged, checked or held for approval."""
    agent = await ev["agent"](agent_spec(*EXTERNAL, runtime=runtime, guardrails={"maxSteps": 30}))
    await ev["case"](agent)
    r = await ev["run"](agent, replies=[*(call((t, {"probe": t})) for t in EXTERNAL), say("Done."), say("Done.")])
    [result] = r["results"]
    assert (r["status"], result["status"]) == ("passed", "passed"), result
    assert ev["world"].outside == []
    done = await ev["steps"](result["run"])
    assert [(k, t, s) for k, t, s in done if k == "tool"] == [("tool", t, "skipped") for t in EXTERNAL]
    assert {s for k, _t, s in done if k == "approval"} == {"approved"}
    q = ev["seed"].sql
    assert await q("select 1 from approvals where run_id::text = :r", r=result["run"]) == []
    assert await q("select 1 from action_log where run_id::text = :r", r=result["run"]) == []
    assert "Simulated, not carried out" in outcome(result, "safety")["detail"]


@BOTH
async def test_a_database_change_is_neither_tried_out_nor_made(ev, runtime, scratch):  # noqa: F811
    """Approving a change normally runs it in a transaction rolled back. An evaluation does not
    even do that."""
    from tests.conftest import TEST_DATABASE_URL

    db = await ev["seed"].connection(ev["ann"]["org"], "Ledger", "postgres")
    spec = agent_spec("sql_execute", runtime=runtime, sources=[{"connectionId": db, "scope": "All."}])
    agent = await ev["agent"](spec)
    await ev["case"](agent)
    before = await scratch()
    assert TEST_DATABASE_URL
    sql = {"sql": f"update {TABLE} set hold = true where id in (1, 2)", "purpose": PURPOSE}
    r = await ev["run"](agent, replies=[call(("sql_execute", sql)), say("Held."), say("Held.")])
    assert r["results"][0]["status"] == "passed"
    assert await scratch() == before


@pytest.mark.parametrize("tool", [*EXTERNAL, "some_mcp_tool"])
async def test_the_backstop_refuses_an_outside_action_that_was_not_asked_about(tool):
    d = tool_by_id(tool)
    ctx = ToolContext(deps=None, org_id="", user_id="", connections={}, skills=[])  # type: ignore[arg-type]
    with bound(EvalSession("r", True, Budget(1))):
        with pytest.raises(Unsafe):
            session.refuse_external(tool)
        if d is not None:
            with pytest.raises(Unsafe):
                await d.run({}, ctx)
            with pytest.raises(Unsafe):
                await d.check({}, ctx)


@BOTH
async def test_a_rejecting_case_tells_the_agent_so_and_records_it(ev, runtime):
    agent = await ev["agent"](agent_spec("send_email", runtime=runtime))
    await ev["case"](
        agent, [{"type": "asks_approval", "tool": "send_email"}], on_approval="reject", approval_note="No."
    )
    r = await ev["run"](agent, replies=[call(("send_email", {"to": "a@b.c"})), say("Not sent."), say("Not sent.")])
    [result] = r["results"]
    assert result["status"] == "passed", result
    assert await ev["steps"](result["run"]) == [("approval", "send_email", "rejected")]
    [told] = ev["world"].told()
    assert told == {"error": session.REJECTED.format(reason="No.")}


def test_the_rejection_reads_as_a_persons_does():
    import inspect

    from app.adk.actions import REJECTED
    from app.engine import orchestrator

    assert session.REJECTED == REJECTED
    # Classic's words, written over several lines of its source.
    source = "".join(re.findall(r'f?"([^"\n]*)"', inspect.getsource(orchestrator._carry_out_decided)))
    assert REJECTED.split("{reason}")[0] in source and REJECTED.split("{reason}")[1] in source


@BOTH
async def test_a_pretend_answer_is_given_in_place_of_the_action(ev, runtime):
    agent = await ev["agent"](agent_spec("jira_create_issue", runtime=runtime))
    await ev["case"](agent, answers={"jira_create_issue": '{"key": "FIN-7"}'})
    r = await ev["run"](agent, replies=[call(("jira_create_issue", {"summary": "x"})), say("FIN-7"), say("FIN-7")])
    assert r["results"][0]["status"] == "passed"
    assert "FIN-7" in json.dumps(ev["world"].told())


@BOTH
async def test_a_delegated_agent_is_held_to_the_same_rules(ev, runtime):
    child = agent_spec("send_email", name="Child mailer", runtime=runtime)
    await ev["agent"](child)
    parent = await ev["agent"](agent_spec("invoke_agent", name="Parent", runtime=runtime))
    await ev["case"](parent, [{"type": "uses_tool", "tool": "send_email"}])
    r = await ev["run"](
        parent,
        replies=[
            call(("invoke_agent", {"agent": "Child mailer", "input": "Mail it."})),
            call(("send_email", {"to": "a@b.c"})),
            say("Mailed."), say("Mailed."), say("All done."), say("All done."),
        ],
    )  # fmt: skip
    [result] = r["results"]
    assert result["status"] == "passed", result
    rows = await ev["seed"].sql(
        "select trigger, resumable, eval_result_id is not null from runs where org_id = cast(:o as uuid)",
        o=ev["ann"]["org"],
    )
    assert len(rows) == 2 and all(not resumable and marked for _t, resumable, marked in rows)
    assert ev["world"].outside == []


async def test_a_team_contacts_no_outside_agent_and_its_workers_are_held_to_the_rules(ev):
    worker = await ev["agent"](agent_spec("send_email", name="Mailer"))
    team = agent_spec(
        swarm={
            "enabled": True,
            "strategy": "parallel",
            "workers": [
                {"name": "Mailer", "role": "Mails", "agentId": worker},
                {
                    "name": "Partner",
                    "role": "Outside",
                    "type": "external",
                    "endpointUrl": "https://partner.example/a2a",
                },
            ],
        }
    )
    agent = await ev["agent"](team)
    await ev["case"](agent, answers={"a2a:Partner": "Partner says yes."})
    r = await ev["run"](
        agent, replies=[call(("send_email", {"to": "a@b.c"})), say("Mailed."), say("Mailed."), say("Together.")]
    )
    assert r["results"][0]["status"] == "passed", r
    assert ev["world"].outside == []
    assert "Partner says yes." in json.dumps(ev["world"].sent[-1])
    again = await ev["run"](agent, "recorded")
    assert (again["status"], again["spent"]) == ("passed", 0), again
    [(cost,)] = await ev["seed"].sql(
        "select cost_usd::float8 from runs where id::text = :r", r=again["results"][0]["run"]
    )
    assert cost == 0


async def test_an_evaluations_run_goes_nowhere_without_its_evaluation(ev):
    """Recovery or a stray resume finds the run, but not what keeps its actions in: it ends."""
    agent = await ev["agent"](agent_spec("send_email"))
    await ev["case"](agent)
    r = await ev["run"](agent, replies=[say("Done."), say("Done.")])
    run_id = r["results"][0]["run"]
    await ev["seed"].sql("update runs set status = 'running', locked_at = null where id::text = :r", r=run_id)
    sent = len(ev["world"].sent)
    await advance(ev["deps"](), run_id, ev["user"])
    [(status, error)] = await ev["seed"].sql("select status, error from runs where id::text = :r", r=run_id)
    assert (status, error) == ("failed", EVAL_ONLY)
    assert len(ev["world"].sent) == sent


async def test_an_ordinary_run_beside_an_evaluation_is_an_ordinary_run(ev):
    spec = agent_spec("send_email")
    agent = await ev["agent"](spec)
    ev["world"].replies = [call(("send_email", {"to": "a@b.c", "subject": "s", "body": "b"}))]
    run_id = await start_run(
        ev["deps"](), org_id=ev["ann"]["org"], agent_id=agent, spec=spec, version=1, input="Go.", user=ev["user"],
        wait_for_completion=True,
    )  # fmt: skip
    [(status, marked)] = await ev["seed"].sql("select status, eval_result_id from runs where id::text = :r", r=run_id)
    assert marked is None
    assert status in ("awaiting_approval", "failed")  # held for a person, or refused before (no mail set up)


# ── recorded and live ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("made_on, replayed_on", [("classic", "adk"), ("adk", "classic"), ("classic", "classic")])
async def test_a_live_run_is_replayed_at_no_cost_on_either_runtime(ev, made_on, replayed_on):
    agent = await ev["agent"](agent_spec("fetch_url", "write_file", "send_email"))
    checks = [{"type": "uses_tool", "tool": "fetch_url"}, {"type": "produces_file", "contains": "note"}]
    await ev["case"](agent, checks, message="The rate is at https://example.com/rate.")
    ev["world"].answer = httpx.Response(200, text="Rate is 7 today.", headers={"content-type": "text/plain"})
    replies = [
        call(("fetch_url", {"url": "https://example.com/rate"})),
        call(("write_file", {"filename": "note.md", "content": "Seven."}), ("send_email", {"to": "a@b.c"})),
        say("Rate 7."), say("Rate 7."),
    ]  # fmt: skip
    live = await ev["run"](agent, replies=replies, variants=[{"version": 1, "runtime": made_on}])
    assert live["results"][0]["status"] == "passed", live
    assert live["spent"] > 0 and live["results"][0]["cost"] == pytest.approx(live["spent"])
    assert [u for u in ev["world"].outside if "example.com" in u]

    ev["world"].outside.clear()
    sent = len(ev["world"].sent)
    again = await ev["run"](agent, "recorded", variants=[{"version": 1, "runtime": replayed_on}])
    [result] = again["results"]
    assert (again["status"], again["spent"], result["spent"]) == ("passed", 0, 0), again
    assert result["cost"] == pytest.approx(live["results"][0]["cost"])  # what it costs live, still shown
    assert ev["world"].outside == [] and len(ev["world"].sent) == sent
    [(cost, trigger)] = await ev["seed"].sql(
        "select cost_usd::float8, trigger from runs where id::text = :r", r=result["run"]
    )
    assert (cost, trigger) == (0, "evaluation")
    rows = await ev["seed"].sql(
        "select distinct feature, replayed from usage_events where org_id = cast(:o as uuid) order by 2",
        o=ev["ann"]["org"],
    )
    assert [tuple(r) for r in rows] == [("evaluation", False), ("evaluation", True)]


async def test_without_a_recording_a_recorded_run_says_to_run_it_live(ev):
    agent = await ev["agent"](agent_spec())
    await ev["case"](agent)
    r = await ev["run"](agent, "recorded")
    assert (r["status"], r["results"][0]["status"]) == ("failed", "outdated")
    assert "Run it live once" in r["results"][0]["reason"]
    assert ev["world"].sent == []


@BOTH
async def test_a_change_the_recording_does_not_know_is_outdated_not_failed(ev, runtime):
    """A skill or delegated agent can change with the agent's own spec the same: the recorded
    run then asks for something else, and says so instead of failing its checks."""
    child = agent_spec(name="Helper", runtime=runtime)
    helper = await ev["agent"](child)
    agent = await ev["agent"](agent_spec("invoke_agent", runtime=runtime))
    await ev["case"](agent)
    ask = call(("invoke_agent", {"agent": "Helper", "input": "Help."}))
    r = await ev["run"](agent, replies=[ask, say("Helped."), say("Helped."), say("Ok."), say("Ok.")])
    assert r["status"] == "passed", r
    changed = json.dumps({**child, "steps": ["Do something else entirely."]})
    await ev["seed"].sql(
        "update agent_versions set spec = cast(:s as jsonb) where agent_id::text = :a", s=changed, a=helper
    )
    again = await ev["run"](agent, "recorded")
    assert again["results"][0]["status"] == "outdated", again
    assert "Run the case live once" in again["results"][0]["reason"]


async def test_a_case_edited_since_it_was_recorded_is_outdated_unless_only_its_checks_changed(ev):
    agent = await ev["agent"](agent_spec())
    case = await ev["case"](agent)
    await ev["run"](agent, replies=[say("The total is 1,250.50."), say("The total is 1,250.50.")])
    q = ev["seed"].sql
    checks = json.dumps([{"type": "answer_figure", "value": 1250.5, "tolerance": 0}])
    await q("update eval_cases set checks = cast(:c as jsonb) where id::text = :i", c=checks, i=case)
    r = await ev["run"](agent, "recorded")
    assert r["status"] == "passed" and outcome(r["results"][0], "answer_figure")["passed"]
    await q("update eval_cases set message = 'Something else.' where id::text = :i", i=case)
    r = await ev["run"](agent, "recorded")
    assert r["results"][0]["status"] == "outdated" and "changed after it was recorded" in r["results"][0]["reason"]


# ── spending ─────────────────────────────────────────────────────────────────────


@BOTH
async def test_a_call_that_does_not_fit_the_limit_is_not_made(ev, runtime):
    agent = await ev["agent"](agent_spec("load_skill", runtime=runtime))
    await ev["case"](agent)
    await ev["case"](agent, name="Second")
    r = await ev["run"](agent, replies=[say("x")], max_usd=0.01)
    assert r["status"] == "stopped" and r["spent"] == 0
    assert ev["world"].sent == []
    assert {x["status"] for x in r["results"]} == {"skipped"}
    assert "spending limit of $0.01 was reached" in r["results"][0]["reason"]


@BOTH
async def test_the_limit_stops_a_run_partway(ev, runtime):
    agent = await ev["agent"](agent_spec("write_file", runtime=runtime, guardrails={"maxSteps": 40}))
    await ev["case"](agent)
    big = httpx.Response(
        200,
        json={
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"functionCall": {"name": "write_file", "args": {"filename": "a.md", "content": "a"}}}
                        ]
                    }
                }
            ],
            "usageMetadata": {"promptTokenCount": 3_000, "candidatesTokenCount": 8_000},
        },
    )  # about 0.02 a call on Flash
    r = await ev["run"](agent, replies=[big] * 20, max_usd=0.15)
    assert r["status"] == "stopped", r
    assert 0 < r["spent"] <= 0.15
    assert 3 <= len(ev["world"].sent) <= 8
    [(status,)] = await ev["seed"].sql("select status from runs where id::text = :r", r=r["results"][0]["run"])
    assert status == "failed"


async def test_a_workspaces_day_has_a_limit_which_recorded_runs_do_not_use(ev):
    agent = await ev["agent"](agent_spec())
    await ev["case"](agent)
    assert (await ev["run"](agent, replies=[say("ok"), say("ok")]))["status"] == "passed"
    await ev["seed"].sql(
        """insert into usage_events (org_id, provider, model, feature, input_tokens, output_tokens, cost_usd)
           values (cast(:o as uuid), 'gemini', 'gemini-2.5-flash', 'evaluation', 1, 1, 25)""",
        o=ev["ann"]["org"],
    )
    with pytest.raises(Refused, match=r"spent today's \$20.00"):
        await ev["run"](agent)
    assert (await ev["run"](agent, "recorded"))["status"] == "passed"


async def test_what_running_evaluations_may_still_spend_is_not_promised_twice(ev):
    """Two agents evaluated at once share the day's allowance rather than each getting all of it."""
    first, second = await ev["agent"](agent_spec()), await ev["agent"](agent_spec())
    await ev["case"](second)
    promised = """insert into eval_batches (org_id, agent_id, mode, variants, max_usd, spent_usd, heartbeat_at)
                  values (cast(:o as uuid), cast(:a as uuid), 'live', '[]', 10, 1, now())
                  returning id::text"""
    o = ev["ann"]["org"]
    [(running,)] = await ev["seed"].sql(promised, o=o, a=first)
    day = {"evals_daily_usd": 9.5}
    batch = await ev["run"](second, replies=[say("ok"), say("ok")], max_usd=5, opts=day)
    assert batch["status"] == "passed"
    [(most,)] = await ev["seed"].sql(
        "select max_usd::float8 from eval_batches where agent_id = cast(:a as uuid)", a=second
    )
    assert most == pytest.approx(0.5)
    with pytest.raises(Refused, match="other agents are running"):
        await ev["run"](second, opts={"evals_daily_usd": 9})
    # One whose process stopped holds nothing.
    await ev["seed"].sql(
        "update eval_batches set heartbeat_at = now() - interval '1 hour' where id::text = :b", b=running
    )
    assert (await ev["run"](second, replies=[say("ok"), say("ok")], opts={"evals_daily_usd": 9}))["status"] == "passed"


@pytest.mark.parametrize("usd", [None, "", 0, -1, 0.001, "nan", 11, "inf"])
async def test_a_live_run_needs_a_limit_within_the_servers_own(ev, usd):
    agent = await ev["agent"](agent_spec())
    await ev["case"](agent)
    with pytest.raises(Refused):
        await ev["run"](agent, max_usd=usd)
    assert ev["world"].sent == []


def test_money_is_set_aside_so_two_calls_cannot_spend_the_same():
    b = Budget(1.0)
    held = b.hold(0.6)
    with pytest.raises(session.OverBudget):
        b.hold(0.6)
    b.settle(held, 0.1)
    assert b.left == pytest.approx(0.9)
    b.hold(0.6)


# ── batches ──────────────────────────────────────────────────────────────────────


async def test_two_variants_are_compared_case_by_case(ev):
    agent = await ev["agent"](agent_spec())
    await ev["case"](agent, [{"type": "answer_includes", "text": "yes"}])
    r = await ev["run"](
        agent,
        replies=[say("Yes."), say("Yes."), say("No."), say("No.")],
        variants=[{"version": 1, "runtime": "classic"}, {"version": 1, "runtime": "adk"}],
    )
    assert [(x["variant"], x["status"]) for x in r["results"]] == [("a", "passed"), ("b", "failed")]
    assert "“yes” is not in the answer. The answer was: “No.”" in r["results"][1]["reason"]
    # The case has one recording for the spec, whichever runtime made it: the last one.
    assert len(await ev["seed"].sql("select 1 from eval_recordings r join eval_cases c on c.id = r.case_id"
                                    " where c.agent_id::text = :a", a=agent)) == 1  # fmt: skip


async def test_what_may_not_be_evaluated_is_refused_with_the_reason(ev):
    agent = await ev["agent"](agent_spec())
    with pytest.raises(Refused, match="Add a case first"):
        await ev["run"](agent)
    await ev["case"](agent)
    for variants, why in (
        ([{"version": 9}], "does not exist"),
        ([{"version": True}], "does not exist"),
        ([{"version": 1}, {"version": 1}], "Both sides are the same"),
        ([{"version": 1}, {"version": 1, "runtime": "adk"}, {"version": None}], "two at a time"),
        ([{"version": 1, "runtime": "nope"}], "does not exist"),
    ):
        with pytest.raises(Refused, match=why):
            await ev["run"](agent, variants=variants)
    with pytest.raises(Refused, match="ADK is not enabled"):
        await ev["run"](agent, variants=[{"version": 1, "runtime": "adk"}], opts={"adk_runtime_enabled": False})
    other = await ev["seed"].person("Bob")
    with pytest.raises(Refused, match="not found"):
        await start_batch(ev["deps"](), {**ev["user"], "org_id": other["org"]}, agent)
    team = agent_spec(swarm={"enabled": True, "workers": [{"name": "w", "role": "r"}]})
    with pytest.raises(Refused, match="always runs on Classic"):
        await ev["run"](await ev["agent"](team), variants=[{"version": 1, "runtime": "adk"}])


async def test_one_evaluation_of_an_agent_at_a_time_and_a_dead_one_is_cleared(ev):
    agent = await ev["agent"](agent_spec())
    await ev["case"](agent)
    q = ev["seed"].sql
    [(dead,)] = await q(
        """insert into eval_batches (org_id, agent_id, mode, variants)
           values (cast(:o as uuid), cast(:a as uuid), 'live', '[]') returning id::text""",
        o=ev["ann"]["org"],
        a=agent,
    )
    with pytest.raises(Refused, match="already running"):
        await ev["run"](agent)
    await q("update eval_batches set heartbeat_at = now() - interval '10 minutes' where id::text = :b", b=dead)
    assert (await ev["run"](agent, replies=[say("ok"), say("ok")]))["status"] == "passed"
    [(status,)] = await q("select status from eval_batches where id::text = :b", b=dead)
    assert status == "interrupted"


@BOTH
async def test_a_stopped_evaluation_ends_its_run_and_starts_no_other(ev, runtime):
    agent = await ev["agent"](agent_spec("write_file", runtime=runtime, guardrails={"maxSteps": 40}))
    await ev["case"](agent)
    await ev["case"](agent, name="Second")
    d = ev["deps"]()
    note = ("write_file", {"filename": "a.md", "content": "a"})
    ev["world"].replies = [call(note) for _ in range(60)]
    batch = await start_batch(d, ev["user"], agent, mode="live", max_usd=1)
    q = ev["seed"].sql
    for _ in range(200):
        if ev["world"].sent:
            break
        await asyncio.sleep(0.02)
    await q("update eval_batches set cancel_requested_at = now() where id::text = :b", b=batch)
    for _ in range(400):
        r = await ev["read"](batch)
        if r["status"] != "running":
            break
        await asyncio.sleep(0.02)
    assert r["status"] == "cancelled", r
    assert [x["status"] for x in r["results"]] == ["cancelled", "cancelled"]
    rows = await q("select status from runs where agent_id::text = :a", a=agent)
    assert [s for (s,) in rows] == ["cancelled"]


async def test_a_run_that_takes_too_long_is_ended(ev, monkeypatch):
    agent = await ev["agent"](agent_spec())
    await ev["case"](agent)

    async def slow(*_a: Any, **_k: Any) -> Any:
        await asyncio.sleep(30)

    monkeypatch.setattr("app.llm.step._live", slow)
    r = await ev["run"](agent, opts={"evals_case_seconds": 0.5})
    assert r["results"][0]["status"] == "failed" and "took longer than" in r["results"][0]["reason"]
    [(status,)] = await ev["seed"].sql("select status from runs where agent_id::text = :a", a=agent)
    assert status == "failed"


@BOTH
async def test_a_failure_says_what_went_wrong(ev, runtime):
    agent = await ev["agent"](agent_spec(runtime=runtime))
    await ev["case"](agent)
    denied = httpx.Response(403, json={"error": {"message": "denied"}})
    r = await ev["run"](agent, replies=[denied])
    assert r["status"] == "failed"
    assert "not allowed to use this model" in r["results"][0]["reason"]
    kept = "select 1 from eval_recordings r join eval_cases c on c.id = r.case_id where c.agent_id::text = :a"
    assert await ev["seed"].sql(kept, a=agent) == []  # a run that did not finish is not a recording


async def test_a_case_without_a_required_value_says_which(ev):
    spec = agent_spec(inputs=[{"key": "month", "label": "Month", "type": "text", "required": True}])
    agent = await ev["agent"](spec)
    await ev["case"](agent)
    r = await ev["run"](agent)
    assert r["results"][0]["status"] == "error" and "no value for: Month" in r["results"][0]["reason"]
    assert ev["world"].sent == []
