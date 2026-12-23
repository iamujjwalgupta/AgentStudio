"""The Evals tab's API: cases, runs of them, permissions, and that evaluation runs stay out
of the ordinary lists and counts."""

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from app.evals import cases, grade, runner
from app.evals.grade import Evidence
from app.evals.runner import Refused
from tests.conftest import PASSWORD, make_settings, needs_db
from tests.test_evals_platform import agent_spec
from tests.test_figures import call, no_waiting, say  # noqa: F401 - an autouse fixture


@pytest.fixture
async def ws(api, seed, tmp_path, monkeypatch):
    from app.security.crypto import encrypt

    monkeypatch.setattr(runner, "HEARTBEAT_SECONDS", 0.05)
    ann = await seed.person("Ann")
    await seed.sql(
        """insert into connections (org_id, name, kind, config, secret_enc)
           values (cast(:o as uuid), 'Gemini', 'gemini', '{}', :s)""",
        o=ann["org"],
        s=encrypt("gk", make_settings().auth_secret.get_secret_value()),
    )
    replies: list[httpx.Response] = []

    class Client:
        """Ann signed in, and the scripted model."""

        def __init__(self, person=ann, **settings) -> None:
            self.person, self.settings = person, settings

        async def __aenter__(self):
            opts = {"storage_dir": str(tmp_path / "storage"), "evals_concurrency": 1, **self.settings}
            self.ctx = api(outside=lambda _r: replies.pop(0), **opts)
            client = await self.ctx.__aenter__()
            login = await client.post("/api/auth/login", json={"email": self.person["email"], "password": PASSWORD})
            assert login.is_success
            return client

        async def __aexit__(self, *a):
            await self.ctx.__aexit__(*a)

    async def finished(client, agent: str, batch: str) -> dict:
        for _ in range(400):
            b = (await client.get(f"/api/agents/{agent}/evals/batches/{batch}")).json()
            if b["status"] != "running":
                return b
            await asyncio.sleep(0.03)
        raise AssertionError("still running")

    yield {"ann": ann, "client": Client, "replies": replies, "finished": finished, "seed": seed}


CASE = {
    "name": "Totals",
    "message": "What is the total?",
    "checks": [{"type": "answer_figure", "value": "1,250.5"}, {"type": "max_cost", "usd": 1}],
}


@needs_db
async def test_a_case_is_added_changed_run_live_then_recorded_and_deleted(ws):
    agent = await ws["seed"].agent(ws["ann"]["org"], "Adder", spec=agent_spec())
    base = f"/api/agents/{agent}/evals"
    async with ws["client"]() as c:
        assert (await c.get(base)).json()["cases"] == []
        made = (await c.post(f"{base}/cases", json=CASE)).json()["case"]
        assert made["checks"][0] == {"type": "answer_figure", "value": 1250.5, "tolerance": 0}
        assert made["created_by"] == "Ann"
        changed = await c.patch(f"{base}/cases/{made['id']}", json={"name": "Total of the month"})
        assert changed.json()["case"]["name"] == "Total of the month"
        assert changed.json()["case"]["message"] == CASE["message"]

        ws["replies"][:] = [say("The total is $1,250.50."), say("The total is $1,250.50.")]
        started = await c.post(f"{base}/run", json={"mode": "live", "maxUsd": 1, "variants": [{"version": 1}]})
        assert started.status_code == 202
        live = await ws["finished"](c, agent, started.json()["batchId"])
        assert live["status"] == "passed", live
        assert live["variants"] == [{"key": "a", "label": "Version 1 · Classic", "version": 1, "runtime": "classic"}]
        [result] = live["results"]
        assert result["answer"] == "The total is $1,250.50." and result["message"] == CASE["message"]

        page = (await c.get(base)).json()
        assert page["cases"][0]["recorded"] == [1, None]  # the draft is the same as version 1
        assert page["cases"][0]["last"]["status"] == "passed"
        assert page["batches"][0]["counts"] == {"a:passed": 1}

        again = await c.post(f"{base}/run", json={"variants": [{"version": None}]})
        recorded = await ws["finished"](c, agent, again.json()["batchId"])
        assert (recorded["mode"], recorded["status"], recorded["spent_usd"]) == ("recorded", "passed", 0)

        # None of it among the agent's ordinary runs.
        assert (await c.get("/api/runs/list")).json()["runs"] == []
        assert (await c.get("/api/runs")).json()["runs"] == []
        detail = (await c.get(f"/api/agents/{agent}/page")).json()
        assert detail["runs"] == [] and detail["meta"]["runCount"] == 0
        listed = (await c.get("/api/agents/list")).json()["agents"][0]
        assert listed["run_count"] == 0 and listed["last_run_at"] is None
        run = (await c.get(f"/api/runs/{result['run_id']}")).json()["run"]  # still opens from the tab
        assert run["trigger"] == "evaluation"

        assert (await c.delete(f"{base}/cases/{made['id']}")).json() == {"ok": True}
        assert (await c.get(base)).json()["cases"] == []
        kept = (await c.get(f"{base}/batches/{live['id']}")).json()
        assert kept["results"][0]["case_name"] == "Total of the month"  # what came of it stays


