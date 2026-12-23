"""What the run engine works with: the database, the outbound HTTP client and the
settings, and the per-run context the tools get (src/lib/tools.ts ToolContext).

The engine runs outside any request (a run carries on after the request that
started it has been answered), so it opens its own sessions. Each statement is
committed straight away, as the TypeScript's pooled queries are: a run waiting on
a model for minutes must not hold a transaction open, and every step it records
must be visible to the run page while it works.
"""

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.llm.access import Keys
from app.repositories.identity import write_audit
from app.security.crypto import Secret


def message_of(e: BaseException) -> str:
    """err.message || String(err): the words of an error, as the TypeScript reports
    them. A database error is the server's own message, as node-postgres gives it."""
    if isinstance(e, DBAPIError) and e.orig is not None:
        e = e.orig.__cause__ or e.orig
    # A Postgres error's own words, without the DETAIL and HINT lines node-postgres leaves out.
    primary = getattr(e, "message", None) if type(e).__module__.startswith("asyncpg") else None
    if isinstance(primary, str) and primary:
        return primary
    return str(e) or type(e).__name__


@dataclass
class Deps:
    sessionmaker: async_sessionmaker[AsyncSession]
    http: httpx.AsyncClient
    settings: Settings
    # Called at each point of the action log (app/engine/actions.py, KILL_POINTS) and may raise,
    # or end the process, to stand for it dying there. Set by tests, and by staging drills
    # (STAGING_DRILLS_ENABLED, never in production); otherwise None.
    fault: Callable[[str], None] | None = None

    @classmethod
    def of(cls, app: Any) -> "Deps":
        return cls(app.state.sessionmaker, app.state.http, app.state.settings, getattr(app.state, "fault", None))

    @property
    def secret(self) -> Secret:
        return self.settings.secrets

    @property
    def keys(self) -> Keys:
        return Keys(
            secret=self.secret,
            server_gemini_key=self.settings.server_gemini_key,
            allow_private_model_urls=self.settings.allow_private_model_urls,
        )

    @property
    def storage_root(self) -> Path:
        return self.settings.storage_root

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        """A session for helpers that take one; committed when the block ends, even when
        it ends in an error. What was written before the error stays written, as with the
        TypeScript's statement-at-a-time queries: a usage limit that stops a call has
        still recorded and announced that it was reached."""
        async with self.sessionmaker() as s:
            try:
                yield s
            finally:
                try:
                    await s.commit()
                except Exception:  # noqa: BLE001 - a failed transaction cannot be committed
                    await s.rollback()

    async def q(self, sql: str, **params: Any) -> list[dict[str, Any]]:
        """Runs one statement and commits; the rows, when it returns any."""
        async with self.sessionmaker() as s:
            r = await s.execute(text(sql), params)
            rows = [dict(m) for m in r.mappings().all()] if getattr(r, "returns_rows", False) else []
            await s.commit()
            return rows

    async def one(self, sql: str, **params: Any) -> dict[str, Any] | None:
        rows = await self.q(sql, **params)
        return rows[0] if rows else None

    async def audit(
        self, org_id: str, actor: dict[str, Any], action: str, entity: str, entity_id: str | None, detail: Any
    ) -> None:
        """audit(orgId, actor, action, entity, entityId, detail) in src/lib/ai.ts."""
        async with self.session() as s:
            await write_audit(s, org_id, actor.get("id"), actor["name"], action, entity, entity_id, detail)


@dataclass
class ToolContext:
    deps: Deps
    org_id: str
    user_id: str
    # Granted connections, by id: {id, name, kind, config, secret_enc}.
    connections: dict[str, dict[str, Any]]
    # Skills granted to this agent, resolved by the orchestrator.
    skills: list[dict[str, Any]]
    # For actions that call a model of their own (web search): the agent's provider and model.
    model: str = ""
    engine: str = "gemini"
    provider_connection_id: str | None = None
    api_key: str = ""
    run_id: str | None = None
    agent_id: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)
