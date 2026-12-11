# ruff: noqa: F811 - pytest fixtures imported from the action-log tests
"""Outcome checks, "Did this happen?" (Phase 1b stage 5; app/engine/outcome_checks.py).

End to end on a real database: a class-D call is cut short after it was carried out and
before its result was recorded; resumed with OUTCOME_CHECKS_ENABLED, the run asks instead of
failing, and waits. The question is listed on the Approvals page first and answered there:

    happened        the run carries on, told it happened; nothing is repeated
    did_not_happen  the call runs once more (and a second cut-short asks again)
    stop            the run ends, cancelled; nothing is repeated or assumed

Also: the wrong kind of answer is refused, a check is answered once, only by people who may
decide, without four-eyes, and a high-risk re-run needs a note. The legacy Next.js app shares
the database: it cannot write these rows (migration 0008's trigger), and its reads leave them
out (src/lib/approval-kind.ts), which the last tests run against this database as written."""

import re
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.exc import DBAPIError

from app.engine.orchestrator import advance, resume_after_approvals, resume_after_outcome_check
from app.engine.outcome_checks import answer_check
from app.repositories.approvals import CANNOT_DECIDE
from app.tools.catalog import TOOLS
from app.tools.classes import CLASSES, ToolClass
from tests.conftest import PASSWORD, needs_db
from tests.test_engine_action_log import (  # noqa: F401 - fixtures
    MARK,
    NOTE,
    WRITER,
    Crash,
    Model,
    crash_at,
    crashed,
    ledger,
    saved_call,
    ws,
)
from tests.test_figures import call, say
from tests.test_held_actions import PURPOSE, no_waiting, scratch  # noqa: F401 - fixtures

pytestmark = needs_db

ON = {"outcome_checks_enabled": True}


def as_d(monkeypatch: pytest.MonkeyPatch) -> None:
    """write_file as it was rated before stage 4 (D): stands for any call that cannot be repeated."""
    monkeypatch.setitem(CLASSES, "write_file", ToolClass("internal", "none", "R", True))


async def checks(ws: dict, run_id: str) -> list[dict[str, Any]]:
    rows = await ws["seed"].sql(
        """select id::text, kind, status, tool, tool_use_id, impact, comment from approvals
            where run_id = cast(:r as uuid) and kind = 'outcome_check' order by created_at""",
        r=run_id,
    )
    return [
        dict(zip(("id", "kind", "status", "tool", "tool_use_id", "impact", "comment"), r, strict=True)) for r in rows
    ]


async def asked_after_write(ws: dict, monkeypatch: pytest.MonkeyPatch, model: Model) -> str:
    """A note writer cut short after its (class-D) file was written, then picked up again
    by another worker with outcome checks on: it now waits for an answer."""
    as_d(monkeypatch)
    run_id = await crashed(ws, WRITER, model, "after_execute")
    await ws["lease_runs_out"](run_id)
    await advance(ws["deps"](model, **ON), run_id, ws["user"])
    return run_id


async def asked_after_ledger(ws: dict, ledger: dict, model: Model) -> str:  # noqa: F811
    """An approved, high-risk SQL write cut short after it ran, then picked up again."""
    run_id = await ws["start"](ledger, model)
    await ws["seed"].sql(
        "update approvals set status = 'approved', decided_at = now(), decided_by = cast(:u as uuid)"
        " where run_id = cast(:r as uuid) and status = 'pending'",
        r=run_id,
        u=ws["ann"]["id"],
    )
    with pytest.raises(Crash):
        await resume_after_approvals(ws["deps"](model, fault=crash_at("after_execute")), run_id, ws["user"])
    await ws["lease_runs_out"](run_id)
    await advance(ws["deps"](model, **ON), run_id, ws["user"])
    return run_id


@pytest.fixture
def app_as(api, ws, tmp_path):
    """The app, signed in as someone, with both switches on and the model stood in for."""

    def open_(person: dict, model: Model, **kw: Any) -> Any:
        settings = {"action_log_enabled": True, **ON, "storage_dir": ws["storage"], **kw}
        ctx = api(outside=model, **settings)

        class _C:
            async def __aenter__(self):
                self.client = await ctx.__aenter__()
                r = await self.client.post("/api/auth/login", json={"email": person["email"], "password": PASSWORD})
                assert r.status_code == 200
                return self.client

            async def __aexit__(self, *exc):
                await ctx.__aexit__(*exc)

        return _C()

    return open_


