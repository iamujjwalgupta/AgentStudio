"""Bringing a database's schema up to date, for the deploy's migration job.

    python -m app.db.migrate            migrate (the deploy job runs this)
    python -m app.db.migrate --check    say what it would do, changing nothing
    python -m app.db.migrate --snapshot write the baseline's tables and columns as read
                                        from this database (a development step, after
                                        building one with `alembic upgrade head`)

Three kinds of database, three answers:

- managed (Alembic has a version table): `alembic upgrade head`.
- empty (no Agent Studio tables): `alembic upgrade head`, which builds the baseline.
- built by the Next.js app (its tables, no version table): the baseline is already
  there, so it is recorded rather than run (`alembic stamp 0001`), then `upgrade head`.
  The baseline SQL is never run on such a database: it carries one-time backfills that
  are on hold. Before stamping, the live tables and columns are compared with the
  baseline's (schema_snapshot.json); anything missing stops the job with the list, and
  nothing is changed.

Only one migration runs at a time (a Postgres advisory lock), so two deploys racing
cannot both stamp or upgrade. Schema changes from here on are Alembic migrations only;
db/schema.sql (the Next.js app's) is frozen.
"""

import json
import sys
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, create_engine, text

from app.core.config import get_settings

HERE = Path(__file__).resolve().parent
SNAPSHOT = HERE / "schema_snapshot.json"
ALEMBIC_INI = HERE.parents[1] / "alembic.ini"
BASELINE = "0001"
LOCK_KEY = 7_420_011  # pg_advisory_lock key: "only one migration at a time"
# Created by the Next.js app only when a feature first needs them (src/lib/evals.ts), so
# a database it built may lack them; the Python app does not use them.
OPTIONAL_TABLES = {"agent_eval_suites", "agent_eval_runs"}

Schema = dict[str, dict[str, dict[str, str]]]  # table -> column -> {"type", "nullable"}

