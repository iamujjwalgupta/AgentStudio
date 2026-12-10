"""The action log on the classic engine (Phase 1b stage 3, ACTION_LOG_ENABLED).

A run is stopped where the process could die (Deps.fault raises Crash, which nothing in
the engine catches), then resumed by a fresh advance() from what the database holds, as a
second worker would after the lease ran out: never from what the first one had in memory.

A call that may already have happened and cannot be repeated (class D: sql_execute, and the
outbound actions) is never repeated, and the run fails closed (Phase 1b Decision 2). Since
stage 4, write_file, present_result and invoke_agent find the row they already made by the
call's action key and carry on (C-int). A call already recorded is answered from the log. The
resumed turn carries on under the ids the model gave."""

import asyncio
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.engine.actions import idempotency_key
from app.engine.context import Deps
from app.engine.orchestrator import advance, resume_after_approvals, start_run
from app.tools.classes import CLASSES, ToolClass
from tests.conftest import make_settings, needs_db
from tests.test_figures import call, say
from tests.test_held_actions import PURPOSE, TABLE, no_waiting, scratch  # noqa: F401 - fixtures

pytestmark = needs_db

NOTE = {"filename": "note.md", "content": "Nothing to hold this week."}
WRITER = {
    "name": "Note writer",
    "steps": ["Write the note."],
    "sources": [],
    "tools": [{"id": "write_file", "gate": "auto"}],
    "inputs": [],
    "output": {"format": "Short answer", "instructions": ""},
    "guardrails": {"maxSteps": 10},
}


class Crash(BaseException):
    """The process dying: not an error the engine handles."""


def crash_at(point: str) -> Callable[[str], None]:
    def fault(at: str) -> None:
        if at == point:
            raise Crash(at)

    return fault


class Model:
    """The stood-in model: scripted replies, and every request it was sent."""

    def __init__(self, *replies: httpx.Response) -> None:
        self.replies = list(replies)
        self.sent: list[dict] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.sent.append(json.loads(req.content))
        return self.replies.pop(0) if self.replies else httpx.Response(500, json={"error": {"message": "unscripted"}})

    def told(self, n: int) -> Any:
        """The answer to a call given to the model in request n."""
        return self.sent[n]["contents"][-1]["parts"][0]["functionResponse"]["response"]


@pytest.fixture
async def ws(seed, tmp_path):
    from app.security.crypto import encrypt

    ann = await seed.person("Ann")
    secret = make_settings().auth_secret.get_secret_value()
    await seed.sql(
        """insert into connections (org_id, name, kind, config, secret_enc)
           values (cast(:o as uuid), 'Gemini', 'gemini', '{}', :s)""",
        o=ann["org"],
        s=encrypt("gk", secret),
    )
    sessions = async_sessionmaker(seed.engine, expire_on_commit=False)
    clients: list[httpx.AsyncClient] = []

    def deps(model: Model, *, on: bool = True, fault: Callable[[str], None] | None = None, **opts: Any) -> Deps:
        http = httpx.AsyncClient(transport=httpx.MockTransport(model))
        clients.append(http)
        settings = make_settings(action_log_enabled=on, storage_dir=str(tmp_path / "storage"), **opts)
        return Deps(sessions, http, settings, fault=fault)

    async def start(spec: dict, model: Model, **kw: Any) -> str:
        agent = await seed.agent(ann["org"], spec["name"], spec=spec)
        run_ids: list[str] = []

        async def go() -> None:
            run_ids.append(
                await start_run(
                    deps(model, **kw),
                    org_id=ann["org"],
                    agent_id=agent,
                    spec=spec,
                    version=1,
                    input="Go.",
                    user=user,
                    wait_for_completion=True,
                )
            )

        try:
            await go()
        except Crash:
            # The run was recorded before it crashed: the latest run of this agent.
            [(rid,)] = await seed.sql(
                "select id::text from runs where agent_id = cast(:a as uuid) order by started_at desc limit 1", a=agent
            )
            run_ids.append(rid)
            raise Crash(rid) from None
        return run_ids[0]

    async def row(run_id: str) -> dict:
        [(status, error, output, state)] = await seed.sql(
            "select status, error, output, state from runs where id = cast(:r as uuid)", r=run_id
        )
        return {"status": status, "error": error, "output": output, "state": state}

    async def log(run_id: str) -> list[tuple]:
        return await seed.sql(
            "select tool, tool_call_id, idempotency_key, state from action_log where run_id = cast(:r as uuid)",
            r=run_id,
        )

    async def steps(run_id: str) -> list[tuple]:
        return [
            tuple(r)
            for r in await seed.sql(
                "select kind, tool, title, status from run_steps where run_id = cast(:r as uuid) order by idx",
                r=run_id,
            )
        ]

    async def files(run_id: str) -> int:
        [(n,)] = await seed.sql("select count(*) from documents where run_id = cast(:r as uuid)", r=run_id)
        return n

    async def lease_runs_out(run_id: str) -> None:
        await seed.sql("update runs set locked_at = null where id = cast(:r as uuid)", r=run_id)

    async def decide(run_id: str, status: str = "approved") -> None:
        await seed.sql(
            "update approvals set status = :s, decided_at = now()"
            " where run_id = cast(:r as uuid) and status = 'pending'",
            s=status,
            r=run_id,
        )

    user = {"id": ann["id"], "name": "Ann"}
    yield {
        "ann": ann,
        "user": user,
        "deps": deps,
        "start": start,
        "row": row,
        "log": log,
        "steps": steps,
        "files": files,
        "lease_runs_out": lease_runs_out,
        "decide": decide,
        "seed": seed,
        "storage": str(tmp_path / "storage"),
    }
    for c in clients:
        await c.aclose()


