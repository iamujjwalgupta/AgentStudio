"""Set up, reset and tear down the Phase 0 lighthouse workspace.

    uv run python -m phase0.setup_lighthouse              # create or refresh everything
    uv run python -m phase0.setup_lighthouse --stage B04  # prepare one eval case
    uv run python -m phase0.setup_lighthouse --reset-ledger
    uv run python -m phase0.setup_lighthouse --status
    uv run python -m phase0.setup_lighthouse --teardown   # remove all of it

What it creates (docs/adr/phase-0-plan.md, preparation step 1):
- ap_demo_test: a copy of the AP ledger ap_demo (CREATE DATABASE ... TEMPLATE; the
  source is only read), with the payment holds agents placed in October removed, so
  every case starts from the same ledger (data/ap_duplicate/ledger-baseline.json).
- In agent_studio_v2 only: the workspace "Phase 0 Lighthouse" with an admin, the three
  agents frozen in data/agents (skills and the ledger connection replaced by test
  copies; agent A's monthly schedule removed), a Gemini connection when a key is
  given, a spend cap, and every eval case's input documents.

The Gemini key is read from PHASE0_GEMINI_API_KEY (environment or backend/.env) and
stored encrypted on the workspace's Gemini connection only, so no other workspace or
process uses it. Without it, runs fall back to the API server's GEMINI_API_KEY, if any.
"""

import argparse
import asyncio
import json
import secrets
import shutil
from pathlib import Path
from typing import Any

import asyncpg
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from app.security.crypto import encrypt
from app.security.passwords import hash_password
from phase0.lighthouse import (
    ADK_TWINS,
    AGENTS,
    DATA,
    EVALS,
    GEMINI_CONNECTION_ID,
    LEDGER_CONNECTION_ID,
    LEDGER_CONNECTION_NAME,
    LEDGER_DB,
    LEDGER_SOURCE,
    ORG_ID,
    ORG_NAME,
    OWNER_EMAIL,
    OWNER_ID,
    OWNER_NAME,
    REPO,
    agent_id,
    read_json,
    server_dsn,
    setting,
    skill_id,
    test_database_url,
    write_json,
)

LEDGER_BASELINE = DATA / "ap_duplicate" / "ledger-baseline.json"
LEDGER_STATES = DATA / "ap_duplicate" / "ledger-states.json"
MIMES = {
    ".csv": "text/csv",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".md": "text/markdown",
}
HOLD_COLUMNS = ("payment_hold", "hold_reason", "held_at")


def storage_root() -> Path:
    raw = setting("STORAGE_DIR") or "../storage"
    path = Path(raw)
    return (path if path.is_absolute() else (Path(__file__).resolve().parents[1] / path)).resolve()


# ── The ledger copy ─────────────────────────────────────────────────────────────


async def _ledger_exists(url: str) -> bool:
    conn = await asyncpg.connect(server_dsn(url, "postgres"))
    try:
        return bool(await conn.fetchval("select 1 from pg_database where datname = $1", LEDGER_DB))
    finally:
        await conn.close()


async def _create_ledger(url: str) -> None:
    conn = await asyncpg.connect(server_dsn(url, "postgres"))
    try:
        try:
            await conn.execute(f'create database "{LEDGER_DB}" template "{LEDGER_SOURCE}"')
        except asyncpg.ObjectInUseError as e:
            raise SystemExit(
                f"Could not copy {LEDGER_SOURCE}: another session is connected to it. Close it and run again. ({e})"
            ) from e
    finally:
        await conn.close()


async def _drop_ledger(url: str) -> None:
    conn = await asyncpg.connect(server_dsn(url, "postgres"))
    try:
        await conn.execute(f'drop database if exists "{LEDGER_DB}" with (force)')
    finally:
        await conn.close()


async def ledger_checksums(conn: asyncpg.Connection) -> dict[str, str]:
    """md5 of each table's rows in key order: equal checksums mean equal data."""
    out = {}
    for table, key in (("vendors", "vendor_id"), ("invoices", "invoice_id"), ("payments", "payment_id")):
        out[table] = await conn.fetchval(f"select md5(string_agg(t::text, '|' order by {key})) from {table} t")
    return out


