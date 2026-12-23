"""The row-level security audit (app/db/rls_audit.py): every table has a rule, a statement that
reaches another workspace is found, one that says why is not, and nothing it does is kept."""

from collections.abc import AsyncIterator
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db import rls_audit, tenancy
from app.db.migrate import head_schema
from app.db.session import build_engine
from app.db.tenancy import ROWS, SHARED, cross_workspace, workspace
from tests.conftest import TEST_DATABASE_URL, make_settings, needs_db


def test_every_table_says_whose_its_rows_are():
    """A table added without a rule fails here: decide whose its rows are, or why nobody's."""
    tables = set(head_schema()) | {"alembic_version"}
    assert tables - ROWS.keys() - SHARED.keys() == set()
    assert (ROWS.keys() | SHARED.keys()) - tables == set()
    assert not ROWS.keys() & SHARED.keys() and all(SHARED.values())


def test_it_is_refused_in_production():
    with pytest.raises(ValidationError, match="RLS_AUDIT is refused"):
        make_settings(env="production", rls_audit=True)
    assert make_settings(rls_audit=False).rls_audit is False


@pytest.fixture
async def audited() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = build_engine(TEST_DATABASE_URL, rls_audit=True)  # type: ignore[arg-type]
    rls_audit.violations.clear()
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        rls_audit.violations.clear()
        await engine.dispose()


def found() -> list[str]:
    kinds = [v.kind for v in rls_audit.violations]
    rls_audit.violations.clear()
    return kinds


@needs_db
async def test_a_statement_that_reaches_another_workspace_is_found(audited, seed):
    ann, bob = await seed.person("Ann", owns="A"), await seed.person("Bob", owns="B")
    a, b = ann["org"], bob["org"]
    mine, theirs = await seed.agent(a, "Mine"), await seed.agent(b, "Theirs")
    ids = {"both": [mine, theirs]}

    async def run(sql: str, **p: Any) -> list[Any]:
        async with audited() as s:
            r = await s.execute(text(sql), p)
            rows = list(r.all()) if r.returns_rows else []
            await s.commit()
            return rows

    listed = "select name from agents where id::text = any(:both)"
    with workspace(a):
        # Its own rows: nothing to say.
        assert await run(listed + " and org_id = cast(:o as uuid)", o=a, **ids) == [("Mine",)]
        assert found() == []
        # The workspace forgotten: found, and the answer is what it always was.
        assert sorted(await run(listed, **ids)) == [("Mine",), ("Theirs",)]
        assert found() == ["read"]
        # A count is one row either way; its value gives it away.
        assert await run("select count(*) from agents where id::text = any(:both)", **ids) == [(2,)]
        assert found() == ["read"]
        # Through a parent: a version belongs to its agent's workspace.
        count = "select count(*) from agent_versions where agent_id = cast(:x as uuid)"
        assert await run(count, x=mine) == [(1,)] and found() == []
        assert await run(count, x=theirs) == [(1,)] and found() == ["read"]
        # Changing a row elsewhere, and putting one there.
        await run("update agents set name = 'Renamed' where id = cast(:x as uuid)", x=theirs)
        assert found() == ["write"]
        insert = "insert into skills (org_id, name, label) values (cast(:o as uuid), 'x', 'X') returning name"
        assert await run(insert, o=b) == [("x",)] and found() == ["write"]
        assert await run(insert, o=a) == [("x",)] and found() == []
        # Reaching across on purpose, with the reason.
        with cross_workspace("a test"):
            assert len(await run(listed, **ids)) == 2
        assert found() == []
    # Work for no one workspace (the scheduler) is not held to one.
    assert len(await run(listed, **ids)) == 2 and found() == []

    # What was tried first was undone: each change happened once.
    assert await seed.sql("select name from agents where id::text = :x", x=theirs) == [("Renamed",)]
    assert await seed.sql("select count(*) from skills where org_id::text in (:a, :b)", a=a, b=b) == [(2,)]
    assert tenancy.scope() == tenancy.Scope()


@needs_db
async def test_a_statement_that_fails_still_fails_the_same_way(audited, seed):
    ann = await seed.person("Ann", owns="A")
    with workspace(ann["org"]):
        async with audited() as s:
            with pytest.raises(Exception, match="no_such_column"):
                await s.execute(text("select no_such_column from agents"))
            await s.rollback()
            assert (await s.execute(text("select 1 from orgs where id = cast(:o as uuid)"), {"o": ann["org"]})).all()
    assert found() == []


@needs_db
async def test_rows_that_refer_to_another_workspace_are_found(audited, seed):
    ann, bob = await seed.person("Ann", owns="A"), await seed.person("Bob", owns="B")
    theirs = await seed.agent(bob["org"], "Theirs")
    engine = audited.kw["bind"]
    before = await rls_audit.audit_data(engine)
    assert not [p for p in before if theirs in p]
    [(run,)] = await seed.sql(
        """insert into runs (org_id, agent_id, status, input, spec)
           values (cast(:o as uuid), cast(:a as uuid), 'completed', 'PRIVATE WORDS', '{}') returning id::text""",
        o=ann["org"],
        a=theirs,
    )
    after = await rls_audit.audit_data(engine)
    [new] = [p for p in after if p not in before]
    assert "runs of another workspace's agent" in new and "PRIVATE" not in new
    await seed.sql("delete from runs where id::text = :r returning id", r=run)