async def crashed(ws: dict, spec: dict, model: Model, point: str) -> str:
    with pytest.raises(Crash) as e:
        await ws["start"](spec, model, fault=crash_at(point))
    return str(e.value)


def saved_call(state: dict) -> dict:
    """The call the saved state holds open: the model's last reply, with no answer yet."""
    last = state["messages"][-1]
    assert last["role"] == "assistant" and "turn" in state
    [use] = [b for b in last["content"] if b.get("type") == "tool_use"]
    return use


def answered_ids(state: dict) -> list[str]:
    return [
        r["tool_use_id"]
        for m in state["messages"]
        if m["role"] == "user" and isinstance(m["content"], list)
        for r in m["content"]
    ]


UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def same_shape(sent: list[dict]) -> str:
    return UUID.sub("<id>", json.dumps([r["contents"] for r in sent], sort_keys=True))


# --- switched off, nothing changes; switched on, an ordinary run is the same run ---------


async def test_a_run_is_the_same_with_the_log_on_or_off(ws):
    script = (call(("write_file", NOTE)), say("Wrote the note."), say("Wrote the note."))
    off, on = Model(*script), Model(*script)
    run_off = await ws["start"](WRITER, off, on=False)
    run_on = await ws["start"](WRITER, on, on=True)

    for run_id in (run_off, run_on):
        r = await ws["row"](run_id)
        assert (r["status"], r["output"], "turn" in r["state"]) == ("completed", "Wrote the note.", False)
        assert await ws["files"](run_id) == 1
    assert await ws["steps"](run_off) == await ws["steps"](run_on)
    assert same_shape(off.sent) == same_shape(on.sent), "the model is sent the same conversation"

    assert await ws["log"](run_off) == []
    state = (await ws["row"](run_on))["state"]
    [(tool, call_id, key, status)] = await ws["log"](run_on)
    assert (tool, status, key) == ("write_file", "done", idempotency_key(run_on, call_id))
    assert call_id in answered_ids(state), "logged under the id the model gave"


# --- interrupted runs ----------------------------------------------------------------------


async def test_interrupted_before_the_call_started_it_carries_on_and_runs_it_once(ws):
    model = Model(call(("write_file", NOTE)), say("Wrote the note."), say("Wrote the note."))
    run_id = await crashed(ws, WRITER, model, "before_intended")

    held = await ws["row"](run_id)
    assert held["status"] == "running" and await ws["files"](run_id) == 0
    use = saved_call(held["state"])
    assert await ws["log"](run_id) == []
    asked = len(model.sent)

    await ws["lease_runs_out"](run_id)
    await advance(ws["deps"](model), run_id, ws["user"])

    done = await ws["row"](run_id)
    assert done["status"] == "completed" and await ws["files"](run_id) == 1
    # Carried on from the saved turn: the model was not asked again what to do, only told.
    assert len(model.sent) == asked + 2
    assert "downloadUrl" in json.dumps(model.told(asked))
    [(_, call_id, _, status)] = await ws["log"](run_id)
    assert (call_id, status) == (use["id"], "done")
    assert answered_ids(done["state"]) == [use["id"]]


