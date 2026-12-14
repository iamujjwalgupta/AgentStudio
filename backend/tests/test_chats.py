"""Talking to an agent on a real database: whose conversations a person sees, a
conversation read turn by turn, when a follow-up is refused, and a conversation that
never started leaving nothing behind. Answers are compared with the Next.js routes
by the parity runs; these check the pieces fit."""

import contextlib
import json

import pytest

from app.repositories.chats import chat_title, follow_up_context
from tests.conftest import PASSWORD, needs_db

pytestmark = needs_db

SPEC = {
    "name": "Payment checker",
    "archetype": "analyst",
    "purpose": "Checks payment runs.",
    "steps": ["Read the run."],
    "inputs": [{"label": "Payment run", "key": "payment_run", "type": "file"}],
    "trigger": {"type": "manual"},
}


@pytest.fixture
async def ws(api, seed):
    ann = await seed.person("Ann", owns="Acme")
    bob = await seed.person("Bob")
    await seed.join(bob["id"], ann["org"], "builder")
    await seed.sql(
        "update users set active_org_id = cast(:o as uuid) where id = cast(:u as uuid)", o=ann["org"], u=bob["id"]
    )
    agent = await seed.agent(ann["org"], "Payment checker", spec=SPEC)
    empty = await seed.agent(ann["org"], "No steps yet", status="draft", spec={**SPEC, "steps": []})

    async def chat(user: dict, title: str) -> str:
        [(cid,)] = await seed.sql(
            """insert into chats (org_id, agent_id, user_id, title)
               values (cast(:o as uuid), cast(:a as uuid), cast(:u as uuid), :t) returning id::text""",
            o=ann["org"],
            a=agent,
            u=user["id"],
            t=title,
        )
        return cid

    async def turn(chat_id: str, user: dict, status: str, message: str, inputs: dict, minutes_ago: int) -> str:
        [(rid,)] = await seed.sql(
            """insert into runs (org_id, agent_id, spec, status, input, started_by, started_at, inputs, chat_id,
                                 message, output)
               values (cast(:o as uuid), cast(:a as uuid), '{}', :s, 'x', cast(:u as uuid),
                       now() - make_interval(mins => :m), cast(:i as jsonb), cast(:c as uuid), :msg, :out)
               returning id::text""",
            o=ann["org"],
            a=agent,
            s=status,
            u=user["id"],
            m=minutes_ago,
            i=json.dumps(inputs),
            c=chat_id,
            msg=message,
            out="Two duplicates." if status == "completed" else None,
        )
        return rid

    def as_(person, **settings):
        class _C:
            async def __aenter__(self):
                self.ctx = api(**settings)
                client = await self.ctx.__aenter__()
                await client.post("/api/auth/login", json={"email": person["email"], "password": PASSWORD})
                return client

            async def __aexit__(self, *exc):
                await self.ctx.__aexit__(*exc)

        return _C()

    return {"ann": ann, "bob": bob, "agent": agent, "empty": empty, "chat": chat, "turn": turn, "as": as_}


async def test_a_conversation_turn_by_turn(ws, seed):
    c = await ws["chat"](ws["ann"], "Find duplicates")
    await ws["turn"](c, ws["ann"], "completed", "Find duplicates", {"payment_run": "march.csv"}, 10)
    waiting = await ws["turn"](c, ws["ann"], "awaiting_approval", "Email them", {"payment_run": "march.csv"}, 5)
    await seed.approval(ws["ann"]["org"], waiting)
    bobs = await ws["chat"](ws["bob"], "Bob's own")
    async with ws["as"](ws["ann"]) as client:
        listed = (await client.get(f"/api/chats?agentId={ws['agent']}")).json()["chats"]
        r = await client.get(f"/api/chats/{c}")
        assert (await client.get(f"/api/chats/{bobs}")).status_code == 404
        assert (await client.get("/api/chats")).status_code == 400
        page = (await client.get(f"/api/agents/{ws['agent']}/chat")).json()
        # Waiting on an approval: a follow-up has to wait too.
        r409 = await client.post(f"/api/chats/{c}", json={"message": "and?"})
        r400 = await client.post(f"/api/chats/{c}", json={"message": "  "})
    # Only her own conversations, with the last turn's state.
    assert [(x["title"], x["last_status"], x["turns"]) for x in listed] == [("Find duplicates", "awaiting_approval", 2)]
    turns = r.json()["turns"]
    # The file is shown with the message that gave it, not again when carried on.
    assert [(t["message"], t["files"]) for t in turns] == [("Find duplicates", ["march.csv"]), ("Email them", [])]
    # Ann owns the workspace and started it; with nobody else who could decide, she may approve her own.
    [held] = turns[1]["approvals"]
    assert held["label"] == "Send an email" and held["blocked"] is None and held["selfWouldApprove"] is True
    assert page["agent"]["published"] is True and [i["key"] for i in page["inputs"]] == ["payment_run"]
    assert r409.status_code == 409 and "waiting for an approval" in r409.json()["error"]
    assert r400.json() == {"error": "Write a message or attach a file."}


