"""The workspace's time zone: reading it, what changing it would move, and changing it.

It is a setting about the future. Stored instants are timestamptz and stay as they are; what
changes is how they are shown, when the daily and monthly limits start again, and when scheduled
agents run next, which is worked out again here in the same transaction.

Lock order, the same everywhere: an agent's row first, then the workspace's zone is read. A
publish and the scheduler (agent_detail.sync_schedule, engine/scheduler._claim) do that too, so a
firing is never left worked out in the zone the workspace has just left.
"""

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.tenancy import across_workspaces
from app.domain.schedule import describe_schedule, next_run
from app.domain.timezones import DEFAULT, canonical, zone_names

_known: frozenset[str] | None = None


@across_workspaces("the database server's own list of time zones")
async def _database_zones(session: AsyncSession) -> frozenset[str]:
    """The names this database server knows: usage and limits work out days in it, so a zone it
    does not know cannot be used. Read once; it changes only when the server is upgraded."""
    global _known
    if _known is None:
        _known = frozenset((await session.execute(text("select name from pg_timezone_names"))).scalars().all())
    return _known


async def zones(session: AsyncSession) -> list[str]:
    known = await _database_zones(session)
    return [z for z in zone_names() if z in known]


async def usable(session: AsyncSession, name: Any) -> str | None:
    """Today's name for a zone this workspace may use, or None."""
    z = canonical(name)
    return z if z and z in await _database_zones(session) else None


async def for_new_workspace(session: AsyncSession, name: Any) -> str:
    """The zone a new workspace starts in: its creator's, as their browser says; UTC when it says
    nothing this server can use."""
    return await usable(session, name) or DEFAULT


async def current(session: AsyncSession, org_id: str) -> str:
    row = await session.execute(text("select timezone from orgs where id = cast(:o as uuid)"), {"o": org_id})
    return row.scalar_one() or DEFAULT


@dataclass(frozen=True)
class Moved:
    """A scheduled agent whose next run a new zone moves (or keeps)."""

    id: str
    name: str
    schedule: str
    before: datetime
    after: datetime | None


async def _scheduled(session: AsyncSession, org_id: str, tz: str, *, lock: bool) -> list[Moved]:
    """Every agent with a run still ahead, and when it would be in `tz`. One that is already due
    keeps its firing: it runs at the scheduler's next tick, which then plans the one after it."""
    now = datetime.now(UTC)
    rows = await session.execute(
        text(
            f"""select id::text as id, name, status, schedule, next_run_at from agents
                 where org_id = cast(:o as uuid) order by id {"for update" if lock else ""}"""  # noqa: S608
        ),
        {"o": org_id},
    )
    moved = []
    for r in rows.mappings():
        schedule = json.loads(r["schedule"]) if isinstance(r["schedule"], str) else r["schedule"]
        if r["status"] != "published" or not schedule or not r["next_run_at"] or r["next_run_at"] <= now:
            continue
        moved.append(
            Moved(r["id"], r["name"], describe_schedule(schedule, tz), r["next_run_at"], next_run(schedule, tz, now))
        )
    return sorted(moved, key=lambda m: m.before)


async def preview(session: AsyncSession, org_id: str, tz: str) -> list[Moved]:
    return await _scheduled(session, org_id, tz, lock=False)


async def change(session: AsyncSession, org_id: str, tz: str) -> tuple[str, list[Moved]]:
    """Sets the zone and plans every coming scheduled run again in it: (the zone before, the
    agents). In the caller's transaction."""
    moved = await _scheduled(session, org_id, tz, lock=True)
    before = (
        await session.execute(
            text("select timezone from orgs where id = cast(:o as uuid) for no key update"), {"o": org_id}
        )
    ).scalar_one() or DEFAULT
    if before == tz:
        return before, []
    await session.execute(text("update orgs set timezone = :tz where id = cast(:o as uuid)"), {"tz": tz, "o": org_id})
    for m in moved:
        await session.execute(
            text("update agents set next_run_at = :n where id = cast(:a as uuid)"), {"n": m.after, "a": m.id}
        )
    return before, moved