async def test_interrupted_after_a_class_d_call_ran_it_is_never_repeated(ws, monkeypatch):
    # write_file as it was rated before stage 4 (D): stands for any call that cannot be repeated.
    monkeypatch.setitem(CLASSES, "write_file", ToolClass("internal", "none", "R", True))
    model = Model(call(("write_file", NOTE)), say("Wrote the note."), say("Wrote the note."))
    run_id = await crashed(ws, WRITER, model, "after_execute")
    assert await ws["files"](run_id) == 1
    use = saved_call((await ws["row"](run_id))["state"])
    asked = len(model.sent)

    for _ in range(2):  # however often it is resumed
        await ws["lease_runs_out"](run_id)
        await advance(ws["deps"](model), run_id, ws["user"])

    r = await ws["row"](run_id)
    assert r["status"] == "failed"
    assert r["error"].startswith("Write a file may already have been carried out")
    assert await ws["files"](run_id) == 1, "never a second file"
    assert len(model.sent) == asked, "the run did not carry on as if it had, or had not, happened"
    assert [(t, s) for t, c, k, s in await ws["log"](run_id)] == [("write_file", "uncertain")]
    assert [c for t, c, k, s in await ws["log"](run_id)] == [use["id"]]
    assert ("tool", "write_file", "Write a file — outcome unknown", "error") in await ws["steps"](run_id)


# --- stage 4: the platform's own writes find what they already made -------------------


async def test_interrupted_after_write_file_ran_it_finds_its_file_and_carries_on(ws):
    model = Model(call(("write_file", NOTE)), say("Wrote the note."), say("Wrote the note."))
    run_id = await crashed(ws, WRITER, model, "after_execute")
    [(doc, path, key)] = await ws["seed"].sql(
        "select id::text, path, action_key from documents where run_id = cast(:r as uuid)", r=run_id
    )
    use = saved_call((await ws["row"](run_id))["state"])
    assert key == idempotency_key(run_id, use["id"]), "the row carries the call's key"
    assert Path(path).name.startswith(key[:16]), "named by the key, so a repeat writes the same file"
    asked = len(model.sent)

    await ws["lease_runs_out"](run_id)
    await advance(ws["deps"](model), run_id, ws["user"])

    r = await ws["row"](run_id)
    assert r["status"] == "completed", r["error"]
    assert await ws["files"](run_id) == 1, "no second file"
    assert json.loads(model.told(asked)["result"])["downloadUrl"] == f"/api/documents/{doc}"
    assert [(t, s) for t, c, k, s in await ws["log"](run_id)] == [("write_file", "done")]


SHOW = {"title": "Payment run", "summary": "Nothing to hold.", "kpis": [{"label": "Invoices", "value": "14"}]}


async def test_interrupted_after_present_result_ran_it_shows_the_result_once(ws):
    spec = {**WRITER, "name": "Presenter", "tools": []}
    model = Model(call(("present_result", SHOW)), say("Shown."), say("Shown."))
    run_id = await crashed(ws, spec, model, "after_execute")
    [(made, key)] = await ws["seed"].sql(
        "select id::text, action_key from deliverables where run_id = cast(:r as uuid)", r=run_id
    )
    assert key == idempotency_key(run_id, saved_call((await ws["row"](run_id))["state"])["id"])
    asked = len(model.sent)

    await ws["lease_runs_out"](run_id)
    await advance(ws["deps"](model), run_id, ws["user"])

    assert (await ws["row"](run_id))["status"] == "completed"
    [(n,)] = await ws["seed"].sql("select count(*) from deliverables where run_id = cast(:r as uuid)", r=run_id)
    assert n == 1, "not shown a second time"
    told = json.loads(model.told(asked)["result"])
    assert told["deliverable"] == made and told["shown"]["figures"] == ["Invoices: 14"]


