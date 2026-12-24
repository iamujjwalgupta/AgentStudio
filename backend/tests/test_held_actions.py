"""A held action is checked before anyone is asked to approve it. Phase 0 found an
approved payment hold refused when it ran, because its reason ("… 5209; possible
bank-detail fraud") held a semicolon the single-statement check took for a second
statement: a person had approved what the platform would never carry out."""

import asyncio
import json
import os
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from app.llm import step
from tests.conftest import PASSWORD, TEST_DATABASE_URL, needs_db
from tests.test_figures import call, say

# One for each process, so that test files run side by side do not share it.
TABLE = f"zz_held_action_test_{os.getpid()}"
PURPOSE = "Hold the records whose bank account differs from the master."


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(step, "BACKOFF_SECONDS", 0)


@pytest.fixture
async def scratch():
    """A table of the test database for the agent to change, dropped afterwards."""
    engine = create_async_engine(TEST_DATABASE_URL)  # type: ignore[arg-type]
    async with engine.begin() as c:
        await c.execute(text(f"drop table if exists {TABLE}"))
        await c.execute(
            text(f"create table {TABLE} (id int primary key, hold boolean not null default false, reason text)")
        )
        await c.execute(text(f"insert into {TABLE} (id) values (1), (2), (3)"))

    async def rows() -> list[tuple[Any, ...]]:
        async with engine.connect() as c:
            return [
                tuple(r) for r in (await c.execute(text(f"select id, hold, reason from {TABLE} order by id"))).all()
            ]

    yield rows
    async with engine.begin() as c:
        await c.execute(text(f"drop table if exists {TABLE}"))
    await engine.dispose()


def spec(connection_id: str) -> dict[str, Any]:
    return {
        "name": "Holder",
        "steps": ["Hold what needs holding."],
        "sources": [{"connectionId": connection_id, "scope": "Holds only."}],
        "tools": [{"id": "sql_execute", "gate": "approval"}],
        "inputs": [],
        "output": {"format": "Short answer", "instructions": ""},
        "guardrails": {"maxSteps": 10},
    }


async def _start(api, seed, replies: list[httpx.Response]) -> tuple[Any, dict, str]:
    from app.security.crypto import encrypt
    from tests.conftest import make_settings

    secret = make_settings().auth_secret.get_secret_value()
    ann = await seed.person("Ann")
    await seed.sql(
        """insert into connections (org_id, name, kind, config, secret_enc)
           values (cast(:o as uuid), 'Gemini', 'gemini', '{}', :s)""",
        o=ann["org"],
        s=encrypt("gk", secret),
    )
    dsn = make_url(TEST_DATABASE_URL).set(drivername="postgresql").render_as_string(hide_password=False)  # type: ignore[arg-type]
    [(conn,)] = await seed.sql(
        """insert into connections (org_id, name, kind, config, secret_enc)
           values (cast(:o as uuid), 'Ledger', 'postgres', '{"allowWrites": true}', :s) returning id::text""",
        o=ann["org"],
        s=encrypt(dsn, secret),
    )
    agent = await seed.agent(ann["org"], "Holder", spec=spec(conn))
    return ann, {"agent": agent, "replies": replies}, conn


async def _wait(client: httpx.AsyncClient, run_id: str) -> dict:
    for _ in range(400):
        body = (await client.get(f"/api/runs/{run_id}")).json()
        if body["run"]["status"] not in ("running",):
            return body
        await asyncio.sleep(0.05)
    raise AssertionError("the run did not stop")


@needs_db
async def test_a_reason_with_a_semicolon_is_held_approved_and_carried_out(api, seed, scratch):
    hold = f"update {TABLE} set hold = true, reason = 'bank 7731 vs 5209; possible fraud' where id in (1, 2)"
    # The last reply answers the engine's look back at actions not used (present_result).
    replies = [call(("sql_execute", {"sql": hold, "purpose": PURPOSE})), say("Held 2 records."), say("Held 2 records.")]
    ann, s, _ = await _start(api, seed, replies)

    async with api(outside=lambda _r: replies.pop(0)) as client:
        assert (await client.post("/api/auth/login", json={"email": ann["email"], "password": PASSWORD})).is_success
        run_id = (await client.post("/api/runs", json={"agentId": s["agent"]})).json()["runId"]
        held = await _wait(client, run_id)
        assert held["run"]["status"] == "awaiting_approval"
        [approval] = held["approvals"]
        # What the person sees first: the change, worked out from the data.
        impact = approval["impact"]
        assert impact["summary"] == f"Set hold on 2 {TABLE.replace('_', ' ')}"
        assert (impact["count"], impact["key"], impact["keys"]) == (2, ["id"], [["1"], ["2"]])
        assert impact["changes"] == [
            {"column": "hold", "from": ["No"], "to": ["Yes"]},
            {"column": "reason", "from": ["—"], "to": ["bank 7731 vs 5209; possible fraud"]},
        ]
        assert impact["rows"][0] == {
            "fields": {"id": 1},
            "before": {"hold": False, "reason": None},
            "after": {"hold": True, "reason": "bank 7731 vs 5209; possible fraud"},
        }
        assert approval["payload"]["purpose"] == PURPOSE
        # Nothing was changed by working it out.
        assert await scratch() == [(1, False, None), (2, False, None), (3, False, None)]
        r = await client.post(f"/api/approvals/{approval['id']}", json={"decision": "approved"})
        assert r.json()["resumeError"] is None
        done = await _wait(client, run_id)

    assert done["run"]["status"] == "completed", done["run"]["error"]
    assert await scratch() == [
        (1, True, "bank 7731 vs 5209; possible fraud"),
        (2, True, "bank 7731 vs 5209; possible fraud"),
        (3, False, None),
    ]
    executed = [x for x in done["steps"] if x["tool"] == "sql_execute" and x["kind"] == "tool"]
    assert [x["title"] for x in executed] == ["Execute SQL write statement — approved and executed"]