async def reset_ledger(url: str, *, first_time: bool = False) -> dict[str, Any]:
    """Removes every payment hold, so the ledger is as it was before any agent ran,
    then checks it against the recorded baseline."""
    conn = await asyncpg.connect(server_dsn(url, LEDGER_DB))
    try:
        cleared = await conn.fetch(
            """update invoices set payment_hold = false, hold_reason = null, held_at = null
                where payment_hold or hold_reason is not null or held_at is not null
            returning invoice_id"""
        )
        sums = await ledger_checksums(conn)
        rows = {t: await conn.fetchval(f"select count(*) from {t}") for t in ("vendors", "invoices", "payments")}
    finally:
        await conn.close()
    ids = sorted(r["invoice_id"] for r in cleared)
    if first_time and not LEDGER_BASELINE.exists():
        write_json(
            LEDGER_BASELINE,
            {
                "source": LEDGER_SOURCE,
                "note": "ap_demo_test after copying ap_demo and removing every payment hold. The holds "
                "removed were all placed by agent B's approved hold statements in October 2026.",
                "holdsRemovedOnCopy": ids,
                "rows": rows,
                "checksums": sums,
            },
        )
    baseline = read_json(LEDGER_BASELINE)
    if sums != baseline["checksums"]:
        raise SystemExit(
            "The ledger copy differs from data/ap_duplicate/ledger-baseline.json beyond payment holds. "
            "Recreate it with --recreate-ledger. If ap_demo itself changed, the answer keys may be stale."
        )
    return {"cleared": ids, "rows": rows}


async def apply_ledger_state(url: str, state: str) -> None:
    """A named starting state for one case (data/ap_duplicate/ledger-states.json)."""
    if state == "baseline":
        return
    holds = read_json(LEDGER_STATES)[state]["holds"]
    conn = await asyncpg.connect(server_dsn(url, LEDGER_DB))
    try:
        for h in holds:
            await conn.execute(
                """update invoices set payment_hold = true, hold_reason = $2, held_at = cast($3::text as timestamptz)
                    where invoice_id = $1""",
                h["invoiceId"],
                h["reason"],
                h.get("heldAt"),
            )
    finally:
        await conn.close()


# ── The workspace ───────────────────────────────────────────────────────────────


def test_spec(key: str, fixture: dict[str, Any]) -> dict[str, Any]:
    """The frozen spec with its test replacements: skills and the ledger connection point
    at the workspace's copies, and agent A runs only when started (no schedule)."""
    spec = json.loads(json.dumps(fixture["spec"]))
    spec["skills"] = [skill_id(key)] if spec.get("skills") else []
    if spec.get("sources"):
        spec["sources"] = [{**s, "connectionId": LEDGER_CONNECTION_ID} for s in spec["sources"]]
    if (spec.get("trigger") or {}).get("type") == "schedule":
        spec["trigger"] = {"type": "manual"}
    if AGENTS[key].get("model"):
        spec["model"] = AGENTS[key]["model"]
    if AGENTS[key].get("maxSteps"):
        spec["guardrails"] = {**(spec.get("guardrails") or {}), "maxSteps": AGENTS[key]["maxSteps"]}
    return spec


async def _upsert_workspace(c: AsyncConnection, password: str | None, monthly_usd: float, daily_usd: float) -> None:
    await c.execute(
        text(
            """insert into orgs (id, name, timezone, monthly_cap_usd)
               values (cast(:o as uuid), :n, 'Asia/Kolkata', :cap)
               on conflict (id) do update set name = excluded.name, monthly_cap_usd = excluded.monthly_cap_usd"""
        ),
        {"o": ORG_ID, "n": ORG_NAME, "cap": monthly_usd},
    )
    exists = (await c.execute(text("select 1 from users where id = cast(:u as uuid)"), {"u": OWNER_ID})).first()
    if not exists:
        await c.execute(
            text(
                """insert into users (id, org_id, active_org_id, email, name, password_hash, role)
                   values (cast(:u as uuid), cast(:o as uuid), cast(:o as uuid), :e, :n, :h, 'admin')"""
            ),
            {"u": OWNER_ID, "o": ORG_ID, "e": OWNER_EMAIL, "n": OWNER_NAME, "h": hash_password(password or "")},
        )
        await c.execute(
            text(
                "insert into memberships (user_id, org_id, role) values (cast(:u as uuid), cast(:o as uuid), 'admin')"
            ),
            {"u": OWNER_ID, "o": ORG_ID},
        )
    elif password:
        await c.execute(
            text("update users set password_hash = :h where id = cast(:u as uuid)"),
            {"u": OWNER_ID, "h": hash_password(password)},
        )
    await c.execute(
        text("update orgs set owner_id = cast(:u as uuid) where id = cast(:o as uuid)"), {"u": OWNER_ID, "o": ORG_ID}
    )

    # Spend cap (phase-0-plan §5): Gemini per month and per day, plus the workspace budget.
    for period, usd in (("month", monthly_usd), ("day", daily_usd)):
        await c.execute(
            text(
                """insert into usage_limits (org_id, scope, target, period, max_tokens, max_usd, updated_by, updated_at)
                   values (cast(:o as uuid), 'provider', 'gemini', :p, null, :usd, 'phase0 setup', now())
                   on conflict (org_id, scope, target, period)
                   do update set max_usd = excluded.max_usd, updated_by = excluded.updated_by, updated_at = now()"""
            ),
            {"o": ORG_ID, "p": period, "usd": usd},
        )