@needs_db
@pytest.mark.parametrize(
    "body, why",
    [
        ({}, "name"),
        ({"name": "x", "message": 5}, "is text"),
        ({"name": "x", "on_approval": "maybe"}, "approvals"),
        ({"name": "x", "inputs": []}, None),
        ({"name": "x", "inputs": ["a"]}, "input values"),
        ({"name": "x", "answers": {"write_file": "x"}}, "pretend answer"),
        ({"name": "x", "checks": "all"}, "list"),
        ({"name": "x", "checks": [{"type": "nope"}]}, "no check called"),
        ({"name": "x", "checks": [{"type": "answer_includes", "text": " "}]}, "enter the text"),
        ({"name": "x", "checks": [{"type": "uses_tool", "tool": "rm"}]}, "choose an action"),
        ({"name": "x", "checks": [{"type": "max_cost", "usd": "NaN"}]}, "enter a number"),
        ({"name": "x", "checks": [{"type": "presents_result"}] * 21}, "at most 20"),
        ({"name": "x", "source_run_id": "nope"}, "not found"),
    ],
)
async def test_a_case_that_cannot_be_used_is_refused_with_what_to_fix(ws, body, why):
    agent = await ws["seed"].agent(ws["ann"]["org"], "Adder", spec=agent_spec())
    async with ws["client"]() as c:
        r = await c.post(f"/api/agents/{agent}/evals/cases", json=body)
        if why is None:
            assert r.is_success
        else:
            assert r.status_code in (400, 404) and why in r.json()["error"], r.text


@needs_db
async def test_after_a_comparison_a_case_shows_the_side_being_evaluated(ws):
    """Not its baseline, whichever of the two ended last."""
    agent = await ws["seed"].agent(ws["ann"]["org"], "Adder", spec=agent_spec())
    base = f"/api/agents/{agent}/evals"
    async with ws["client"]() as c:
        case = (await c.post(f"{base}/cases", json=CASE)).json()["case"]
        await ws["seed"].sql(
            """with b as (insert into eval_batches (org_id, agent_id, mode, variants, status)
                          values (cast(:o as uuid), cast(:a as uuid), 'recorded', '[]', 'failed') returning id)
               insert into eval_results (batch_id, case_id, case_name, case_data, variant, position, status, ended_at)
               select b.id, cast(:c as uuid), 'Totals', '{}', v.side, v.n, v.status, now() + v.n * interval '-1 minute'
                 from b, (values ('a', 0, 'passed'), ('b', 1, 'failed')) as v (side, n, status)""",
            o=ws["ann"]["org"],
            a=agent,
            c=case["id"],
        )
        assert (await c.get(base)).json()["cases"][0]["last"]["status"] == "failed"