@needs_db
async def test_an_action_the_platform_would_refuse_is_never_put_to_a_person(api, seed, scratch):
    two = f"update {TABLE} set hold = true where id = 1; delete from {TABLE}"
    replies = [
        call(("sql_execute", {"sql": two, "purpose": PURPOSE})),
        # No purpose: the person approving would not know why.
        call(("sql_execute", {"sql": f"update {TABLE} set hold = true where id = 1"})),
        # Nothing to change: nobody is asked to approve nothing.
        call(("sql_execute", {"sql": f"update {TABLE} set hold = true where id = 99", "purpose": PURPOSE})),
        # A statement the database would refuse.
        call(("sql_execute", {"sql": f"update {TABLE} set nope = true where id = 1", "purpose": PURPOSE})),
        say("I could not place the hold."),
        say("Not held."),
    ]
    sent: list[dict] = []

    def outside(req: httpx.Request) -> httpx.Response:
        sent.append(json.loads(req.content))
        return replies.pop(0)

    ann, s, _ = await _start(api, seed, replies)
    async with api(outside=outside) as client:
        assert (await client.post("/api/auth/login", json={"email": ann["email"], "password": PASSWORD})).is_success
        run_id = (await client.post("/api/runs", json={"agentId": s["agent"]})).json()["runId"]
        done = await _wait(client, run_id)

    assert done["run"]["status"] == "completed"
    assert done["approvals"] == []
    refused = [x for x in done["steps"] if x["tool"] == "sql_execute"]
    assert {(x["title"], x["status"]) for x in refused} == {
        ("Execute SQL write statement — refused before approval", "error")
    }
    told = [sent[n]["contents"][-1]["parts"][0]["functionResponse"]["response"]["error"] for n in (1, 2, 3, 4)]
    assert "Multiple SQL statements" in told[0] and "Nothing was sent for approval" in told[0]
    assert "Give purpose" in told[1]
    assert "would change no records" in told[2]
    assert "This change would fail" in told[3] and "nope" in told[3]
    assert await scratch() == [(1, False, None), (2, False, None), (3, False, None)]


@needs_db
async def test_an_approved_change_runs_only_on_the_records_approved(api, seed, scratch):
    from sqlalchemy.ext.asyncio import create_async_engine as engine_for

    hold = f"update {TABLE} set hold = true where hold = false and id < 3"
    replies = [call(("sql_execute", {"sql": hold, "purpose": PURPOSE})), say("Could not hold."), say("Not held.")]
    ann, s, _ = await _start(api, seed, replies)
    async with api(outside=lambda _r: replies.pop(0)) as client:
        assert (await client.post("/api/auth/login", json={"email": ann["email"], "password": PASSWORD})).is_success
        run_id = (await client.post("/api/runs", json={"agentId": s["agent"]})).json()["runId"]
        [approval] = (await _wait(client, run_id))["approvals"]
        assert approval["impact"]["keys"] == [["1"], ["2"]]
        # The data moves on between the approval request and the decision.
        e = engine_for(TEST_DATABASE_URL)  # type: ignore[arg-type]
        async with e.begin() as c:
            await c.execute(text(f"update {TABLE} set hold = true where id = 2"))
        await e.dispose()
        r = await client.post(f"/api/approvals/{approval['id']}", json={"decision": "approved"})
        assert r.json()["resumeError"] is None
        done = await _wait(client, run_id)

    # It would now change record 1 only, not the 1 and 2 approved: nothing is changed.
    assert await scratch() == [(1, False, None), (2, True, None), (3, False, None)]
    [failed] = [x for x in done["steps"] if x["tool"] == "sql_execute" and x["kind"] == "tool"]
    assert failed["status"] == "error"
    assert "no longer the ones approved (1 now, 2 approved), so nothing was changed" in failed["output"]["error"]