# --- asking ----------------------------------------------------------------------------------


async def test_a_call_cut_short_asks_whether_it_happened_and_the_run_waits(ws, monkeypatch):
    model = Model(call(("write_file", NOTE)), say("Wrote the note."), say("Wrote the note."))
    run_id = await asked_after_write(ws, monkeypatch, model)
    use = saved_call((await ws["row"](run_id))["state"])

    r = await ws["row"](run_id)
    assert r["status"] == "awaiting_outcome_check" and r["error"] is None
    [check] = await checks(ws, run_id)
    assert (check["status"], check["tool"], check["tool_use_id"]) == ("pending", "write_file", use["id"])
    oc = check["impact"]["outcomeCheck"]
    assert (oc["label"], oc["attempt"]) == ("Write a file", 1)
    assert oc["key"] == (await ws["log"](run_id))[0][2], "the call's action key"
    assert oc["attemptedAt"] and oc["verifyHint"]
    assert [s for t, c, k, s in await ws["log"](run_id)] == ["uncertain"]
    assert ("approval", "write_file", "Write a file — interrupted; did it happen?", "pending") in await ws["steps"](
        run_id
    )
    assert await ws["files"](run_id) == 1, "not repeated while it waits"
    asked = len(model.sent)

    # Picked up again while it waits: nobody is asked twice, nothing runs.
    await ws["lease_runs_out"](run_id)
    await advance(ws["deps"](model, **ON), run_id, ws["user"])
    assert len(await checks(ws, run_id)) == 1
    assert (await ws["row"](run_id))["status"] == "awaiting_outcome_check"
    assert len(model.sent) == asked


async def test_with_outcome_checks_off_the_run_still_fails_closed(ws, monkeypatch):
    as_d(monkeypatch)
    model = Model(call(("write_file", NOTE)), say("Wrote the note."))
    run_id = await crashed(ws, WRITER, model, "after_execute")
    await ws["lease_runs_out"](run_id)
    await advance(ws["deps"](model), run_id, ws["user"])  # the default: off
    r = await ws["row"](run_id)
    assert r["status"] == "failed" and r["error"].startswith("Write a file may already have been carried out")
    assert await checks(ws, run_id) == []


# --- the inbox ---------------------------------------------------------------------------------


async def test_the_inbox_lists_the_check_first_marked_by_kind(ws, monkeypatch, app_as):
    model = Model(call(("write_file", NOTE)), say("Wrote the note."), say("Wrote the note."))
    run_id = await asked_after_write(ws, monkeypatch, model)
    # An ordinary held action, older than the check.
    await ws["seed"].sql(
        """insert into approvals (run_id, org_id, tool, tool_use_id, payload, created_at)
           values (cast(:r as uuid), cast(:o as uuid), 'send_email', 'tu-old', '{}', now() - interval '1 hour')""",
        r=run_id,
        o=ws["ann"]["org"],
    )
    async with app_as(ws["ann"], model) as client:
        body = (await client.get("/api/approvals")).json()
    first, second = body["approvals"]
    assert (first["kind"], first["tool"], second["kind"]) == ("outcome_check", "write_file", "action")
    # Ann started the run and is the only one who can decide: a fact needs no second person.
    assert (first["canDecide"], first["blocked"], first["selfWouldApprove"]) == (True, None, False)
    assert first["impact"]["outcomeCheck"]["label"] == "Write a file"


# --- answering -------------------------------------------------------------------------------