# What migrations after the baseline add. The snapshot stays the baseline's (0001): it
# decides whether a Next.js-built database can be stamped at 0001, which it could not
# if it listed columns that only a later migration creates. A database at head has the
# snapshot's columns plus these.
AFTER_BASELINE: Schema = {
    "runs": {
        "review": {"type": "jsonb", "nullable": "YES"},  # 0002
        "cancel_requested_at": {"type": "timestamp with time zone", "nullable": "YES"},  # 0009
        "parent_action_key": {"type": "text", "nullable": "YES"},  # 0010
        "resumable": {"type": "boolean", "nullable": "NO"},  # 0011
        "recovery_attempts": {"type": "integer", "nullable": "NO"},  # 0011
        "lease_owner": {"type": "uuid", "nullable": "YES"},  # 0012
        "eval_result_id": {"type": "uuid", "nullable": "YES"},  # 0013
    },
    "approvals": {
        "impact": {"type": "jsonb", "nullable": "YES"},  # 0003
        "kind": {"type": "text", "nullable": "NO"},  # 0008
    },
    "documents": {
        "run_id": {"type": "uuid", "nullable": "YES"},  # 0004
        "action_key": {"type": "text", "nullable": "YES"},  # 0010
    },
    "deliverables": {"action_key": {"type": "text", "nullable": "YES"}},  # 0010
    "run_steps": {"flags": {"type": "jsonb", "nullable": "YES"}},  # 0016
    "usage_events": {"replayed": {"type": "boolean", "nullable": "NO"}},  # 0005
    "skills": {"version": {"type": "integer", "nullable": "NO"}},  # 0017
    "skill_versions": {  # 0017
        "id": {"type": "uuid", "nullable": "NO"},
        "org_id": {"type": "uuid", "nullable": "NO"},
        "skill_id": {"type": "uuid", "nullable": "NO"},
        "version": {"type": "integer", "nullable": "NO"},
        "name": {"type": "text", "nullable": "NO"},
        "label": {"type": "text", "nullable": "NO"},
        "description": {"type": "text", "nullable": "NO"},
        "instructions": {"type": "text", "nullable": "NO"},
        "extra": {"type": "jsonb", "nullable": "NO"},
        "files": {"type": "jsonb", "nullable": "NO"},
        "note": {"type": "text", "nullable": "NO"},
        "created_by": {"type": "uuid", "nullable": "YES"},
        "created_at": {"type": "timestamp with time zone", "nullable": "NO"},
    },
    "skill_blobs": {  # 0017
        "org_id": {"type": "uuid", "nullable": "NO"},
        "sha256": {"type": "text", "nullable": "NO"},
        "content": {"type": "bytea", "nullable": "NO"},
        "created_at": {"type": "timestamp with time zone", "nullable": "NO"},
    },
    "mcp_tools": {  # 0018
        "id": {"type": "uuid", "nullable": "NO"},
        "org_id": {"type": "uuid", "nullable": "NO"},
        "connection_id": {"type": "uuid", "nullable": "NO"},
        "name": {"type": "text", "nullable": "NO"},
        "tool_id": {"type": "text", "nullable": "NO"},
        "title": {"type": "text", "nullable": "NO"},
        "description": {"type": "text", "nullable": "NO"},
        "input_schema": {"type": "jsonb", "nullable": "NO"},
        "annotations": {"type": "jsonb", "nullable": "NO"},
        "digest": {"type": "text", "nullable": "NO"},
        "status": {"type": "text", "nullable": "NO"},
        "effect": {"type": "text", "nullable": "YES"},
        "repeatable": {"type": "boolean", "nullable": "NO"},
        "offered": {"type": "boolean", "nullable": "NO"},
        "previous": {"type": "jsonb", "nullable": "YES"},
        "rated_by": {"type": "uuid", "nullable": "YES"},
        "rated_at": {"type": "timestamp with time zone", "nullable": "YES"},
        "created_at": {"type": "timestamp with time zone", "nullable": "NO"},
        "seen_at": {"type": "timestamp with time zone", "nullable": "NO"},
    },
    "oauth_clients": {  # 0018
        "connection_id": {"type": "uuid", "nullable": "NO"},
        "org_id": {"type": "uuid", "nullable": "NO"},
        "url": {"type": "text", "nullable": "NO"},
        "redirect_uri": {"type": "text", "nullable": "NO"},
        "service": {"type": "jsonb", "nullable": "NO"},
        "client_id": {"type": "text", "nullable": "NO"},
        "client_secret_enc": {"type": "text", "nullable": "YES"},
        "auth_method": {"type": "text", "nullable": "NO"},
        "created_at": {"type": "timestamp with time zone", "nullable": "NO"},
    },
    "oauth_tokens": {  # 0018
        "id": {"type": "uuid", "nullable": "NO"},
        "org_id": {"type": "uuid", "nullable": "NO"},
        "connection_id": {"type": "uuid", "nullable": "NO"},
        "user_id": {"type": "uuid", "nullable": "NO"},
        "access_enc": {"type": "text", "nullable": "NO"},
        "refresh_enc": {"type": "text", "nullable": "YES"},
        "expires_at": {"type": "timestamp with time zone", "nullable": "YES"},
        "scope": {"type": "text", "nullable": "YES"},
        "wanted_scope": {"type": "text", "nullable": "YES"},
        "created_at": {"type": "timestamp with time zone", "nullable": "NO"},
        "updated_at": {"type": "timestamp with time zone", "nullable": "NO"},
    },
    "oauth_states": {  # 0018
        "state_digest": {"type": "text", "nullable": "NO"},
        "org_id": {"type": "uuid", "nullable": "NO"},
        "user_id": {"type": "uuid", "nullable": "NO"},
        "connection_id": {"type": "uuid", "nullable": "NO"},
        "verifier_enc": {"type": "text", "nullable": "NO"},
        "scope": {"type": "text", "nullable": "YES"},
        "created_at": {"type": "timestamp with time zone", "nullable": "NO"},
        "expires_at": {"type": "timestamp with time zone", "nullable": "NO"},
    },
    "adk_sessions": {  # 0006
        "id": {"type": "text", "nullable": "NO"},
        "app_name": {"type": "text", "nullable": "NO"},
        "user_id": {"type": "text", "nullable": "NO"},
        "state": {"type": "jsonb", "nullable": "NO"},
        "created_at": {"type": "timestamp with time zone", "nullable": "NO"},
        "updated_at": {"type": "timestamp with time zone", "nullable": "NO"},
    },
    "adk_events": {  # 0006
        "session_id": {"type": "text", "nullable": "NO"},
        "seq": {"type": "integer", "nullable": "NO"},
        "event": {"type": "jsonb", "nullable": "NO"},
        "created_at": {"type": "timestamp with time zone", "nullable": "NO"},
    },
    "action_log": {  # 0007
        "id": {"type": "uuid", "nullable": "NO"},
        "run_id": {"type": "uuid", "nullable": "NO"},
        "org_id": {"type": "uuid", "nullable": "NO"},
        "tool": {"type": "text", "nullable": "NO"},
        "tool_call_id": {"type": "text", "nullable": "NO"},
        "idempotency_key": {"type": "text", "nullable": "NO"},
        "state": {"type": "text", "nullable": "NO"},
        "request_digest": {"type": "text", "nullable": "NO"},
        "result_ref": {"type": "jsonb", "nullable": "YES"},
        "error": {"type": "text", "nullable": "YES"},
        "created_at": {"type": "timestamp with time zone", "nullable": "NO"},
        "updated_at": {"type": "timestamp with time zone", "nullable": "NO"},
        "attempted_as": {"type": "text", "nullable": "YES"},  # 0012
    },
    "eval_cases": {  # 0013
        "id": {"type": "uuid", "nullable": "NO"},
        "org_id": {"type": "uuid", "nullable": "NO"},
        "agent_id": {"type": "uuid", "nullable": "NO"},
        "name": {"type": "text", "nullable": "NO"},
        "message": {"type": "text", "nullable": "NO"},
        "inputs": {"type": "jsonb", "nullable": "NO"},
        "on_approval": {"type": "text", "nullable": "NO"},
        "approval_note": {"type": "text", "nullable": "NO"},
        "answers": {"type": "jsonb", "nullable": "NO"},
        "checks": {"type": "jsonb", "nullable": "NO"},
        "enabled": {"type": "boolean", "nullable": "NO"},
        "source_run_id": {"type": "uuid", "nullable": "YES"},
        "created_by": {"type": "uuid", "nullable": "YES"},
        "created_at": {"type": "timestamp with time zone", "nullable": "NO"},
        "updated_at": {"type": "timestamp with time zone", "nullable": "NO"},
    },
    "eval_batches": {  # 0013
        "id": {"type": "uuid", "nullable": "NO"},
        "org_id": {"type": "uuid", "nullable": "NO"},
        "agent_id": {"type": "uuid", "nullable": "NO"},
        "mode": {"type": "text", "nullable": "NO"},
        "status": {"type": "text", "nullable": "NO"},
        "variants": {"type": "jsonb", "nullable": "NO"},
        "max_usd": {"type": "numeric", "nullable": "NO"},
        "spent_usd": {"type": "numeric", "nullable": "NO"},
        "error": {"type": "text", "nullable": "YES"},
        "started_by": {"type": "uuid", "nullable": "YES"},
        "started_at": {"type": "timestamp with time zone", "nullable": "NO"},
        "ended_at": {"type": "timestamp with time zone", "nullable": "YES"},
        "heartbeat_at": {"type": "timestamp with time zone", "nullable": "NO"},
        "cancel_requested_at": {"type": "timestamp with time zone", "nullable": "YES"},
    },
    "eval_results": {  # 0013
        "id": {"type": "uuid", "nullable": "NO"},
        "batch_id": {"type": "uuid", "nullable": "NO"},
        "case_id": {"type": "uuid", "nullable": "YES"},
        "case_name": {"type": "text", "nullable": "NO"},
        "case_data": {"type": "jsonb", "nullable": "NO"},
        "variant": {"type": "text", "nullable": "NO"},
        "position": {"type": "integer", "nullable": "NO"},
        "status": {"type": "text", "nullable": "NO"},
        "run_id": {"type": "uuid", "nullable": "YES"},
        "checks": {"type": "jsonb", "nullable": "NO"},
        "reason": {"type": "text", "nullable": "YES"},
        "spent_usd": {"type": "numeric", "nullable": "NO"},
        "run_cost_usd": {"type": "numeric", "nullable": "NO"},
        "tokens": {"type": "bigint", "nullable": "NO"},
        "steps": {"type": "integer", "nullable": "NO"},
        "started_at": {"type": "timestamp with time zone", "nullable": "YES"},
        "ended_at": {"type": "timestamp with time zone", "nullable": "YES"},
    },
    "eval_recordings": {  # 0013
        "id": {"type": "uuid", "nullable": "NO"},
        "case_id": {"type": "uuid", "nullable": "NO"},
        "spec_hash": {"type": "text", "nullable": "NO"},
        "case_hash": {"type": "text", "nullable": "NO"},
        "data": {"type": "json", "nullable": "NO"},
        "created_at": {"type": "timestamp with time zone", "nullable": "NO"},
    },
    "security_policies": {  # 0015
        "org_id": {"type": "uuid", "nullable": "NO"},
        "policy": {"type": "jsonb", "nullable": "NO"},
        "updated_by": {"type": "uuid", "nullable": "YES"},
        "updated_at": {"type": "timestamp with time zone", "nullable": "NO"},
    },
    "limit_counters": {  # 0014
        "key": {"type": "text", "nullable": "NO"},
        "hits": {"type": "ARRAY", "nullable": "NO"},
        "locked_until": {"type": "timestamp with time zone", "nullable": "YES"},
        "expires_at": {"type": "timestamp with time zone", "nullable": "NO"},
    },
}