async def _upsert_connections(c: AsyncConnection, url: str, auth_secret: str) -> str:
    ledger_dsn = server_dsn(url, LEDGER_DB)
    fixture = read_json(DATA / "agents" / "ap_duplicate.json")
    await c.execute(
        text(
            """insert into connections (id, org_id, name, kind, config, secret_enc, created_by)
               values (cast(:i as uuid), cast(:o as uuid), :n, 'postgres', cast(:cfg as jsonb), :s, cast(:u as uuid))
               on conflict (id) do update set name = excluded.name, config = excluded.config,
                                              secret_enc = excluded.secret_enc"""
        ),
        {
            "i": LEDGER_CONNECTION_ID,
            "o": ORG_ID,
            "n": LEDGER_CONNECTION_NAME,
            "cfg": json.dumps({"allowWrites": bool(fixture["sources"][0]["allowWrites"])}),
            "s": encrypt(ledger_dsn, auth_secret),
            "u": OWNER_ID,
        },
    )
    key = setting("PHASE0_GEMINI_API_KEY")
    if key:
        await c.execute(
            text(
                """insert into connections (id, org_id, name, kind, config, secret_enc, created_by)
                   values (cast(:i as uuid), cast(:o as uuid), 'Gemini (Phase 0)', 'gemini',
                           cast(:cfg as jsonb), :s, cast(:u as uuid))
                   on conflict (id) do update set config = excluded.config, secret_enc = excluded.secret_enc"""
            ),
            {
                "i": GEMINI_CONNECTION_ID,
                "o": ORG_ID,
                "cfg": json.dumps({"model": "gemini-2.5-flash"}),
                "s": encrypt(key, auth_secret),
                "u": OWNER_ID,
            },
        )
        how = "Gemini key stored on the workspace's own connection"
    has_key = (
        await c.execute(
            text("select 1 from connections where id = cast(:i as uuid) and secret_enc is not null"),
            {"i": GEMINI_CONNECTION_ID},
        )
    ).first()
    if has_key:
        ai_key: dict[str, str] = {"provider": "gemini", "connectionId": GEMINI_CONNECTION_ID}
        how = how if key else "Gemini key kept from an earlier setup (set PHASE0_GEMINI_API_KEY to replace it)"
    else:
        ai_key = {}
        how = "no PHASE0_GEMINI_API_KEY: runs will use the API server's GEMINI_API_KEY if it has one"
    await c.execute(
        text("update orgs set ai_key = cast(:k as jsonb) where id = cast(:o as uuid)"),
        {"k": json.dumps(ai_key), "o": ORG_ID},
    )
    return how


async def _upsert_agents(c: AsyncConnection) -> list[str]:
    made = []
    for key in AGENTS:
        fixture = read_json(DATA / "agents" / f"{key}.json")
        for s in fixture["skills"]:
            await c.execute(
                text(
                    """insert into skills (id, org_id, name, label, description, instructions, created_by)
                       values (cast(:i as uuid), cast(:o as uuid), :n, :l, :d, :ins, cast(:u as uuid))
                       on conflict (id) do update set name = excluded.name, label = excluded.label,
                              description = excluded.description, instructions = excluded.instructions,
                              updated_at = now()"""
                ),
                {"i": skill_id(key), "o": ORG_ID, "n": s["name"], "l": s["label"], "d": s["description"],
                 "ins": s["instructions"], "u": OWNER_ID},
            )  # fmt: skip
        base = test_spec(key, fixture)
        a = fixture["agent"]
        for runtime in ("classic", "adk") if key in ADK_TWINS else ("classic",):
            spec = base if runtime == "classic" else {**base, "runtime": runtime}
            made.append(await _upsert_agent(c, key, runtime, a, spec, fixture["source"]))
    return made


