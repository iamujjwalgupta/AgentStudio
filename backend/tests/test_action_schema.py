"""The Phase 1b schema (migrations 0007-0010): what the database itself refuses.

0008: an outcome check is created and answered only by the Python app (the legacy Next.js
app, sharing the database, would otherwise treat it as an ordinary approval: Decision 6).
0009: the new run statuses. 0010: an action key names at most one row."""

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from tests.conftest import needs_db

pytestmark = needs_db

INSERT = (
    "insert into approvals (run_id, org_id, tool, tool_use_id, payload, kind)"
    " values (cast(:r as uuid), cast(:o as uuid), 'post_message', 'tu', '{}', :k) returning id::text"
)
AS_PYTHON = "select set_config('agent_studio.writer', 'python', true)"


@pytest.fixture
async def world(seed):
    ann = await seed.person("Ann")
    agent = await seed.agent(ann["org"], "Close checker")
    run_id = await seed.run(ann["org"], agent, status="running")
    return {"seed": seed, "org": ann["org"], "agent": agent, "run": run_id}


def refused(e: pytest.ExceptionInfo) -> bool:
    return "can only be created and answered in the Agent Studio app" in str(e.value)


async def test_an_approval_is_an_action_unless_it_says_otherwise(world):
    seed = world["seed"]
    await seed.sql(
        "insert into approvals (run_id, org_id, tool, tool_use_id, payload)"
        " values (cast(:r as uuid), cast(:o as uuid), 'send_email', 'tu', '{}')",
        r=world["run"],
        o=world["org"],
    )
    rows = await seed.sql("select kind from approvals where run_id = cast(:r as uuid)", r=world["run"])
    assert [r[0] for r in rows] == ["action"]
    with pytest.raises(IntegrityError):
        await seed.sql(INSERT, r=world["run"], o=world["org"], k="something_else")


async def test_only_the_python_app_writes_an_outcome_check(world):
    seed = world["seed"]
    with pytest.raises(DBAPIError) as e:
        await seed.sql(INSERT, r=world["run"], o=world["org"], k="outcome_check")
    assert refused(e)

    async with seed.engine.begin() as c:
        await c.execute(text(AS_PYTHON))
        check = (
            await c.execute(text(INSERT), {"r": world["run"], "o": world["org"], "k": "outcome_check"})
        ).scalar_one()
        await c.execute(text("update approvals set status = 'approved' where id = cast(:i as uuid)"), {"i": check})

    # Answering it, or turning it into an ordinary approval, from anywhere else is refused.
    for change in ("status = 'rejected'", "kind = 'action'"):
        with pytest.raises(DBAPIError) as e:
            await seed.sql(f"update approvals set {change} where id = cast(:i as uuid)", i=check)
        assert refused(e)
    # Nor can an ordinary approval be turned into one.
    plain = (await seed.sql(INSERT, r=world["run"], o=world["org"], k="action"))[0][0]
    with pytest.raises(DBAPIError) as e:
        await seed.sql("update approvals set kind = 'outcome_check' where id = cast(:i as uuid)", i=plain)
    assert refused(e)
    # Ordinary approvals are untouched, and deleting a run still takes its checks with it.
    await seed.sql("update approvals set status = 'approved' where id = cast(:i as uuid)", i=plain)
    await seed.sql("delete from runs where id = cast(:r as uuid)", r=world["run"])
    assert await seed.sql("select 1 from approvals where id = cast(:i as uuid)", i=check) == []


async def test_the_writer_setting_ends_with_its_transaction(world):
    async with world["seed"].engine.connect() as c:
        async with c.begin():
            await c.execute(text(AS_PYTHON))
        with pytest.raises(DBAPIError) as e:
            async with c.begin():
                await c.execute(text(INSERT), {"r": world["run"], "o": world["org"], "k": "outcome_check"})
        assert refused(e)


@pytest.mark.parametrize("status", ["awaiting_outcome_check", "cancelled", "running", "awaiting_approval"])
async def test_a_run_takes_the_new_statuses(world, status):
    seed = world["seed"]
    await seed.sql(
        "update runs set status = :s, cancel_requested_at = now() where id = cast(:r as uuid)", s=status, r=world["run"]
    )
    rows = await seed.sql("select status, cancel_requested_at is not null from runs where id = cast(:r as uuid)",
                          r=world["run"])  # fmt: skip
    assert tuple(rows[0]) == (status, True)


async def test_a_run_refuses_an_unknown_status(world):
    with pytest.raises(IntegrityError):
        await world["seed"].sql("update runs set status = 'paused' where id = cast(:r as uuid)", r=world["run"])


async def test_an_action_key_names_one_row(world):
    seed, org, agent = world["seed"], world["org"], world["agent"]
    child = await seed.run(org, agent)
    other = await seed.run(org, agent)
    await seed.sql("update runs set parent_action_key = 'k1' where id = cast(:r as uuid)", r=child)
    with pytest.raises(IntegrityError):
        await seed.sql("update runs set parent_action_key = 'k1' where id = cast(:r as uuid)", r=other)

    doc = "insert into documents (org_id, name, path, action_key) values (cast(:o as uuid), 'a.md', :p, :k)"
    await seed.sql(doc, o=org, p="/x/1", k="k2")
    with pytest.raises(IntegrityError):
        await seed.sql(doc, o=org, p="/x/2", k="k2")

    out = "insert into deliverables (org_id, run_id, agent_id, spec, action_key) values" \
          " (cast(:o as uuid), cast(:r as uuid), cast(:a as uuid), '{}', :k)"  # fmt: skip
    await seed.sql(out, o=org, r=child, a=agent, k="k3")
    with pytest.raises(IntegrityError):
        await seed.sql(out, o=org, r=other, a=agent, k="k3")

    # Rows written without a key (everything today) are unaffected.
    for i in range(2):
        await seed.sql(doc, o=org, p=f"/y/{i}", k=None)


async def test_the_action_log_refuses_an_unknown_state(world):
    with pytest.raises(IntegrityError):
        await world["seed"].sql(
            "insert into action_log (run_id, org_id, tool, tool_call_id, idempotency_key, state, request_digest)"
            " values (cast(:r as uuid), cast(:o as uuid), 't', 'c', 'k', 'maybe', 'd')",
            r=world["run"],
            o=world["org"],
        )