async def test_happened_carries_on_without_repeating_it(ws, monkeypatch, app_as):
    model = Model(call(("write_file", NOTE)), say("Wrote the note."), say("Wrote the note."))
    run_id = await asked_after_write(ws, monkeypatch, model)
    [check] = await checks(ws, run_id)
    asked = len(model.sent)

    async with app_as(ws["ann"], model) as client:
        r = await client.post(f"/api/approvals/{check['id']}", json={"outcome": "happened"})
    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True, "runId": run_id, "outcome": "happened", "resumeError": None}

    done = await ws["row"](run_id)
    assert (done["status"], done["output"]) == ("completed", "Wrote the note.")
    assert await ws["files"](run_id) == 1, "not written again"
    assert "it was not repeated" in model.told(asked)["result"] and "confirmed by Ann" in model.told(asked)["result"]
    assert [s for t, c, k, s in await ws["log"](run_id)] == ["confirmed_done"]
    [after] = await checks(ws, run_id)
    assert (after["status"], after["impact"]["outcomeCheck"]["answer"]) == ("approved", "happened")
    steps = await ws["steps"](run_id)
    assert ("approval", "write_file", "Write a file — interrupted; did it happen?", "ok") in steps
    assert ("approval", "write_file", "Write a file — confirmed done by Ann; not repeated", "ok") in steps
    [(action,)] = await ws["seed"].sql(
        "select action from audit_events where entity_id = :i order by id desc limit 1", i=check["id"]
    )
    assert action == "Outcome confirmed: happened"


async def test_did_not_happen_runs_it_once_more(ws, ledger, scratch, app_as):  # noqa: F811
    model = Model(call(("sql_execute", {"sql": MARK, "purpose": PURPOSE})), say("Marked."), say("Marked."))
    run_id = await asked_after_ledger(ws, ledger, model)
    assert await scratch() == [(1, False, "x"), (2, False, "x"), (3, False, None)], "ran once, then cut short"
    [check] = await checks(ws, run_id)
    assert check["impact"]["outcomeCheck"]["approvedBy"] == "Ann", "the card says who approved it"

    async with app_as(ws["ann"], model) as client:
        bare = await client.post(f"/api/approvals/{check['id']}", json={"outcome": "did_not_happen"})
        assert bare.status_code == 400 and "note" in bare.json()["error"], "a high-risk re-run needs a note"
        r = await client.post(
            f"/api/approvals/{check['id']}",
            json={"outcome": "did_not_happen", "comment": "Checked the ledger: rows 1 and 2 unchanged."},
        )
    assert r.status_code == 200, r.text
    assert (await ws["row"](run_id))["status"] == "completed"
    # The person said it had not happened (here it had): the call ran once more, as told.
    assert await scratch() == [(1, False, "xx"), (2, False, "xx"), (3, False, None)]
    assert [s for t, c, k, s in await ws["log"](run_id)] == ["done"]
    [after] = await checks(ws, run_id)
    assert (after["status"], after["comment"]) == ("rejected", "Checked the ledger: rows 1 and 2 unchanged.")
    assert after["impact"]["outcomeCheck"]["answer"] == "did_not_happen"


async def test_stop_ends_the_run_and_repeats_nothing(ws, monkeypatch, app_as):
    model = Model(call(("write_file", NOTE)), say("Wrote the note."), say("Wrote the note."))
    run_id = await asked_after_write(ws, monkeypatch, model)
    [check] = await checks(ws, run_id)
    asked = len(model.sent)

    async with app_as(ws["ann"], model) as client:
        r = await client.post(f"/api/approvals/{check['id']}", json={"outcome": "stop"})
    assert r.status_code == 200, r.text
    r = await ws["row"](run_id)
    assert r["status"] == "cancelled"
    assert r["error"] == (
        "Stopped by Ann at an outcome check: Write a file was neither repeated nor assumed to have happened. "
        "Anything the run had already carried out was not undone."
    )
    assert await ws["files"](run_id) == 1 and len(model.sent) == asked
    assert [s for t, c, k, s in await ws["log"](run_id)] == ["uncertain"], "nothing assumed"
    [after] = await checks(ws, run_id)
    assert (after["status"], after["impact"]["outcomeCheck"]["answer"]) == ("rejected", "stop")


