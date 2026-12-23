"""A workspace's security policy in the database (app/domain/security_policy.py)."""

import json
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


async def policy_of(session: AsyncSession, org_id: str) -> dict[str, Any]:
    """The stored policy; {} when the workspace has decided nothing."""
    row = (
        await session.execute(
            text("select policy from security_policies where org_id = cast(:o as uuid)"), {"o": org_id}
        )
    ).first()
    return row.policy if row and isinstance(row.policy, dict) else {}


async def locked_policy(session: AsyncSession, org_id: str) -> dict[str, Any]:
    """The stored policy, held until the transaction ends, so two admins saving at once do not
    undo each other's change."""
    await session.execute(
        text("insert into security_policies (org_id) values (cast(:o as uuid)) on conflict (org_id) do nothing"),
        {"o": org_id},
    )
    row = (
        await session.execute(
            text("select policy from security_policies where org_id = cast(:o as uuid) for update"), {"o": org_id}
        )
    ).one()
    return row.policy if isinstance(row.policy, dict) else {}


async def save_policy(session: AsyncSession, org_id: str, user_id: str | None, policy: dict[str, Any]) -> None:
    await session.execute(
        text(
            """insert into security_policies (org_id, policy, updated_by)
               values (cast(:o as uuid), cast(:p as jsonb), cast(cast(:u as text) as uuid))
               on conflict (org_id) do update
                 set policy = excluded.policy, updated_by = excluded.updated_by, updated_at = now()"""
        ),
        {"o": org_id, "p": json.dumps(policy), "u": user_id},
    )