async def test_a_delegated_run_stopped_with_its_parent_is_carried_on_not_started_again(ws):
    """The child stops partway through writing its file, and the parent with it. Resumed,
    the parent finds the child it started, the child finds the file it wrote, and both finish."""
    child_spec = {**WRITER, "name": "Child writer"}
    await ws["seed"].agent(ws["ann"]["org"], "Child writer", spec=child_spec)
    parent = {**WRITER, "name": "Delegator", "tools": [{"id": "invoke_agent", "gate": "auto"}]}
    model = Model(
        call(("invoke_agent", {"agent": "Child writer", "input": "Write the note."})),  # parent
        call(("write_file", NOTE)),  # child: stops after writing
        say("Child wrote it."),  # child, resumed
        say("Child wrote it."),
        say("The child wrote the note."),  # parent, resumed
        say("The child wrote the note."),
    )
    run_id = await crashed(ws, parent, model, "after_execute")
    children = await ws["seed"].sql(
        "select id::text, status, parent_action_key from runs where parent_run_id = cast(:r as uuid)", r=run_id
    )
    [(child, status, key)] = children
    assert status == "running" and await ws["files"](child) == 1
    assert key == idempotency_key(run_id, saved_call((await ws["row"](run_id))["state"])["id"])

    for r in (run_id, child):
        await ws["lease_runs_out"](r)
    await advance(ws["deps"](model), run_id, ws["user"])

    assert (await ws["row"](run_id))["status"] == "completed"
    assert (await ws["row"](child))["status"] == "completed"
    again = await ws["seed"].sql("select count(*) from runs where parent_run_id = cast(:r as uuid)", r=run_id)
    assert again[0][0] == 1, "no second child"
    assert await ws["files"](child) == 1, "the child wrote its file once"
    assert model.replies == []


async def test_interrupted_after_the_call_was_recorded_it_is_answered_from_the_log(ws):
    model = Model(call(("write_file", NOTE)), say("Wrote the note."), say("Wrote the note."))
    run_id = await crashed(ws, WRITER, model, "after_done")
    [(_, call_id, _, status)] = await ws["log"](run_id)
    assert status == "done"
    [(url,)] = await ws["seed"].sql(
        "select '/api/documents/' || id::text from documents where run_id = cast(:r as uuid)", r=run_id
    )
    asked = len(model.sent)

    await ws["lease_runs_out"](run_id)
    await advance(ws["deps"](model), run_id, ws["user"])

    r = await ws["row"](run_id)
    assert r["status"] == "completed" and await ws["files"](run_id) == 1
    assert json.loads(model.told(asked)["result"])["downloadUrl"] == url, "told what the call really did"
    assert answered_ids(r["state"]) == [call_id]
    written = [s for s in await ws["steps"](run_id) if s[1] == "write_file"]
    assert written == [("tool", "write_file", "Write a file — already carried out", "ok")]


async def test_two_workers_resuming_one_run_carry_it_out_once(ws):
    model = Model(call(("write_file", NOTE)), say("Wrote the note."), say("Wrote the note."))
    run_id = await crashed(ws, WRITER, model, "before_intended")
    await ws["lease_runs_out"](run_id)
    await asyncio.gather(*(advance(ws["deps"](model), run_id, ws["user"]) for _ in range(2)))
    assert (await ws["row"](run_id))["status"] == "completed"
    assert await ws["files"](run_id) == 1
    assert len(await ws["log"](run_id)) == 1


# --- held calls: approval resumes ----------------------------------------------------------


def holder(connection_id: str) -> dict:
    return {
        "name": "Holder",
        "steps": ["Hold what needs holding."],
        "sources": [{"connectionId": connection_id, "scope": "Holds only."}],
        "tools": [{"id": "sql_execute", "gate": "approval"}],
        "inputs": [],
        "output": {"format": "Short answer", "instructions": ""},
        "guardrails": {"maxSteps": 10},
    }


# Appends on every run, so a repeat shows: one run marks "x", two mark "xx".
MARK = f"update {TABLE} set reason = coalesce(reason, '') || 'x' where id in (1, 2)"
MARK_3 = f"update {TABLE} set reason = coalesce(reason, '') || 'y' where id = 3"


