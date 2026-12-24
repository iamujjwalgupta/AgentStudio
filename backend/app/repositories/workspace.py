"""Workspaces a person belongs to, switching between them, starting one, and the
counts the sidebar shows. The same queries as the Next.js app (api/workspace,
(app)/layout.tsx)."""

from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.tenancy import across_workspaces
from app.domain.security_policy import NEW_WORKSPACE
from app.repositories.security_policy import save_policy


@across_workspaces("a person asks whether they belong to another workspace")
async def is_member(session: AsyncSession, user_id: str, org_id: str) -> bool:
    row = await session.execute(
        text("select 1 from memberships where user_id = cast(:u as uuid) and org_id = cast(:o as uuid)"),
        {"u": user_id, "o": org_id},
    )
    return row.first() is not None


async def set_active_org(session: AsyncSession, user_id: str, org_id: str) -> None:
    await session.execute(
        text("update users set active_org_id = cast(:o as uuid) where id = cast(:u as uuid)"),
        {"u": user_id, "o": org_id},
    )


@across_workspaces("a person starts a new workspace")
async def create_org(session: AsyncSession, owner_id: str, name: str, timezone: str) -> str:
    """A new workspace owned by this person, who is its admin and now looks at it.
    Runs in the caller's transaction: all of it happens, or none."""
    org_id = (
        await session.execute(
            text("insert into orgs (name, owner_id, timezone) values (:n, cast(:u as uuid), :tz) returning id::text"),
            {"n": name, "u": owner_id, "tz": timezone},
        )
    ).scalar_one()
    await session.execute(
        text("insert into memberships (user_id, org_id, role) values (cast(:u as uuid), cast(:o as uuid), 'admin')"),
        {"u": owner_id, "o": org_id},
    )
    await save_policy(session, org_id, owner_id, NEW_WORKSPACE)
    await set_active_org(session, owner_id, org_id)
    return str(org_id)


@dataclass(frozen=True)
class NavCounts:
    approvals: int
    shares: int
    running: int


async def nav_counts(
    session: AsyncSession, user_id: str, org_id: str, include_downloads: bool, *, here_only: bool = False
) -> NavCounts:
    row = (
        await session.execute(
            text(
                """select
                     (select count(*) from approvals
                       where org_id = cast(:o as uuid) and status = 'pending')::int,
                     (select count(*) from skill_download_requests
                       where org_id = cast(:o as uuid) and status = 'pending')::int,
                     (select count(*) from agent_shares
                       where to_user_id = cast(:u as uuid) and status = 'pending'
                         and (not :here or to_org_id = cast(:o as uuid)))::int,
                     -- A run "running" for longer than half an hour has stopped (see lib/run-list).
                     (select count(*) from runs
                       where org_id = cast(:o as uuid) and status = 'running' and eval_result_id is null
                         and started_at >= now() - interval '30 minutes')::int"""
            ),
            {"o": org_id, "u": user_id, "here": here_only},
        )
    ).one()
    approvals, downloads, shares, running = row
    # Skill download requests wait on the owner and admins, on the same Approvals page.
    return NavCounts(approvals=approvals + (downloads if include_downloads else 0), shares=shares, running=running)
