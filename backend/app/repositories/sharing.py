"""Offering an agent to someone in another workspace: a port of POST /api/shares
(src/app/api/shares/route.ts). Nothing is copied until they accept; the offer
carries the reviewed (published) spec when there is one, and no connections or
credentials."""

import json
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.identity import write_audit


class ShareRefused(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


async def _one(session: AsyncSession, sql: str, **params: Any) -> dict[str, Any] | None:
    row = (await session.execute(text(sql), params)).mappings().first()
    return dict(row) if row else None


async def offer_agent(
    session: AsyncSession,
    *,
    org_id: str,
    org_name: str,
    user_id: str,
    user_name: str,
    agent_id: str,
    email: str,
    note: str,
) -> dict[str, Any]:
    """Records the offer and the audit entries on both sides; returns the share id, the
    recipient and the agent. Raises ShareRefused with the Next.js app's status and words."""
    agent = await _one(
        session,
        "select id::text, name, status, published_ver, draft_spec from agents"
        " where id = cast(:a as uuid) and org_id = cast(:o as uuid)",
        a=agent_id,
        o=org_id,
    )
    if not agent:
        raise ShareRefused(404, "Not found")

    # People can belong to several workspaces. The offer goes to the one they are
    # working in (accepting copies into whichever they are viewing at the time).
    to = await _one(
        session,
        """select u.id::text, u.name, u.email, o.id::text as org_id, o.name as org_name
             from users u
             left join memberships m on m.user_id = u.id and m.org_id = u.active_org_id
             join orgs o on o.id = coalesce(m.org_id, u.org_id)
            where u.email = :e""",
        e=email.strip().lower(),
    )
    if not to:
        raise ShareRefused(404, "No one with that email address has an account. They need to sign up first.")
    if to["id"] == user_id:
        raise ShareRefused(400, "That is your own account.")
    same = await _one(
        session,
        "select 1 as x from memberships where user_id = cast(:u as uuid) and org_id = cast(:o as uuid)",
        u=to["id"],
        o=org_id,
    )
    if same:
        raise ShareRefused(400, f"{to['name']} is already in this workspace and can see this agent.")
    dupe = await _one(
        session,
        "select id from agent_shares where agent_id = cast(:a as uuid) and to_user_id = cast(:u as uuid)"
        " and status = 'pending'",
        a=agent_id,
        u=to["id"],
    )
    if dupe:
        raise ShareRefused(409, f"{to['name']} already has this agent waiting to be accepted.")

    # The published version when there is one (the reviewed article), else the draft.
    spec: Any = agent["draft_spec"]
    source_version = None
    if agent["status"] == "published" and agent["published_ver"]:
        v = await _one(
            session,
            "select spec, version from agent_versions where agent_id = cast(:a as uuid) and version = :v",
            a=agent_id,
            v=agent["published_ver"],
        )
        if v:
            spec, source_version = v["spec"], v["version"]

    share_id = (
        await session.execute(
            text(
                """insert into agent_shares
                     (agent_id, agent_name, spec, source_version, from_org_id, from_user_id, from_user_name,
                      from_org_name, to_user_id, to_org_id, note)
                   values (cast(:a as uuid), :name, cast(:spec as jsonb), :ver, cast(:fo as uuid), cast(:fu as uuid),
                           :fun, :fon, cast(:tu as uuid), cast(:to as uuid), :note)
                   returning id::text"""
            ),
            {
                "a": agent_id,
                "name": agent["name"],
                "spec": json.dumps(spec),
                "ver": source_version,
                "fo": org_id,
                "fu": user_id,
                "fun": user_name,
                "fon": org_name,
                "tu": to["id"],
                "to": to["org_id"],
                "note": (note or "")[:500],
            },
        )
    ).scalar_one()

    await write_audit(
        session, org_id, user_id, user_name, "Shared agent", "agent", agent_id,
        {"agent": agent["name"], "to": to["email"], "toWorkspace": to["org_name"], "version": source_version},
    )  # fmt: skip
    return {"id": share_id, "to": to, "agent": agent}