async def test_a_builder_cannot_decide_from_the_chat(ws, seed):
    c = await ws["chat"](ws["bob"], "Bob asks")
    run = await ws["turn"](c, ws["bob"], "awaiting_approval", "Pay them", {}, 1)
    await seed.approval(ws["ann"]["org"], run)
    async with ws["as"](ws["bob"]) as client:
        [turn] = (await client.get(f"/api/chats/{c}")).json()["turns"]
    assert turn["approvals"][0]["blocked"].startswith("Only the workspace owner")


@pytest.mark.parametrize(
    ("status", "said"),
    [
        ("running", "still working on your last message"),
        ("awaiting_approval", "waiting for an approval"),
        ("awaiting_outcome_check", "waiting for someone to confirm whether an action happened"),
    ],
)
async def test_a_follow_up_waits_while_the_last_turn_is_working_or_waiting_for_a_person(ws, seed, status, said):
    c = await ws["chat"](ws["ann"], "Pay the run")
    await ws["turn"](c, ws["ann"], status, "Pay them", {}, 1)
    async with ws["as"](ws["ann"]) as client:
        r = await client.post(f"/api/chats/{c}", json={"message": "and?"})
    assert r.status_code == 409 and said in r.json()["error"]
    [(n,)] = await seed.sql("select count(*) from runs where chat_id = cast(:c as uuid)", c=c)
    assert n == 1, "no second turn was started beside it"


@pytest.mark.parametrize("status", ["cancelled", "completed", "failed"])
async def test_a_follow_up_goes_ahead_once_the_last_turn_has_ended(ws, status):
    c = await ws["chat"](ws["ann"], "Pay the run")
    await ws["turn"](c, ws["ann"], status, "Pay them", {}, 1)
    async with ws["as"](ws["ann"]) as client:
        r = await client.post(f"/api/chats/{c}", json={"message": "and now?"})
    assert r.status_code != 409, r.text


@pytest.mark.parametrize("recovery", [True, False])
async def test_a_turn_the_recovery_worker_will_carry_on_still_holds_the_conversation(ws, seed, monkeypatch, recovery):
    # Long past the stuck mark, but resumable: with recovery on it is carried on, so a new message would
    # start a second line of work beside it. With recovery off it never comes back, and the person may go on.
    monkeypatch.setattr("app.main.recovery_running", lambda deps: contextlib.nullcontext())
    c = await ws["chat"](ws["ann"], "Pay the run")
    run = await ws["turn"](c, ws["ann"], "running", "Pay them", {}, 50)
    await seed.sql("update runs set resumable = true where id = cast(:r as uuid)", r=run)
    settings = {"recovery_enabled": recovery, "action_log_enabled": True}
    async with ws["as"](ws["ann"], **settings) as client:
        [turn] = (await client.get(f"/api/chats/{c}")).json()["turns"]
        r = await client.post(f"/api/chats/{c}", json={"message": "and?"})
    if recovery:
        assert turn["stuck"] is False
        assert r.status_code == 409 and "still working on your last message" in r.json()["error"]
    else:
        assert turn["stuck"] is True
        assert r.status_code != 409, r.text


async def test_a_conversation_that_cannot_start_leaves_nothing(ws, seed):
    async with ws["as"](ws["ann"]) as client:
        r = await client.post("/api/chats", json={"agentId": ws["empty"], "message": "Go"})
        gone = await client.post("/api/chats", json={"agentId": "00000000-0000-0000-0000-000000000000"})
    assert (r.status_code, r.json()) == (400, {"error": "Add instructions before running this agent."})
    assert gone.status_code == 404
    assert await seed.sql("select id from chats where org_id = cast(:o as uuid)", o=ws["ann"]["org"]) == []


async def test_removing_a_conversation_keeps_its_runs(ws, seed):
    c = await ws["chat"](ws["ann"], "Old one")
    run = await ws["turn"](c, ws["ann"], "completed", "Hi", {}, 3)
    async with ws["as"](ws["bob"]) as client:
        assert (await client.delete(f"/api/chats/{c}")).status_code == 404  # not his
    async with ws["as"](ws["ann"]) as client:
        assert (await client.delete(f"/api/chats/{c}")).json() == {"ok": True}
    assert await seed.sql("select id::text from runs where id = cast(:r as uuid)", r=run) == [(run,)]


def test_titles_and_follow_up_context():
    assert chat_title("  hello   there ", []) == "hello there"
    assert chat_title("x" * 80, []) == "x" * 67 + "…"
    assert chat_title("", ["a.csv", "b.csv"]) == "a.csv, b.csv"
    assert chat_title("", []) == "New conversation"
    base = {"files": [], "approvals": [], "deliverable": None, "dryRun": False, "error": None}
    turns = [
        {**base, "message": "Q1", "status": "completed", "output": "A1"},
        {**base, "message": "", "status": "failed", "output": None, "error": "Boom", "files": ["x.csv"]},
        {**base, "message": "Q3", "status": "running", "output": None},
    ]
    assert follow_up_context(turns, ["dupes"]) == (
        "Earlier in this conversation (most recent last):\n\n"
        "Turn 1. The user asked: Q1\nYou answered: A1\n\n"
        "Turn 2. The user asked: (no message; the files below)\nFiles given: x.csv\nThat turn did not finish: Boom\n\n"
        "Views saved from the uploaded files, still there to query with query_files: dupes."
    )
    assert follow_up_context([{**base, "status": "running"}]) == ""