def head_schema() -> Schema:
    """The schema `alembic upgrade head` builds: the baseline plus later migrations."""
    out: Schema = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    for table, columns in AFTER_BASELINE.items():
        out.setdefault(table, {}).update(columns)
    return out


def live_schema(conn: Connection) -> Schema:
    """The tables and columns in the connection's schema (its search_path's first)."""
    rows = conn.execute(
        text(
            """select table_name, column_name, data_type, is_nullable
                 from information_schema.columns
                where table_schema = current_schema() and table_name <> 'alembic_version'
                order by table_name, ordinal_position"""
        )
    ).all()
    out: Schema = {}
    for table, column, kind, nullable in rows:
        out.setdefault(table, {})[column] = {"type": kind, "nullable": nullable}
    return out


def compare(live: Schema, expected: Schema) -> dict[str, list[str]]:
    """What the live schema lacks of the expected one ("missing", which blocks a stamp),
    and where it differs in a way that does not ("differs"). Extra tables and columns
    are fine: the baseline is the least a database must have."""
    missing: list[str] = []
    differs: list[str] = []
    for table, columns in sorted(expected.items()):
        if table not in live:
            if table not in OPTIONAL_TABLES:
                missing.append(f"table {table}")
            continue
        for column, want in columns.items():
            have = live[table].get(column)
            if have is None:
                missing.append(f"column {table}.{column}")
            elif have["type"] != want["type"]:
                missing.append(f"column {table}.{column}: {have['type']}, the baseline has {want['type']}")
            elif have["nullable"] != want["nullable"]:
                differs.append(f"column {table}.{column}: nullable {have['nullable']}, the baseline {want['nullable']}")
    return {"missing": missing, "differs": differs}