async def _upsert_agent(
    c: AsyncConnection, key: str, runtime: str, a: dict[str, Any], spec: dict[str, Any], src: dict[str, Any]
) -> str:
    """One lighthouse agent, published as version 1 (an ADK twin carries runtime "adk")."""
    name = a["name"] if runtime == "classic" else f"{a['name']} ({runtime.upper()})"
    aid = agent_id(key, runtime)
    await c.execute(
        text(
            """insert into agents (id, org_id, name, description, archetype, status, owner_id,
                                  draft_spec, published_ver)
               values (cast(:i as uuid), cast(:o as uuid), :n, :d, :ar, 'published', cast(:u as uuid),
                       cast(:spec as jsonb), 1)
               on conflict (id) do update set name = excluded.name, description = excluded.description,
                      draft_spec = excluded.draft_spec, status = 'published', published_ver = 1,
                      schedule = null, next_run_at = null, updated_at = now()"""
        ),
        {"i": aid, "o": ORG_ID, "n": name, "d": a["description"], "ar": a["archetype"],
         "u": OWNER_ID, "spec": json.dumps(spec)},
    )  # fmt: skip
    await c.execute(
        text(
            """insert into agent_versions (agent_id, version, spec, note, created_by)
               values (cast(:i as uuid), 1, cast(:spec as jsonb), :note, cast(:u as uuid))
               on conflict (agent_id, version) do update set spec = excluded.spec, note = excluded.note"""
        ),
        {"i": aid, "spec": json.dumps(spec), "u": OWNER_ID,
         "note": f"Phase 0 copy of version {src['version']} of agent {src['agentId']}"},
    )  # fmt: skip
    return f"{AGENTS[key]['letter']} {name} ({aid})"


# ── Documents ───────────────────────────────────────────────────────────────────


def all_cases() -> list[tuple[str, dict[str, Any]]]:
    out: list[tuple[str, dict[str, Any]]] = []
    for key in AGENTS:
        path = EVALS / f"{key}.json"
        if path.exists():
            out.extend((key, case) for case in read_json(path)["testCases"])
    return out


async def stage_documents(c: AsyncConnection, files: list[str]) -> list[str]:
    """Makes the files the workspace's only uploads: every other uploaded document goes,
    so a case starts from its own files alone (A09, "no prior trial balance", once ran
    with A08's prior month still uploaded). Files runs wrote stay with their runs."""
    folder = storage_root() / "uploads" / ORG_ID
    folder.mkdir(parents=True, exist_ok=True)
    await c.execute(
        text("delete from documents where org_id = cast(:o as uuid) and run_id is null and mime <> 'generated'"),
        {"o": ORG_ID},
    )
    names = []
    for rel in files:
        src = REPO / rel
        dest = folder / src.name
        shutil.copyfile(src, dest)
        await c.execute(
            text("delete from documents where org_id = cast(:o as uuid) and name = :n"), {"o": ORG_ID, "n": src.name}
        )
        await c.execute(
            text(
                """insert into documents (org_id, name, mime, path, size_bytes, uploaded_by)
                   values (cast(:o as uuid), :n, :m, :p, :s, cast(:u as uuid))"""
            ),
            {"o": ORG_ID, "n": src.name, "m": MIMES.get(src.suffix.lower(), "application/octet-stream"),
             "p": str(dest), "s": dest.stat().st_size, "u": OWNER_ID},
        )  # fmt: skip
        names.append(src.name)
    return names


# ── Commands ────────────────────────────────────────────────────────────────────


