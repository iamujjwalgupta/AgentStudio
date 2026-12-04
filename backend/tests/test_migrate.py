"""The deploy's migration job (app/db/migrate.py): what it decides for each kind of
database, the schema check that guards stamping a database the Next.js app built, and
that the committed baseline snapshot is the schema Alembic actually builds."""

import json

import pytest
from sqlalchemy import create_engine

from app.db.migrate import SNAPSHOT, compare, head_schema, live_schema, plan, state_of
from tests.conftest import TEST_DATABASE_URL, needs_db

EXPECTED = {
    "orgs": {"id": {"type": "uuid", "nullable": "NO"}, "name": {"type": "text", "nullable": "NO"}},
    "runs": {"id": {"type": "uuid", "nullable": "NO"}, "chat_id": {"type": "uuid", "nullable": "YES"}},
    "agent_eval_suites": {"id": {"type": "uuid", "nullable": "NO"}},
}


def test_a_complete_database_may_be_stamped():
    live = json.loads(json.dumps(EXPECTED))
    del live["agent_eval_suites"]  # made by the Next.js app only when first needed
    live["orgs"]["extra"] = {"type": "text", "nullable": "YES"}  # more than the baseline is fine
    live["other"] = {"x": {"type": "int", "nullable": "YES"}}
    gaps = compare(live, EXPECTED)
    assert gaps == {"missing": [], "differs": []}
    assert plan("nextjs", gaps) == ["stamp 0001", "upgrade head"]


def test_a_database_lacking_part_of_the_baseline_stops_the_job():
    live = json.loads(json.dumps(EXPECTED))
    del live["runs"]["chat_id"]
    live["orgs"]["name"]["type"] = "character varying"
    live["orgs"]["id"]["nullable"] = "YES"
    gaps = compare(live, EXPECTED)
    assert gaps["missing"] == ["column orgs.name: character varying, the baseline has text", "column runs.chat_id"]
    assert gaps["differs"] == ["column orgs.id: nullable YES, the baseline NO"]
    assert plan("nextjs", gaps) == []


@pytest.mark.parametrize("state", ["managed", "empty"])
def test_managed_and_empty_databases_upgrade(state):
    assert plan(state, None) == ["upgrade head"]


@needs_db
def test_the_snapshot_is_the_schema_alembic_builds():
    """The test database is built by `alembic upgrade head` (CI does it), so it must match
    the baseline's snapshot plus what later migrations add (AFTER_BASELINE in
    app/db/migrate.py) exactly. A migration that changes tables or columns adds its
    change there; the snapshot itself stays the baseline's."""
    engine = create_engine(TEST_DATABASE_URL.replace("+asyncpg", "+psycopg"))
    try:
        with engine.connect() as conn:
            state, version = state_of(conn)
            live = live_schema(conn)
    finally:
        engine.dispose()
    assert state == "managed" and version
    assert live == head_schema()
    # The baseline alone is what a Next.js-built database is held to before stamping.
    assert compare(live, json.loads(SNAPSHOT.read_text(encoding="utf-8")))["missing"] == []
