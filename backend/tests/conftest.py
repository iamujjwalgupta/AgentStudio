import asyncio
import json
import os
import uuid
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import Settings
from app.db import rls_audit
from app.engine import runtime_choice
from app.main import create_app
from app.security.passwords import hash_password
from tests.on_adk import why_not


# A real database for the tests that need one (CI provides a Postgres service).
def _test_database_url() -> str | None:
    """TEST_DATABASE_URL from the environment, else from backend/.env (local runs)."""
    if os.environ.get("TEST_DATABASE_URL"):
        return os.environ["TEST_DATABASE_URL"]
    env_file = Path(__file__).resolve().parents[1] / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.startswith("TEST_DATABASE_URL="):
                return line.split("=", 1)[1].strip().strip('"') or None
    return None


TEST_DATABASE_URL = _test_database_url()
# Nothing listens here: for tests that must see the database as down.
UNREACHABLE_DB = "postgresql+asyncpg://nobody:nothing@127.0.0.1:1/none"

ON_ADK = os.environ.get("TEST_RUNTIME") == "adk"
if ON_ADK:
    runtime_choice.UNNAMED = runtime_choice.ADK


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items if ON_ADK else []:
        if why := why_not(item.nodeid):
            item.add_marker(pytest.mark.skip(reason=why))


needs_db = pytest.mark.skipif(not TEST_DATABASE_URL, reason="set TEST_DATABASE_URL to run database tests")


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "env": "test",
        "database_url": UNREACHABLE_DB,
        "auth_secret": "test-auth-secret-0123456789-abcdefghijklmnop",
    }
    # RLS_AUDIT=1 runs every test with the row-level audit on (app/db/rls_audit.py).
    # Production refuses it, so those tests run without (and don't read the variable either).
    values["rls_audit"] = bool(os.environ.get("RLS_AUDIT")) and overrides.get("env") != "production"
    # TEST_RUNTIME=adk runs every agent that names no runtime on ADK, so the tests written for
    # classic check ADK as well.
    if ON_ADK:
        values["adk_runtime_enabled"] = True
    # New agents start as the tests that name no runtime expect; those about it set their own.
    values["default_runtime"] = "classic"
    values.update(overrides)
    # _env_file=None: tests never read backend/.env.
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


@pytest.fixture(autouse=True)
def workspaces_kept_apart():
    """With RLS_AUDIT=1, a test fails when the app touched another workspace's rows without
    saying why (app/db/tenancy.cross_workspace)."""
    rls_audit.violations.clear()
    yield
    found, rls_audit.violations[:] = list(rls_audit.violations), []
    assert not found, "\n".join(f"{v.kind}: {v.detail}\n  {v.statement}" for v in dict.fromkeys(found))


class _EachRequestAlone(httpx.ASGITransport):
    """As a server does it: what one request notes for itself (its workspace) ends with it."""

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return await asyncio.create_task(super().handle_async_request(request))


@pytest.fixture
def client_for() -> Callable[..., Any]:
    """Build an app from settings, run its start-up, and give an HTTP client for it."""

    def factory(
        *,
        outside: Callable[[httpx.Request], httpx.Response] | None = None,
        **overrides: Any,
    ) -> Any:
        """`outside` answers in place of the services the app calls (app.state.http)."""
        app = create_app(make_settings(**overrides))

        class _Ctx:
            async def __aenter__(self) -> httpx.AsyncClient:
                self._lifespan = app.router.lifespan_context(app)
                await self._lifespan.__aenter__()
                if outside is not None:
                    await app.state.http.aclose()
                    app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(outside), follow_redirects=True)
                self._client = httpx.AsyncClient(transport=_EachRequestAlone(app=app), base_url="http://test")
                return self._client

            async def __aexit__(self, *exc: object) -> None:
                await self._client.aclose()
                await self._lifespan.__aexit__(None, None, None)

        return _Ctx()

    return factory