async def test_a_re_run_cut_short_again_asks_a_second_time(ws, monkeypatch):
    model = Model(call(("write_file", NOTE)), say("Wrote the note."), say("Wrote the note."))
    run_id = await asked_after_write(ws, monkeypatch, model)
    [first] = await checks(ws, run_id)
    await answer_check(
        ws["deps"](model, **ON), check_id=first["id"], org_id=ws["ann"]["org"], answer="did_not_happen",
        comment=None, user=ws["user"],
    )  # fmt: skip
    with pytest.raises(Crash):
        await resume_after_outcome_check(ws["deps"](model, fault=crash_at("after_execute"), **ON), run_id, ws["user"])
    await ws["lease_runs_out"](run_id)
    await advance(ws["deps"](model, **ON), run_id, ws["user"])

    assert (await ws["row"](run_id))["status"] == "awaiting_outcome_check"
    one, two = await checks(ws, run_id)
    assert (one["status"], two["status"]) == ("rejected", "pending")
    assert two["impact"]["outcomeCheck"]["attempt"] == 2
    assert two["impact"]["outcomeCheck"]["key"] == one["impact"]["outcomeCheck"]["key"], "the same call, same key"
    assert [s for t, c, k, s in await ws["log"](run_id)] == ["uncertain"]


# --- refusals ----------------------------------------------------------------------------------


async def test_the_wrong_kind_of_answer_is_refused(ws, monkeypatch, app_as):
    model = Model(call(("write_file", NOTE)), say("Wrote the note."), say("Wrote the note."))
    run_id = await asked_after_write(ws, monkeypatch, model)
    [check] = await checks(ws, run_id)
    [(action_id,)] = await ws["seed"].sql(
        """insert into approvals (run_id, org_id, tool, tool_use_id, payload)
           values (cast(:r as uuid), cast(:o as uuid), 'send_email', 'tu-other', '{}') returning id::text""",
        r=run_id,
        o=ws["ann"]["org"],
    )
    async with app_as(ws["ann"], model) as client:
        for body in ({"decision": "approved"}, {"decision": "rejected"}, {"outcome": "maybe"}, {}):
            r = await client.post(f"/api/approvals/{check['id']}", json=body)
            assert r.status_code == 400 and "happened" in r.json()["error"], body
        r = await client.post(f"/api/approvals/{action_id}", json={"outcome": "happened"})
        assert r.status_code == 400 and "approved or rejected" in r.json()["error"]

        assert (await client.post(f"/api/approvals/{check['id']}", json={"outcome": "stop"})).status_code == 200
        again = await client.post(f"/api/approvals/{check['id']}", json={"outcome": "happened"})
        assert again.status_code == 409 and again.json()["error"] == "That check has already been answered."
    [after] = await checks(ws, run_id)
    assert after["impact"]["outcomeCheck"]["answer"] == "stop", "answered once"


async def test_only_people_who_may_decide_can_answer(ws, monkeypatch, app_as):
    model = Model(call(("write_file", NOTE)), say("Wrote the note."), say("Wrote the note."))
    run_id = await asked_after_write(ws, monkeypatch, model)
    [check] = await checks(ws, run_id)
    seed = ws["seed"]
    bob = await seed.person("Bob")
    await seed.join(bob["id"], ws["ann"]["org"], "builder")
    await seed.sql(
        "update users set active_org_id = cast(:o as uuid) where id = cast(:u as uuid)", o=ws["ann"]["org"], u=bob["id"]
    )
    async with app_as(bob, model) as client:
        listed = (await client.get("/api/approvals")).json()["approvals"]
        assert [(a["canDecide"], a["blocked"]) for a in listed] == [(False, CANNOT_DECIDE)]
        r = await client.post(f"/api/approvals/{check['id']}", json={"outcome": "happened"})
    assert r.status_code == 403 and r.json()["error"] == CANNOT_DECIDE
    assert (await checks(ws, run_id))[0]["status"] == "pending"
    [(action,)] = await seed.sql(
        "select action from audit_events where entity_id = :i order by id desc limit 1", i=check["id"]
    )
    assert action == "Outcome check answer refused"


