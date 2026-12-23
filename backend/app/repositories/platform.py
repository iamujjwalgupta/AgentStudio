"""What the platform decided about a workspace, read where it is enforced: whether it is suspended,
how much it may spend, and which models, MCP servers and outside agents may be used
(app/domain/platform_policy.py). The administrators' own pages are app/repositories/platform_admin.py.
"""

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.platform_policy import Policy

SUSPENDED = "This workspace is suspended by the platform administrator."


@dataclass(frozen=True)
class Controls:
    suspended: bool
    suspended_why: str
    monthly_usd: float | None  # what applies: the workspace's own limit, or the platform's
    own_limit: bool

    @property
    def why_suspended(self) -> str:
        return f"{SUSPENDED} Reason: {self.suspended_why}" if self.suspended_why else SUSPENDED


async def policy(session: AsyncSession) -> Policy:
    return Policy.of(await stored_policy(session))


async def stored_policy(session: AsyncSession, *, hold: bool = False) -> dict[str, Any]:
    """The policy as saved; with `hold`, kept from another administrator until the transaction ends."""
    if hold:
        await session.execute(text("insert into platform_settings (id) values (true) on conflict (id) do nothing"))
    row = (
        await session.execute(text(f"select policy from platform_settings where id {'for update' if hold else ''}"))
    ).first()
    return row.policy if row and isinstance(row.policy, dict) else {}


async def save_policy(session: AsyncSession, user_id: str, value: dict[str, Any]) -> None:
    await session.execute(
        text(
            """insert into platform_settings (id, policy, updated_by) values (true, cast(:p as jsonb), cast(:u as uuid))
               on conflict (id) do update
                 set policy = excluded.policy, updated_by = excluded.updated_by, updated_at = now()"""
        ),
        {"p": json.dumps(value), "u": user_id},
    )


async def controls(session: AsyncSession, org_id: str) -> Controls:
    row = (
        await session.execute(
            text(
                """select c.suspended_at is not null as suspended, c.suspended_why,
                          c.monthly_usd::float8 as monthly_usd,
                          (select p.policy from platform_settings p where p.id) as policy
                     from (select cast(:o as uuid) as org_id) o left join org_controls c on c.org_id = o.org_id"""
            ),
            {"o": org_id},
        )
    ).one()
    own = row.monthly_usd is not None
    return Controls(
        bool(row.suspended),
        row.suspended_why or "",
        row.monthly_usd if own else Policy.of(row.policy).monthly_usd,
        own,
    )


async def spent_since(session: AsyncSession, org_id: str, since: datetime) -> float:
    """What the workspace's model calls cost since a moment, whatever they were for."""
    r = await session.execute(
        text(
            """select coalesce(sum(cost_usd), 0)::float8 from usage_events
                where org_id = cast(:o as uuid) and at >= :since and not replayed"""
        ),
        {"o": org_id, "since": since},
    )
    return float(r.scalar_one())


async def is_platform_admin(session: AsyncSession, user_id: str) -> bool:
    r = await session.execute(text("select 1 from platform_admins where user_id = cast(:u as uuid)"), {"u": user_id})
    return r.first() is not None


async def write_platform_audit(
    session: AsyncSession,
    actor: dict[str, Any],
    action: str,
    entity: str,
    entity_id: str | None = None,
    *,
    org: tuple[str, str] | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    """One line in the platform's own trail. `org`: the workspace it was about, by id and name."""
    await session.execute(
        text(
            """insert into platform_audit_events (actor_id, actor_name, action, entity, entity_id, org_id, org_name,
                                                  detail)
               values (cast(:a as uuid), :n, :x, :e, :i, cast(:o as uuid), :on, cast(:d as jsonb))"""
        ),
        {
            "a": actor.get("id"), "n": actor["name"], "x": action, "e": entity, "i": entity_id,
            "o": org[0] if org else None, "on": org[1] if org else None, "d": json.dumps(detail or {}),
        },
    )  # fmt: skip