@pytest.fixture
async def client(client_for: Callable[..., Any]) -> AsyncIterator[httpx.AsyncClient]:
    async with client_for() as c:
        yield c


# --- Database seeding for API tests -------------------------------------------------

PASSWORD = "a-long-enough-password"


class Seed:
    """Creates workspaces and people for one test, and removes them afterwards."""

    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine
        self.orgs: list[str] = []
        self.users: list[str] = []

    async def person(
        self, name: str, *, user_id: str | None = None, password: str = PASSWORD, owns: str | None = None
    ) -> dict:
        uid = user_id or str(uuid.uuid4())
        email = f"{uid[:8]}-{name.lower()}@example.test"
        async with self.engine.begin() as c:
            org = (
                await c.execute(
                    text("insert into orgs (name) values (:n) returning id::text"), {"n": owns or f"Home of {name}"}
                )
            ).scalar_one()
            await c.execute(
                text(
                    """insert into users (id, org_id, active_org_id, email, name, password_hash, role)
                       values (cast(:id as uuid), cast(:org as uuid), cast(:org as uuid),
                               :email, :name, :hash, 'admin')"""
                ),
                {"id": uid, "org": org, "email": email, "name": name, "hash": hash_password(password)},
            )
            await c.execute(
                text("update orgs set owner_id = cast(:u as uuid) where id = cast(:o as uuid)"), {"u": uid, "o": org}
            )
            await c.execute(
                text(
                    "insert into memberships (user_id, org_id, role)"
                    " values (cast(:u as uuid), cast(:o as uuid), 'admin')"
                ),
                {"u": uid, "o": org},
            )
        self.orgs.append(org)
        self.users.append(uid)
        return {"id": uid, "email": email, "org": org, "name": name}

    async def join(self, user_id: str, org_id: str, role: str) -> None:
        async with self.engine.begin() as c:
            await c.execute(
                text("insert into memberships (user_id, org_id, role) values (cast(:u as uuid), cast(:o as uuid), :r)"),
                {"u": user_id, "o": org_id, "r": role},
            )

    async def policy(self, org_id: str, policy: dict[str, Any]) -> None:
        """The workspace's security settings (app/domain/security_policy.py)."""
        await self.sql(
            "insert into security_policies (org_id, policy) values (cast(:o as uuid), cast(:p as jsonb))"
            " on conflict (org_id) do update set policy = excluded.policy",
            o=org_id,
            p=json.dumps(policy),
        )

    async def sql(self, statement: str, **params: object) -> list:
        async with self.engine.begin() as c:
            result = await c.execute(text(statement), params)
            return list(result.all()) if result.returns_rows else []

    async def cleanup(self) -> None:
        async with self.engine.begin() as c:
            for org in self.orgs:
                await c.execute(text("delete from audit_events where org_id = cast(:o as uuid)"), {"o": org})
                # Runs and decisions point at people (started_by, decided_by): gone before them.
                await c.execute(text("delete from approvals where org_id = cast(:o as uuid)"), {"o": org})
                # What runs made: results, saved file views, and the files they wrote.
                await c.execute(text("delete from deliverables where org_id = cast(:o as uuid)"), {"o": org})
                await c.execute(
                    text(
                        "delete from file_views where run_id in (select id from runs where org_id = cast(:o as uuid))"
                    ),
                    {"o": org},
                )
                await c.execute(text("delete from documents where org_id = cast(:o as uuid)"), {"o": org})
                # An ADK run's session is keyed by the run's id (no reference to it).
                await c.execute(
                    text(
                        "delete from adk_sessions"
                        " where id in (select id::text from runs where org_id = cast(:o as uuid))"
                    ),
                    {"o": org},
                )
                await c.execute(text("delete from runs where org_id = cast(:o as uuid)"), {"o": org})
                # Conversations name the person they belong to.
                await c.execute(text("delete from chats where org_id = cast(:o as uuid)"), {"o": org})
                # Connections name who created them (no cascade on that).
                await c.execute(text("delete from connections where org_id = cast(:o as uuid)"), {"o": org})
                await c.execute(text("delete from skills where org_id = cast(:o as uuid)"), {"o": org})
                await c.execute(text("delete from apps where org_id = cast(:o as uuid)"), {"o": org})
                await c.execute(text("update orgs set owner_id = null where id = cast(:o as uuid)"), {"o": org})
                await c.execute(text("update agents set owner_id = null where org_id = cast(:o as uuid)"), {"o": org})
                # A version names who published it.
                await c.execute(
                    text(
                        "update agent_versions set created_by = null"
                        " where agent_id in (select id from agents where org_id = cast(:o as uuid))"
                    ),
                    {"o": org},
                )
                # Accounts its own sign-in or directory made.
                await c.execute(text("delete from users where managed_by_org = cast(:o as uuid)"), {"o": org})
            for uid in self.users:
                await c.execute(text("delete from users where id = cast(:u as uuid)"), {"u": uid})
            for org in self.orgs:
                await c.execute(text("delete from orgs where id = cast(:o as uuid)"), {"o": org})

    async def agent(
        self,
        org_id: str,
        name: str,
        *,
        status: str = "published",
        archetype: str = "analyst",
        domain: str | None = None,
        description: str = "",
        scheduled: bool = False,
        minutes_ago: int = 0,
        spec: dict | None = None,
        owner_id: str | None = None,
    ) -> str:
        """An agent; published ones get version 1 with the same spec. `minutes_ago` sets
        updated_at (for sorting)."""
        body = dict(spec or {})
        if domain is not None:
            body["domain"] = domain
        spec_json = json.dumps(body)
        async with self.engine.begin() as c:
            agent_id = (
                await c.execute(
                    text(
                        "insert into agents (org_id, name, description, archetype, status, draft_spec, published_ver,"
                        " next_run_at, updated_at, owner_id)"
                        " values (cast(:o as uuid), :n, :d, :a, :s, cast(:spec as jsonb), :v,"
                        " case when :sched then now() + interval '1 day' end, now() - make_interval(mins => :m),"
                        " cast(:owner as uuid))"
                        " returning id::text"
                    ),
                    {
                        "o": org_id,
                        "n": name,
                        "d": description,
                        "a": archetype,
                        "s": status,
                        "spec": spec_json,
                        "v": 1 if status == "published" else None,
                        "sched": scheduled,
                        "m": minutes_ago,
                        "owner": owner_id,
                    },
                )
            ).scalar_one()
            if status == "published":
                await c.execute(
                    text(
                        "insert into agent_versions (agent_id, version, spec)"
                        " values (cast(:a as uuid), 1, cast(:s as jsonb))"
                    ),
                    {"a": agent_id, "s": spec_json},
                )
        return str(agent_id)

    async def run(self, org_id: str, agent_id: str, *, status: str = "completed", minutes_ago: int = 0) -> str:
        async with self.engine.begin() as c:
            return (
                await c.execute(
                    text(
                        "insert into runs (org_id, agent_id, spec, status, started_at)"
                        " values (cast(:o as uuid), cast(:a as uuid), '{}', :s, now() - make_interval(mins => :m))"
                        " returning id::text"
                    ),
                    {"o": org_id, "a": agent_id, "s": status, "m": minutes_ago},
                )
            ).scalar_one()

    async def connection(self, org_id: str, name: str, kind: str) -> str:
        rows = await self.sql(
            "insert into connections (org_id, name, kind) values (cast(:o as uuid), :n, :k) returning id::text",
            o=org_id,
            n=name,
            k=kind,
        )
        return rows[0][0]

    async def skill(self, org_id: str, label: str, status: str = "active") -> str:
        rows = await self.sql(
            "insert into skills (org_id, name, label, status) values (cast(:o as uuid), :n, :l, :s) returning id::text",
            o=org_id,
            n=label.lower().replace(" ", "-"),
            l=label,
            s=status,
        )
        return rows[0][0]

    async def agent_with_run(
        self, org_id: str, *, run_status: str = "running", minutes_ago: int = 0
    ) -> tuple[str, str]:
        async with self.engine.begin() as c:
            agent = (
                await c.execute(
                    text(
                        "insert into agents (org_id, name, draft_spec) values (cast(:o as uuid), 'Test agent', '{}')"
                        " returning id::text"
                    ),
                    {"o": org_id},
                )
            ).scalar_one()
            run = (
                await c.execute(
                    text(
                        "insert into runs (org_id, agent_id, spec, status, started_at)"
                        " values (cast(:o as uuid), cast(:a as uuid), '{}', :s, now() - make_interval(mins => :m))"
                        " returning id::text"
                    ),
                    {"o": org_id, "a": agent, "s": run_status, "m": minutes_ago},
                )
            ).scalar_one()
        return agent, run

    async def approval(self, org_id: str, run_id: str, status: str = "pending") -> None:
        await self.sql(
            "insert into approvals (run_id, org_id, tool, tool_use_id, payload, status)"
            " values (cast(:r as uuid), cast(:o as uuid), 'send_email', :t, '{}', :s)",
            r=run_id,
            o=org_id,
            t=str(uuid.uuid4()),
            s=status,
        )

    async def share(self, from_org: str, to_user: str, to_org: str, status: str = "pending") -> None:
        await self.sql(
            "insert into agent_shares (agent_name, spec, from_org_id, to_user_id, to_org_id, status)"
            " values ('Shared agent', '{}', cast(:f as uuid), cast(:u as uuid), cast(:t as uuid), :s)",
            f=from_org,
            u=to_user,
            t=to_org,
            s=status,
        )

    async def download_request(self, org_id: str, user: dict, status: str = "pending") -> None:
        await self.sql(
            "insert into skill_download_requests (org_id, skill_label, requested_by, requested_by_name, reason, status)"
            " values (cast(:o as uuid), 'A skill', cast(:u as uuid), :n, 'needed offline', :s)",
            o=org_id,
            u=user["id"],
            n=user["name"],
            s=status,
        )