async def test_a_check_raised_while_on_is_still_answerable_once_switched_off(ws, monkeypatch, app_as):
    model = Model(call(("write_file", NOTE)), say("Wrote the note."), say("Wrote the note."))
    run_id = await asked_after_write(ws, monkeypatch, model)
    [check] = await checks(ws, run_id)
    async with app_as(ws["ann"], model, outcome_checks_enabled=False) as client:
        r = await client.post(f"/api/approvals/{check['id']}", json={"outcome": "happened"})
    assert r.status_code == 200, r.text
    assert (await ws["row"](run_id))["status"] == "completed"


async def test_a_high_risk_did_not_happen_needs_a_note_but_happened_does_not(ws, monkeypatch, app_as):
    model = Model(call(("write_file", NOTE)), say("Wrote the note."), say("Wrote the note."))
    run_id = await asked_after_write(ws, monkeypatch, model)
    # Rated high once asked (rated high before, it would have been held for approval instead).
    monkeypatch.setitem(TOOLS, "write_file", TOOLS["write_file"]._replace(risk="high"))
    [check] = await checks(ws, run_id)
    async with app_as(ws["ann"], model) as client:
        for blank in (None, "", "   "):
            r = await client.post(f"/api/approvals/{check['id']}", json={"outcome": "did_not_happen", "comment": blank})
            assert r.status_code == 400
        assert (await client.post(f"/api/approvals/{check['id']}", json={"outcome": "happened"})).status_code == 200


# --- the shared database: the legacy Next.js app -------------------------------------------------


async def test_the_database_refuses_a_check_written_by_anything_else(ws, monkeypatch):
    model = Model(call(("write_file", NOTE)), say("Wrote the note."), say("Wrote the note."))
    run_id = await asked_after_write(ws, monkeypatch, model)
    [check] = await checks(ws, run_id)
    # What src/app/api/approvals/[id]/route.ts would send, were the row to reach it.
    with pytest.raises(DBAPIError, match="Outcome checks can only be created and answered"):
        await ws["seed"].sql(
            "update approvals set status = 'approved', decided_at = now() where id = cast(:i as uuid)", i=check["id"]
        )
    with pytest.raises(DBAPIError, match="Outcome checks can only be created and answered"):
        await ws["seed"].sql(
            """insert into approvals (run_id, org_id, tool, tool_use_id, payload, kind)
               values (cast(:r as uuid), cast(:o as uuid), 'write_file', 'x', '{}', 'outcome_check')""",
            r=run_id,
            o=ws["ann"]["org"],
        )
    assert (await checks(ws, run_id))[0]["status"] == "pending"
    # Ordinary approvals are not affected.
    await ws["seed"].sql(
        """insert into approvals (run_id, org_id, tool, tool_use_id, payload) values (cast(:r as uuid),
           cast(:o as uuid), 'send_email', 'y', '{}')""",
        r=run_id,
        o=ws["ann"]["org"],
    )


GUARD = Path(__file__).resolve().parents[2] / "src" / "lib" / "approval-kind.ts"


def next_guard(alias: str) -> str:
    """The SQL the Next.js app adds to every approvals read, taken from its source."""
    [template] = re.findall(r"return `([^`]+)`;", GUARD.read_text(encoding="utf-8"))
    return template.replace("${alias}", alias)


async def test_the_next_js_reads_leave_checks_out(ws, monkeypatch):
    model = Model(call(("write_file", NOTE)), say("Wrote the note."), say("Wrote the note."))
    run_id = await asked_after_write(ws, monkeypatch, model)
    await ws["seed"].sql(
        """insert into approvals (run_id, org_id, tool, tool_use_id, payload) values (cast(:r as uuid),
           cast(:o as uuid), 'send_email', 'z', '{}')""",
        r=run_id,
        o=ws["ann"]["org"],
    )
    rows = await ws["seed"].sql(
        f"select tool from approvals ap where ap.run_id = cast(:r as uuid) and {next_guard('ap')}", r=run_id
    )
    assert rows == [("send_email",)]
    # And on a database not yet migrated (no kind column), every approval is still read.
    [(n,)] = await ws["seed"].sql(
        f"""with approvals as (select id, run_id, tool from public.approvals where run_id = cast(:r as uuid))
            select count(*) from approvals where {next_guard("approvals")}""",
        r=run_id,
    )
    assert n == 2
