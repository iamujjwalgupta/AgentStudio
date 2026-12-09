"""PlatformSessionService: ADK sessions in the platform's Postgres (ADR-002 §2.5; Spike 2).

A session is a run's (session id = run id). Each event ADK appends is written at once,
as JSON, so a run paused for approval, or stopped by a crash, carries on in another
process from exactly what was stored.

Spike-quality: the tables (adk_sessions, adk_events) are created by phase0.setup_lighthouse
in the test database only; in Phase 1 they come from an Alembic migration. App- and
user-scoped state ("app:", "user:") is not kept apart from session state; the platform's
agents do not use ADK state.
"""

import time
import uuid
from typing import Any

from google.adk.events import Event
from google.adk.sessions import BaseSessionService, Session
from google.adk.sessions.base_session_service import GetSessionConfig, ListSessionsResponse

from app.engine.context import Deps
from app.export.js import stringify


def dump(event: Event) -> dict[str, Any]:
    return event.model_dump(mode="json", exclude_none=True)


class PlatformSessionService(BaseSessionService):
    def __init__(self, deps: Deps):
        self._deps = deps

    async def create_session(
        self,
        *,
        app_name: str,
        user_id: str,
        state: dict[str, Any] | None = None,
        session_id: str | None = None,
    ) -> Session:
        sid = session_id or str(uuid.uuid4())
        await self._deps.q(
            """insert into adk_sessions (id, app_name, user_id, state)
               values (:id, :app, :user, cast(:state as jsonb))""",
            id=sid,
            app=app_name,
            user=user_id,
            state=stringify(state or {}),
        )
        return Session(
            id=sid, app_name=app_name, user_id=user_id, state=dict(state or {}), last_update_time=time.time()
        )

    async def get_session(
        self,
        *,
        app_name: str,
        user_id: str,
        session_id: str,
        config: GetSessionConfig | None = None,
    ) -> Session | None:
        row = await self._deps.one(
            """select state, extract(epoch from updated_at)::float8 as at from adk_sessions
                where id = :id and app_name = :app and user_id = :user""",
            id=session_id,
            app=app_name,
            user=user_id,
        )
        if not row:
            return None
        rows = await self._deps.q("select event from adk_events where session_id = :id order by seq", id=session_id)
        events = [Event.model_validate(r["event"]) for r in rows]
        if config and config.after_timestamp:
            events = [e for e in events if e.timestamp >= config.after_timestamp]
        if config and config.num_recent_events:
            events = events[-config.num_recent_events :]
        return Session(
            id=session_id,
            app_name=app_name,
            user_id=user_id,
            state=dict(row["state"] or {}),
            events=events,
            last_update_time=row["at"],
        )

    async def list_sessions(self, *, app_name: str, user_id: str | None = None) -> ListSessionsResponse:
        rows = await self._deps.q(
            """select id, user_id, state, extract(epoch from updated_at)::float8 as at from adk_sessions
                where app_name = :app and (cast(:user as text) is null or user_id = :user) order by updated_at""",
            app=app_name,
            user=user_id,
        )
        return ListSessionsResponse(
            sessions=[
                Session(
                    id=r["id"],
                    app_name=app_name,
                    user_id=r["user_id"],
                    state=dict(r["state"] or {}),
                    last_update_time=r["at"],
                )
                for r in rows
            ]
        )

    async def delete_session(self, *, app_name: str, user_id: str, session_id: str) -> None:
        await self._deps.q(
            "delete from adk_sessions where id = :id and app_name = :app and user_id = :user",
            id=session_id,
            app=app_name,
            user=user_id,
        )

    async def append_event(self, session: Session, event: Event) -> Event:
        if event.partial:
            return event
        event = await super().append_event(session, event)
        # Written before ADK moves on: what the run has done is never only in memory.
        await self._deps.q(
            """with e as (insert into adk_events (session_id, seq, event)
                          values (:id, :seq, cast(:event as jsonb)))
               update adk_sessions set state = cast(:state as jsonb), updated_at = now() where id = :id""",
            id=session.id,
            seq=len(session.events) - 1,
            event=stringify(dump(event)),
            state=stringify(session.state),
        )
        session.last_update_time = event.timestamp
        return event
