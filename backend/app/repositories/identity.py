"""Users, their workspaces and the audit trail entries sign-in writes.

The same queries as the Next.js app (src/lib/auth.ts getUser, src/lib/ai.ts audit).
"""

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


@dataclass(frozen=True)
class UserRow:
    id: str
    email: str
    name: str
    password_hash: str
    active_org_id: str | None
    disabled_at: datetime | None = None
    # Sessions that name none of ours (sessions.py) and were made before this are over.
    sessions_valid_from: datetime | None = None


@dataclass(frozen=True)
class MembershipRow:
    org_id: str
    org_name: str
    role: str
    owner_id: str | None
    timezone: str | None
    policy: Any = None  # security_policies.policy, or None
    suspended: bool = False
    suspended_why: str = ""
    # The workspace's own sign-in: its name on the sign-in page, and whether its people must use it.
    sso_name: str | None = None
    sso_required: bool = False


_USER_COLUMNS = "id::text, email, name, password_hash, active_org_id::text, disabled_at, sessions_valid_from"


async def user_by_id(session: AsyncSession, user_id: str) -> UserRow | None:
    row = (
        await session.execute(text(f"select {_USER_COLUMNS} from users where id = cast(:id as uuid)"), {"id": user_id})
    ).first()
    return UserRow(*row) if row else None


async def user_by_email(session: AsyncSession, email: str) -> UserRow | None:
    row = (
        await session.execute(text(f"select {_USER_COLUMNS} from users where email = :email"), {"email": email})
    ).first()
    return UserRow(*row) if row else None


async def memberships_of(session: AsyncSession, user_id: str) -> list[MembershipRow]:
    """Workspaces the person belongs to: the ones they own first, then by name."""
    rows = await session.execute(
        text(
            """select m.org_id::text, o.name, m.role, o.owner_id::text, o.timezone,
                      (select p.policy from security_policies p where p.org_id = m.org_id),
                      c.suspended_at is not null, coalesce(c.suspended_why, ''),
                      case when i.enabled then i.sign_in_name end, coalesce(i.enabled and i.required, false)
                 from memberships m join orgs o on o.id = m.org_id
                 left join org_controls c on c.org_id = m.org_id
                 left join workspace_identity i on i.org_id = m.org_id
                where m.user_id = cast(:uid as uuid)
                order by (o.owner_id = cast(:uid as uuid)) desc, o.name"""
        ),
        {"uid": user_id},
    )
    return [MembershipRow(*r) for r in rows.all()]


async def write_audit(
    session: AsyncSession,
    org_id: str,
    actor_id: str | None,
    actor_name: str,
    action: str,
    entity: str,
    entity_id: str | None,
    detail: dict[str, Any] | None = None,
) -> None:
    await session.execute(
        text(
            """insert into audit_events (org_id, actor_id, actor_name, action, entity, entity_id, detail)
               values (cast(:org as uuid), cast(:actor_id as uuid), :actor_name, :action, :entity, :entity_id,
                       cast(:detail as jsonb))"""
        ),
        {
            "org": org_id,
            "actor_id": actor_id,
            "actor_name": actor_name,
            "action": action,
            "entity": entity,
            "entity_id": entity_id,
            "detail": json.dumps(detail or {}),
        },
    )