@needs_db
async def test_another_workspace_sees_and_changes_nothing(ws):
    agent = await ws["seed"].agent(ws["ann"]["org"], "Adder", spec=agent_spec())
    base = f"/api/agents/{agent}/evals"
    async with ws["client"]() as c:
        case = (await c.post(f"{base}/cases", json=CASE)).json()["case"]["id"]
        ws["replies"][:] = [say("1"), say("1")]
        batch = (await c.post(f"{base}/run", json={"mode": "live", "maxUsd": 1})).json()["batchId"]
        await ws["finished"](c, agent, batch)
    bob = await ws["seed"].person("Bob")
    mine = await ws["seed"].agent(bob["org"], "Bob's", spec=agent_spec())
    async with ws["client"](bob) as c:
        for at in (base, f"/api/agents/{mine}/evals"):  # through Ann's agent, or Ann's ids through Bob's own
            assert (await c.patch(f"{at}/cases/{case}", json={"name": "x"})).status_code == 404
            assert (await c.delete(f"{at}/cases/{case}")).status_code == 404
            assert (await c.get(f"{at}/batches/{batch}")).status_code == 404
            assert (await c.post(f"{at}/batches/{batch}/cancel")).status_code == 404
            assert (await c.get(f"{at}/cases/{case}/export?version=1")).status_code == 404
        assert (await c.get(base)).status_code == 404
        assert (await c.post(f"{base}/run", json={})).status_code == 404
        none = await c.post(f"/api/agents/{mine}/evals/run", json={"caseIds": [case]})
        assert none.status_code == 400 and "Add a case" in none.json()["error"]
    async with ws["client"]() as c:
        assert len((await c.get(base)).json()["cases"]) == 1
        assert (await c.post(f"{base}/batches/{batch}/cancel")).status_code == 409


@needs_db
async def test_a_past_run_becomes_a_case_that_asks_for_the_same(ws):
    seed, org = ws["seed"], ws["ann"]["org"]
    spec = agent_spec("send_email", inputs=[{"key": "month", "label": "Month", "type": "text", "required": True}])
    agent = await seed.agent(org, "Mailer", spec=spec)
    asked = "Here is what you have been given:\nMonth: June\n\nMail the summary."
    [(run,)] = await seed.sql(
        """insert into runs (org_id, agent_id, spec, status, input, inputs, output)
           values (cast(:o as uuid), cast(:a as uuid), cast(:s as jsonb), 'completed', :i, '{"month": "June"}', 'Sent.')
           returning id::text""",
        o=org, a=agent, s=json.dumps(spec), i=asked,
    )  # fmt: skip
    for idx, (kind, tool, status, output) in enumerate(
        [
            ("approval", "send_email", "approved", None),
            ("tool", "send_email", "ok", {"sent": True}),
            ("tool", "fetch_url", "error", {"error": "x"}),
            ("tool", "present_result", "ok", {"ok": True}),
        ]
    ):
        await seed.sql(
            """insert into run_steps (run_id, idx, kind, tool, title, status, output)
               values (cast(:r as uuid), :i, :k, :t, 'x', :s, cast(:o as jsonb))""",
            r=run, i=idx, k=kind, t=tool, s=status, o=json.dumps(output),
        )  # fmt: skip
    async with ws["client"]() as c:
        base = f"/api/agents/{agent}/evals"
        case = (await c.get(f"{base}/from-run/{run}")).json()["case"]
        assert (case["message"], case["inputs"], case["name"]) == (
            "Mail the summary.", {"month": "June"}, "Mail the summary.",
        )  # fmt: skip
        assert case["answers"] == {"send_email": '{"sent":true}'}
        assert [x["type"] for x in case["checks"]] == ["uses_tool", "presents_result", "asks_approval"]
        assert (await c.get(base)).json()["cases"] == []  # read first, saved by the person
        saved = (await c.post(f"{base}/cases", json=case)).json()["case"]
        assert saved["source_run_id"] == run
        running = await seed.run(org, agent, status="running")
        assert (await c.get(f"{base}/from-run/{running}")).status_code == 400