def state_of(conn: Connection) -> tuple[str, str | None]:
    """("managed", version) / ("empty", None) / ("nextjs", None)."""
    if conn.execute(text("select to_regclass('alembic_version') is not null")).scalar():
        version = conn.execute(text("select version_num from alembic_version")).scalar()
        return "managed", version
    if conn.execute(text("select to_regclass('orgs') is not null")).scalar():
        return "nextjs", None
    return "empty", None


def plan(state: str, gaps: dict[str, list[str]] | None) -> list[str]:
    """What migrating would do, as Alembic commands; [] when it must stop."""
    if state in ("managed", "empty"):
        return ["upgrade head"]
    assert gaps is not None
    return [] if gaps["missing"] else [f"stamp {BASELINE}", "upgrade head"]


def _alembic() -> Any:
    """Alembic's settings; its env.py reads the database from the same settings as here."""
    from alembic.config import Config

    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option("script_location", str(ALEMBIC_INI.parent / "migrations"))
    return cfg


def _report(state: str, version: str | None, gaps: dict[str, list[str]] | None, steps: list[str]) -> None:
    print(f"database: {state}" + (f" (at {version})" if version else ""))
    if gaps:
        for m in gaps["missing"]:
            print(f"  missing  {m}")
        for d in gaps["differs"]:
            print(f"  differs  {d}")
    print("plan: " + (", then ".join(steps) if steps else "stop: the database lacks part of the baseline"))


def main(argv: list[str]) -> int:
    engine = create_engine(get_settings().migration_url)
    try:
        return _run(engine, argv)
    finally:
        engine.dispose()


def _run(engine: Any, argv: list[str]) -> int:
    if "--snapshot" in argv:
        with engine.connect() as conn:
            schema = live_schema(conn)
        # LF on every machine, as the repository keeps it.
        with SNAPSHOT.open("w", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(schema, indent=1, sort_keys=True) + "\n")
        print(f"wrote {SNAPSHOT}")
        return 0

    check = "--check" in argv
    expected: Schema = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    with engine.connect() as conn:
        if check:
            # Nothing a check does may write, whatever the code below does.
            conn.execute(text("set transaction read only"))
        else:
            conn.execute(text("select pg_advisory_lock(:k)"), {"k": LOCK_KEY})
            conn.commit()
        try:
            state, version = state_of(conn)
            gaps = compare(live_schema(conn), expected) if state == "nextjs" else None
            steps = plan(state, gaps)
            _report(state, version, gaps, steps)
            if check or not steps:
                return 0 if steps else 1
            from alembic import command

            cfg = _alembic()
            for s in steps:
                verb, target = s.split(" ", 1)
                print(f"alembic {s}")
                (command.stamp if verb == "stamp" else command.upgrade)(cfg, target)
            with engine.connect() as after:
                print(f"now at {after.execute(text('select version_num from alembic_version')).scalar()}")
            return 0
        finally:
            if not check:
                conn.execute(text("select pg_advisory_unlock(:k)"), {"k": LOCK_KEY})
                conn.commit()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