@pytest.fixture
async def ledger(ws):
    from sqlalchemy.engine import make_url

    from app.security.crypto import encrypt
    from tests.conftest import TEST_DATABASE_URL

    dsn = make_url(TEST_DATABASE_URL).set(drivername="postgresql").render_as_string(hide_password=False)  # type: ignore[arg-type]
    [(conn,)] = await ws["seed"].sql(
        """insert into connections (org_id, name, kind, config, secret_enc)
           values (cast(:o as uuid), 'Ledger', 'postgres', '{"allowWrites": true}', :s) returning id::text""",
        o=ws["ann"]["org"],
        s=encrypt(dsn, make_settings().auth_secret.get_secret_value()),
    )
    return holder(conn)


async def test_an_approved_call_is_logged_under_the_held_call(ws, ledger, scratch):  # noqa: F811
    model = Model(call(("sql_execute", {"sql": MARK, "purpose": PURPOSE})), say("Marked."), say("Marked."))
    run_id = await ws["start"](ledger, model)
    assert (await ws["row"](run_id))["status"] == "awaiting_approval"
    [(held_id,)] = await ws["seed"].sql("select tool_use_id from approvals where run_id = cast(:r as uuid)", r=run_id)

    await ws["decide"](run_id)
    await resume_after_approvals(ws["deps"](model), run_id, ws["user"])

    assert (await ws["row"](run_id))["status"] == "completed"
    assert await scratch() == [(1, False, "x"), (2, False, "x"), (3, False, None)]
    assert [(c, s) for t, c, k, s in await ws["log"](run_id)] == [(held_id, "done")]


async def test_a_crash_while_carrying_out_an_approved_call_never_repeats_it(ws, ledger, scratch):  # noqa: F811
    model = Model(call(("sql_execute", {"sql": MARK, "purpose": PURPOSE})), say("Marked."), say("Marked."))
    run_id = await ws["start"](ledger, model)
    await ws["decide"](run_id)
    with pytest.raises(Crash):
        await resume_after_approvals(ws["deps"](model, fault=crash_at("after_execute")), run_id, ws["user"])
    assert await scratch() == [(1, False, "x"), (2, False, "x"), (3, False, None)]
    held = await ws["row"](run_id)
    assert held["status"] == "running" and "turn" in held["state"]

    await ws["lease_runs_out"](run_id)
    await advance(ws["deps"](model), run_id, ws["user"])

    r = await ws["row"](run_id)
    assert r["status"] == "failed" and "may already have been carried out" in r["error"]
    assert "Check whether these 2 records already show the change" in r["error"]
    assert not r["error"].endswith("..")
    assert await scratch() == [(1, False, "x"), (2, False, "x"), (3, False, None)], "not marked twice"
    [approval] = await ws["seed"].sql("select status from approvals where run_id = cast(:r as uuid)", r=run_id)
    assert approval[0] == "approved", "nobody was asked again"


async def test_a_crash_after_an_approved_call_was_recorded_carries_on_from_the_log(ws, ledger, scratch):  # noqa: F811
    model = Model(call(("sql_execute", {"sql": MARK, "purpose": PURPOSE})), say("Marked."), say("Marked."))
    run_id = await ws["start"](ledger, model)
    await ws["decide"](run_id)
    with pytest.raises(Crash):
        await resume_after_approvals(ws["deps"](model, fault=crash_at("after_done")), run_id, ws["user"])

    await ws["lease_runs_out"](run_id)
    await advance(ws["deps"](model), run_id, ws["user"])

    assert (await ws["row"](run_id))["status"] == "completed"
    assert await scratch() == [(1, False, "x"), (2, False, "x"), (3, False, None)]
    assert [s for t, c, k, s in await ws["log"](run_id)] == ["done"]
    approvals = await ws["seed"].sql("select count(*) from approvals where run_id = cast(:r as uuid)", r=run_id)
    assert approvals[0][0] == 1