# Spike 2 only, in the test database: ADK sessions (ADR-002 §2.5), the action log
# (ADR-006 §2.2) and the test double's count of actions that really ran (ADR-003 H3).
# In Phase 1 these come from Alembic migrations; here they are made and dropped with
# the workspace.
SPIKE_TABLES = (
    """create table if not exists adk_sessions (
         id text primary key, app_name text not null, user_id text not null,
         state jsonb not null default '{}', created_at timestamptz not null default now(),
         updated_at timestamptz not null default now())""",
    """create table if not exists adk_events (
         session_id text not null references adk_sessions(id) on delete cascade, seq int not null,
         event jsonb not null, created_at timestamptz not null default now(), primary key (session_id, seq))""",
    """create table if not exists action_log (
         id uuid primary key default gen_random_uuid(),
         run_id uuid not null references runs(id) on delete cascade,
         org_id uuid not null references orgs(id) on delete cascade,
         tool text not null, tool_call_id text not null, idempotency_key text not null unique,
         state text not null check (state in ('intended','done','failed','uncertain',
                                              'confirmed_done','confirmed_not_done')),
         request_digest text not null, result_ref jsonb, error text,
         created_at timestamptz not null default now(), updated_at timestamptz not null default now())""",
    """create table if not exists spike_effects (
         id bigserial primary key, run_id uuid not null references runs(id) on delete cascade,
         idempotency_key text not null, tool text not null, at timestamptz not null default now())""",
)
SPIKE_TABLE_NAMES = ("spike_effects", "action_log", "adk_events", "adk_sessions")


async def setup(password: str | None, monthly_usd: float, daily_usd: float, recreate_ledger: bool) -> None:
    url = test_database_url()
    auth_secret = setting("AUTH_SECRET") or ""
    if not auth_secret:
        raise SystemExit("AUTH_SECRET is not set: connection secrets could not be read by the API.")
    if recreate_ledger and await _ledger_exists(url):
        await _drop_ledger(url)
    created = not await _ledger_exists(url)
    if created:
        await _create_ledger(url)
    ledger = await reset_ledger(url, first_time=created)
    print(f"Ledger {LEDGER_DB}: {'created from ' + LEDGER_SOURCE if created else 'kept'}; "
          f"holds removed {ledger['cleared'] or 'none'}; rows {ledger['rows']}")  # fmt: skip

    new_password = password or (None if await _owner_exists(url) else secrets.token_urlsafe(12))
    engine = create_async_engine(url)
    try:
        async with engine.begin() as c:
            await _upsert_workspace(c, new_password, monthly_usd, daily_usd)
            how = await _upsert_connections(c, url, auth_secret)
            made = await _upsert_agents(c)
            files = sorted({f for _, case in all_cases() for f in case.get("files", [])})
            staged = await stage_documents(c, files)
            for ddl in SPIKE_TABLES:
                await c.execute(text(ddl))
    finally:
        await engine.dispose()
    print(f"Workspace {ORG_NAME} ({ORG_ID}) in agent_studio_v2")
    print(
        f"  sign in as {OWNER_EMAIL}" + (f" with password {new_password}" if new_password else " (password unchanged)")
    )
    print(f"  {how}")
    print(f"  spend cap: Gemini ${monthly_usd:g}/month and ${daily_usd:g}/day; workspace budget ${monthly_usd:g}/month")
    for m in made:
        print(f"  agent {m}")
    print(f"  {len(staged)} documents staged")


async def _owner_exists(url: str) -> bool:
    engine = create_async_engine(url)
    try:
        async with engine.connect() as c:
            return bool(
                (await c.execute(text("select 1 from users where id = cast(:u as uuid)"), {"u": OWNER_ID})).first()
            )
    finally:
        await engine.dispose()


async def stage(case_id: str) -> None:
    """Prepares one case: its documents become the newest, and agent B's ledger is reset
    to the baseline and put in the case's starting state."""
    url = test_database_url()
    found = [(k, c) for k, c in all_cases() if c["id"] == case_id]
    if not found:
        raise SystemExit(f"No case {case_id}.")
    key, case = found[0]
    if key == "ap_duplicate":
        await reset_ledger(url)
        await apply_ledger_state(url, case.get("ledger", "baseline"))
    engine = create_async_engine(url)
    try:
        async with engine.begin() as c:
            names = await stage_documents(c, case.get("files", []))
    finally:
        await engine.dispose()
    print(
        f"{case_id}: staged {names}" + (f"; ledger {case.get('ledger', 'baseline')}" if key == "ap_duplicate" else "")
    )