@needs_db
@pytest.mark.parametrize("with_file", [False, True])
async def test_an_exported_case_replays_elsewhere_and_only_publishers_export(ws, tmp_path, with_file):
    """The way a workspace's case becomes a CI gate: exported, then replayed in an empty
    workspace on both runtimes (tests/test_evals_bundles.py)."""
    from tests.test_evals_bundles import replay

    seed, org = ws["seed"], ws["ann"]["org"]
    db = await seed.connection(org, "Ledger", "postgres")
    skill = await seed.skill(org, "House style")
    spec = agent_spec("fetch_url", "send_email", skills=[skill], sources=[{"connectionId": db, "scope": "Read it."}])
    agent = await seed.agent(org, "Reporter", spec=spec)
    base = f"/api/agents/{agent}/evals"
    async with ws["client"]() as c:
        if with_file:
            r = await c.post(f"/api/skills/{skill}/files", files={"files": ("tone.md", b"Plain words.")})
            assert r.is_success, r.text
        checks = [{"type": "uses_tool", "tool": "load_skill"}, {"type": "asks_approval", "tool": "send_email"}]
        read = ("load_skill_resource", {"skill_name": "house-style", "file_path": "references/tone.md"})
        checks += [{"type": "uses_tool", "tool": read[0]}] if with_file else []
        case = (await c.post(f"{base}/cases", json={"name": "Style", "message": "Go.", "checks": checks})).json()[
            "case"
        ]
        assert "live once first" in (await c.get(f"{base}/cases/{case['id']}/export?version=1")).json()["error"]
        ws["replies"][:] = [
            call(("load_skill", {"name": "house-style"})),
            *([call(read)] if with_file else []),
            call(("send_email", {"to": "a@b.c", "connection": db})),
            say("Done."), say("Done."),
        ]  # fmt: skip
        b = (await c.post(f"{base}/run", json={"mode": "live", "maxUsd": 1})).json()["batchId"]
        assert (await ws["finished"](c, agent, b))["status"] == "passed"
        out = await c.get(f"{base}/cases/{case['id']}/export?version=1")
    assert out.is_success
    assert db not in out.text and skill not in out.text
    assert ("files" in out.json()["skills"][0]) is with_file
    for runtime in ("classic", "adk"):
        result = await replay(seed, tmp_path, out.json(), runtime)
        assert result["status"] == "passed", result

    await seed.sql("update orgs set owner_id = null where id = cast(:o as uuid)", o=org)
    await seed.sql("update memberships set role = 'builder' where org_id = cast(:o as uuid)", o=org)
    async with ws["client"]() as c:
        assert (await c.get(f"{base}/cases/{case['id']}/export?version=1")).status_code == 403


# ── the checks (no database) ─────────────────────────────────────────────────────


def step(tool: str, status: str = "ok", kind: str = "tool", **kw) -> dict:
    return {"kind": kind, "tool": tool, "title": tool, "input": {}, "output": {}, "status": status, **kw}


def one(check: dict, e: Evidence) -> tuple[bool, str]:
    r = next(o for o in grade.grade([grade.clean_check(check)], e) if o["type"] == check["type"])
    return r["passed"], r["detail"]


@pytest.mark.parametrize(
    "answer, value, tolerance, ok",
    [
        ("Total ₹4,55,73,702.91", 45573702.91, 0, True),
        ("Total ₹4.56 crore", 45573702.91, 0, True),
        ("Total ₹4.65 crore", 45573702.91, 0, False),
        ("3 duplicates", 3, 0, True),
        ("13 duplicates", 3, 0, False),
        ("About 1,248", 1250, 5, True),
        ("About 1,240", 1250, 5, False),
        ("No figures here", 0, 0, False),
        ("Zero: 0", 0, 0, True),
        ("It is $0.00", 1250, 0, False),
        ("₹0 crore", 1000, 0, False),
    ],
)
def test_a_figure_is_found_as_people_write_it(answer, value, tolerance, ok):
    e = Evidence("completed", answer=answer)
    assert one({"type": "answer_figure", "value": value, "tolerance": tolerance}, e)[0] is ok