async def test_a_crash_before_the_pause_was_saved_asks_nobody_twice(ws, ledger, scratch):  # noqa: F811
    """The approval was requested, then the run stopped before it paused: resumed, the same
    request stands, and the approved call is carried out once."""
    model = Model(call(("sql_execute", {"sql": MARK, "purpose": PURPOSE})), say("Marked."), say("Marked."))
    run_id = await ws["start"](ledger, model)
    # Stand for the run having stopped between the request and the pause: still running,
    # its turn open, as it was saved before the call.
    await ws["seed"].sql(
        """update runs set status = 'running', locked_at = null,
                  state = jsonb_set(state, '{turn}', '{"results": []}') where id = cast(:r as uuid)""",
        r=run_id,
    )
    await advance(ws["deps"](model), run_id, ws["user"])
    assert (await ws["row"](run_id))["status"] == "awaiting_approval"
    [(n,)] = await ws["seed"].sql("select count(*) from approvals where run_id = cast(:r as uuid)", r=run_id)
    assert n == 1

    await ws["decide"](run_id)
    await resume_after_approvals(ws["deps"](model), run_id, ws["user"])
    assert (await ws["row"](run_id))["status"] == "completed"
    assert await scratch() == [(1, False, "x"), (2, False, "x"), (3, False, None)]


# A correctness fix on both engines, with or without the log: resuming a run's later held turn
# carried out every approval of the run again (Next.js did the same; src/lib/held.ts).
@pytest.mark.parametrize("on", [True, False], ids=["log-on", "log-off"])
async def test_a_second_held_turn_does_not_repeat_the_first(ws, ledger, scratch, on):  # noqa: F811
    model = Model(
        call(("sql_execute", {"sql": MARK, "purpose": PURPOSE})),
        call(("sql_execute", {"sql": MARK_3, "purpose": PURPOSE})),
        say("Marked."),
        say("Marked."),
    )
    run_id = await ws["start"](ledger, model, on=on)
    for _ in range(2):
        assert (await ws["row"](run_id))["status"] == "awaiting_approval"
        await ws["decide"](run_id)
        await resume_after_approvals(ws["deps"](model, on=on), run_id, ws["user"])

    assert (await ws["row"](run_id))["status"] == "completed"
    assert await scratch() == [(1, False, "x"), (2, False, "x"), (3, False, "y")]


@pytest.mark.parametrize("on", [True, False], ids=["log-on", "log-off"])
async def test_a_rejection_is_not_given_again_when_a_later_turn_is_approved(ws, ledger, scratch, on):  # noqa: F811
    model = Model(
        call(("sql_execute", {"sql": MARK, "purpose": PURPOSE})),
        call(("sql_execute", {"sql": MARK_3, "purpose": PURPOSE})),
        say("Marked 3."),
        say("Marked 3."),
    )
    run_id = await ws["start"](ledger, model, on=on)
    await ws["decide"](run_id, "rejected")
    await resume_after_approvals(ws["deps"](model, on=on), run_id, ws["user"])
    assert (await ws["row"](run_id))["status"] == "awaiting_approval"
    await ws["decide"](run_id)
    await resume_after_approvals(ws["deps"](model, on=on), run_id, ws["user"])

    assert (await ws["row"](run_id))["status"] == "completed"
    assert await scratch() == [(1, False, None), (2, False, None), (3, False, "y")]
    steps = [(title, status) for kind, tool, title, status in await ws["steps"](run_id) if tool == "sql_execute"]
    assert [st for _, st in steps].count("rejected") == 1, steps
    assert [t for t, st in steps if t.endswith("approved and executed")] == [
        "Execute SQL write statement — approved and executed"
    ]
    # Each held call was answered once: the rejection was not given to the model again.
    answers = answered_ids((await ws["row"](run_id))["state"])
    assert len(answers) == len(set(answers)) == 2


def test_answered_calls_reads_the_conversation_and_the_held_answers():
    from app.engine.orchestrator import answered_calls

    state = {
        "messages": [
            {"role": "user", "content": "Go."},
            {"role": "assistant", "content": [{"type": "tool_use", "id": "a"}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "a", "content": "ok"}]},
            {"role": "assistant", "content": [{"type": "tool_use", "id": "b"}, {"type": "tool_use", "id": "c"}]},
        ],
        "partial": [{"type": "tool_result", "tool_use_id": "b", "content": "ok"}],
    }
    assert answered_calls(state) == {"a", "b"}
    assert answered_calls({}) == set()