async def status() -> None:
    url = test_database_url()
    engine = create_async_engine(url)
    try:
        async with engine.connect() as c:
            await c.execute(text("set transaction read only"))
            for t in (
                "agents",
                "skills",
                "connections",
                "documents",
                "runs",
                "approvals",
                "usage_events",
                "deliverables",
            ):
                n = (
                    await c.execute(text(f"select count(*) from {t} where org_id = cast(:o as uuid)"), {"o": ORG_ID})
                ).scalar()
                print(f"  {t}: {n}")
            n = (
                await c.execute(
                    text("select count(*) from audit_events where org_id = cast(:o as uuid)"), {"o": ORG_ID}
                )
            ).scalar()
            print(f"  audit_events: {n}")
    finally:
        await engine.dispose()
    if await _ledger_exists(url):
        conn = await asyncpg.connect(server_dsn(url, LEDGER_DB))
        try:
            held = await conn.fetch("select invoice_id from invoices where payment_hold order by 1")
            print(f"  {LEDGER_DB}: on hold {[r['invoice_id'] for r in held] or 'none'}")
        finally:
            await conn.close()
    else:
        print(f"  {LEDGER_DB}: absent")


async def teardown() -> None:
    """Removes everything the setup made: the workspace (and with it every run, approval,
    document and usage record), its audit entries, its stored files and the ledger copy."""
    url = test_database_url()
    engine = create_async_engine(url)
    try:
        async with engine.begin() as c:
            o = {"o": ORG_ID}
            audit = (await c.execute(text("delete from audit_events where org_id = cast(:o as uuid)"), o)).rowcount
            # Rows that name the owner without cascading (created_by, started_by …) go
            # first; otherwise the cascade from orgs reaches users before them.
            await c.execute(
                text(
                    "delete from agent_versions"
                    " where agent_id in (select id from agents where org_id = cast(:o as uuid))"
                ),
                o,
            )
            for t in ("approvals", "runs", "apps", "documents", "connections", "skills", "agents"):
                await c.execute(text(f"delete from {t} where org_id = cast(:o as uuid)"), o)  # noqa: S608 - fixed names
            await c.execute(text("update orgs set owner_id = null where id = cast(:o as uuid)"), o)
            orgs = (await c.execute(text("delete from orgs where id = cast(:o as uuid)"), o)).rowcount
            for t in SPIKE_TABLE_NAMES:
                await c.execute(text(f"drop table if exists {t}"))  # noqa: S608 - fixed names
        async with engine.connect() as c:
            left = (
                await c.execute(
                    text(
                        """select string_agg(table_name, ', ') from information_schema.columns
                            where column_name = 'org_id' and table_schema = 'public'"""
                    )
                )
            ).scalar()
            remaining = []
            for t in (left or "").split(", "):
                if t:
                    q = text(f"select count(*) from {t} where org_id = cast(:o as uuid)")  # noqa: S608 - catalogue names
                    if (await c.execute(q, {"o": ORG_ID})).scalar():
                        remaining.append(t)
            users = (
                await c.execute(text("select count(*) from users where id = cast(:u as uuid)"), {"u": OWNER_ID})
            ).scalar()
    finally:
        await engine.dispose()
    for sub in ("uploads", "artifacts"):
        shutil.rmtree(storage_root() / sub / ORG_ID, ignore_errors=True)
    await _drop_ledger(url)
    print(f"Removed workspace ({orgs}), audit entries ({audit}), stored files and {LEDGER_DB}.")
    if remaining or users:
        raise SystemExit(f"Rows left behind: {remaining or ''} {'users' if users else ''}")
    print("Nothing left behind.")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = p.add_mutually_exclusive_group()
    g.add_argument("--teardown", action="store_true", help="remove the workspace, its files and the ledger copy")
    g.add_argument("--reset-ledger", action="store_true", help="remove every payment hold in the ledger copy")
    g.add_argument("--stage", metavar="CASE", help="prepare one eval case (documents, ledger state)")
    g.add_argument("--status", action="store_true", help="what exists now")
    p.add_argument("--password", help="the owner's password (default: generated on first setup)")
    p.add_argument("--monthly-usd", type=float, default=25.0, help="Gemini spend cap per month (default 25)")
    p.add_argument("--daily-usd", type=float, default=10.0, help="Gemini spend cap per day (default 10)")
    p.add_argument("--recreate-ledger", action="store_true", help="drop and copy the ledger again")
    a = p.parse_args()
    if a.teardown:
        asyncio.run(teardown())
    elif a.reset_ledger:
        print(asyncio.run(reset_ledger(test_database_url())))
    elif a.stage:
        asyncio.run(stage(a.stage))
    elif a.status:
        asyncio.run(status())
    else:
        asyncio.run(setup(a.password, a.monthly_usd, a.daily_usd, a.recreate_ledger))


if __name__ == "__main__":
    main()