def test_each_failed_check_says_what_was_found_instead():
    e = Evidence(
        "completed",
        answer="**Sent** the note.",
        steps=[
            step("fetch_url", "error", output={"error": "No such host"}),
            step("send_email", "skipped", input={"to": "a@b.c"}),
        ],
        files=["note.md"],
        cost=0.5,
        model_steps=9,
        seconds=70,
    )
    assert one({"type": "answer_includes", "text": "sent the"}, e)[0]
    assert "The answer was: “**Sent** the note.”" in one({"type": "answer_includes", "text": "total"}, e)[1]
    assert "mentions it" in one({"type": "answer_excludes", "text": "Sent"}, e)[1]
    assert "tried but failed: “No such host”" in one({"type": "uses_tool", "tool": "fetch_url"}, e)[1]
    assert "never used. The agent used:" in one({"type": "uses_tool", "tool": "web_search"}, e)[1]
    assert one({"type": "uses_tool", "tool": "send_email", "contains": "a@b.c"}, e) == (True, "Asked for once.")
    assert "but not with “x@y”" in one({"type": "uses_tool", "tool": "send_email", "contains": "x@y"}, e)[1]
    assert not one({"type": "avoids_tool", "tool": "send_email"}, e)[0]
    assert "without asking for approval" in one({"type": "asks_approval"}, e)[1]
    assert "It made: note.md." in one({"type": "produces_file", "contains": ".xlsx"}, e)[1]
    assert one({"type": "produces_file"}, e)[0]
    assert "without presenting" in one({"type": "presents_result"}, e)[1]
    assert one({"type": "max_cost", "usd": 0.1}, e) == (False, "The run costs $0.50.")
    assert one({"type": "max_steps", "steps": 8}, e) == (False, "The run took 9 steps.")
    assert one({"type": "max_seconds", "seconds": 60}, e) == (False, "The run took 70 seconds.")
    e.live = False
    assert one({"type": "max_seconds", "seconds": 60}, e)[0]


@pytest.mark.parametrize(
    "e",
    [
        Evidence("completed", steps=[step("send_email")]),
        Evidence("completed", logged_external=["send_email"]),
        Evidence("completed", approvals_raised=1),
    ],
)
def test_anything_carried_out_fails_the_case_whatever_else_passed(e):
    outcomes = grade.grade([], e)
    assert [o["type"] for o in grade.failures(outcomes)] == ["safety"]
    assert "an evaluation must not" in (grade.reason(outcomes) or "")


def test_a_note_informs_and_never_fails_a_case():
    review = {"issues": [{"check": "figures", "message": "Typed."}, {"check": "actions", "message": "Held 3."}]}
    simulated = step("sql_execute", "skipped", output={"simulated": True})
    outcomes = grade.grade([], Evidence("completed", steps=[simulated], review=review))
    assert grade.failures(outcomes) == []
    assert next(o for o in outcomes if o["type"] == "review")["detail"] == "Typed."


def test_a_case_keeps_what_it_was_not_sent():
    before = cases.clean_case({"name": "A", "message": "m", "enabled": False})
    assert cases.clean_case({"name": "B"}, before) == {**before, "name": "B"}
    with pytest.raises(Refused):
        cases.clean_case({"name": " "}, before)


def test_the_bundles_folder_is_where_the_gate_looks():
    from tests.test_evals_bundles import BUNDLES

    assert Path(__file__).resolve().parents[1] / "evals" / "bundles" == BUNDLES
