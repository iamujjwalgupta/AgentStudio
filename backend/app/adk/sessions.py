"""PlatformSessionService: ADK sessions in the platform's Postgres (ADR-002 §2.5).

A session is a run's (session id = run id; tables adk_sessions and adk_events, migration
0006). Each event ADK appends is written at once, as JSON, so a run paused for approval, or
stopped by a crash, carries on in another process from exactly what was stored.

ADK's abort events (ABORTED) are never stored: a run stopped from outside reads as one that
crashed, whatever ADK does on the way out.

Fenced by the run's lease: given the worker's lease owner, an event is written only while
that worker still holds the run (runs.lease_owner). A worker that stalled past its lease and
lost the run to another raises LeaseLost instead of writing into the session the new worker
is carrying on. An event's place is counted in the table, not in the session in memory: ADK puts
events there that it never stores (what a workflow hands to an agent) and takes them out again.
App- and user-scoped state ("app:", "user:") is not kept apart from session
state; the platform's agents do not use ADK state.
"""

import time
import uuid
from typing import Any

from google.adk.events import Event
from google.adk.sessions import BaseSessionService, Session
from google.adk.sessions.base_session_service import GetSessionConfig, ListSessionsResponse

from app.engine.context import Deps
from app.engine.orchestrator import LeaseLost
from app.export.js import stringify

#: The error code of the events ADK writes when an invocation is stopped from outside (its
#: abort marker and the "aborted" answers to the calls left under way). Part of the events'
#: stored form, read by ADK's own A2A layer (google.adk.events._abort_events).
ABORTED = "INVOCATION_ABORTED"

#: The place of a session's next event.
_NEXT = "(select coalesce(max(seq), -1) + 1 from adk_events where session_id = :id)"


def dump(event: Event) -> dict[str, Any]:
    return event.model_dump(mode="json", exclude_none=True)


class PlatformSessionService(BaseSessionService):
    def __init__(self, deps: Deps, owner: str | None = None):
        self._deps = deps
        # The worker's claim on the run whose session this is: events are written under it.
        self._owner = owner

    async def create_session(
        self,
        *,
        app_name: str,
        user_id: str,
        state: dict[str, Any] | None = None,
        session_id: str | None = None,
    ) -> Session:
        sid = session_id or str(uuid.uuid4())
        # A run carried on before its first event was written already has its session.
        await self._deps.q(
            """insert into adk_sessions (id, app_name, user_id, state)
               values (:id, :app, :user, cast(:state as jsonb))
               on conflict (id) do nothing""",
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
        if event.error_code == ABORTED:
            # ADK marks an invocation stopped from outside as aborted, and answers the calls it
            # left under way with "aborted": the model would read those and could ask again for
            # a call that may have happened. Never stored, so a stopped run reads as a crashed
            # one, and resuming it answers those calls from the action log (app/adk/actions.py).
            return event
        event = await super().append_event(session, event)
        # Written before ADK moves on: what the run has done is never only in memory.
        if self._owner is None:
            await self._deps.q(
                f"""with e as (insert into adk_events (session_id, seq, event)
                              values (:id, {_NEXT}, cast(:event as jsonb)))
                   update adk_sessions set state = cast(:state as jsonb), updated_at = now() where id = :id""",
                id=session.id,
                event=stringify(dump(event)),
                state=stringify(session.state),
            )
        else:
            written = await self._deps.one(
                f"""with held as (select 1 from runs where id = cast(:run as uuid) and lease_owner = cast(:o as uuid)),
                        e as (insert into adk_events (session_id, seq, event)
                              select :id, {_NEXT}, cast(:event as jsonb) from held returning 1)
                   update adk_sessions set state = cast(:state as jsonb), updated_at = now()
                    where id = :id and exists (select 1 from e) returning 1 as written""",
                id=session.id,
                run=session.id,
                o=self._owner,
                event=stringify(dump(event)),
                state=stringify(session.state),
            )
            if not written:
                raise LeaseLost(session.id)
        session.last_update_time = event.timestamp
        return event