@pytest.fixture
async def seed() -> AsyncIterator[Seed]:
    engine = create_async_engine(TEST_DATABASE_URL)  # type: ignore[arg-type]
    s = Seed(engine)
    try:
        yield s
    finally:
        await s.cleanup()
        await engine.dispose()


@pytest.fixture
async def own_platform(monkeypatch, seed) -> AsyncIterator[str]:
    """The platform's settings, administrators and trail are one for the whole installation, and
    other tests use the same database at the same time: this test's app has its own of each, in a
    schema of its own (whose name this is) that its connections look in first."""
    from sqlalchemy import event

    import app.main

    name = f"t_{uuid.uuid4().hex[:16]}"
    await seed.sql(f"create schema {name}")
    for table in ("platform_settings", "platform_admins", "platform_audit_events"):
        await seed.sql(f"create table {name}.{table} (like public.{table} including all)")
    build = app.main.build_engine

    def with_own(*a: Any, **k: Any) -> AsyncEngine:
        engine = build(*a, **k)

        @event.listens_for(engine.sync_engine, "connect")
        def look_there_first(connection: Any, _record: Any) -> None:
            cursor = connection.cursor()
            cursor.execute(f"set search_path to {name}, public, pg_temp")
            cursor.close()
            connection.commit()

        return engine

    monkeypatch.setattr(app.main, "build_engine", with_own)
    try:
        yield name
    finally:
        await seed.sql(f"drop schema {name} cascade")


@pytest.fixture
def api(client_for):
    """An app on the test database."""
    return lambda **kw: client_for(database_url=TEST_DATABASE_URL, **kw)
