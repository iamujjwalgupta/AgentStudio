"""Members and invitations: a port of src/app/api/members, src/app/api/invitations
and src/lib/invitations.ts. Who is in a workspace, inviting people, changing roles,
removing people, withdrawing invitations, and the invitations waiting for the
signed-in person. Same rules, words and audit entries as the Next.js app."""

import re
import secrets
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.tenancy import across_workspaces
from app.domain.schedule import to_iso_string
from app.repositories.identity import write_audit
from app.repositories.sessions import end_for_workspace

ROLES = ("admin", "builder", "approver")
ENDED = "Your organisation's directory has ended this person's access to the workspace. Restore it there first."
INVITE_DAYS = 14
_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


class MemberRefused(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


async def _one(session: AsyncSession, sql: str, **params: Any) -> dict[str, Any] | None:
    row = (await session.execute(text(sql), params)).mappings().first()
    return dict(row) if row else None


async def _all(session: AsyncSession, sql: str, **params: Any) -> list[dict[str, Any]]:
    return [dict(r) for r in (await session.execute(text(sql), params)).mappings().all()]


def _iso(row: dict[str, Any], *keys: str) -> dict[str, Any]:
    for k in keys:
        if row.get(k) is not None:
            row[k] = to_iso_string(row[k])
    return row


async def list_members(session: AsyncSession, org_id: str, *, can_manage: bool) -> dict[str, Any]:
    """Members of the workspace, the owner first, and (for those who manage members)
    the invitations still standing. Tokens are never listed."""
    members = await _all(
        session,
        """select us.id::text, us.email, us.name, m.role, m.created_at, (o.owner_id = us.id) as is_owner
             from memberships m
             join users us on us.id = m.user_id
             join orgs o on o.id = m.org_id
            where m.org_id = cast(:o as uuid)
            order by (o.owner_id = us.id) desc, us.name""",
        o=org_id,
    )
    invitations = (
        await _all(
            session,
            """select id::text, email, role, status, invited_by_name, created_at, expires_at,
                      (expires_at < now()) as expired
                 from invitations where org_id = cast(:o as uuid) and status = 'pending'
                order by created_at desc""",
            o=org_id,
        )
        if can_manage
        else []
    )
    return {
        "members": [_iso(m, "created_at") for m in members],
        "invitations": [_iso(i, "created_at", "expires_at") for i in invitations],
    }


async def invite(
    session: AsyncSession, *, org_id: str, user_id: str, user_name: str, email: Any, role: Any
) -> dict[str, Any]:
    """Records the invitation and its audit entry. Returns it with its link token and
    whether the address already has an account."""
    addr = str(email or "").strip().lower()
    if not addr or not _EMAIL.fullmatch(addr):
        raise MemberRefused(400, "Enter a valid email address.")
    if role not in ROLES:
        raise MemberRefused(400, "Choose a role.")

    existing = await _one(session, "select id::text, name from users where lower(email) = :e", e=addr)
    if existing:
        already = await _one(
            session,
            "select 1 from memberships where user_id = cast(:u as uuid) and org_id = cast(:o as uuid)",
            u=existing["id"],
            o=org_id,
        )
        if already:
            raise MemberRefused(409, f"{existing['name']} is already in this workspace.")
    if await access_ended(session, org_id, email=addr):
        raise MemberRefused(409, ENDED)

    pending = await _one(
        session,
        "select id from invitations where org_id = cast(:o as uuid) and lower(email) = :e and status = 'pending'",
        o=org_id,
        e=addr,
    )
    if pending:
        raise MemberRefused(409, "That address already has an invitation waiting.")

    token = secrets.token_urlsafe(24)
    inv = await _one(
        session,
        """insert into invitations (org_id, email, role, token, invited_by, invited_by_name, expires_at)
           values (cast(:o as uuid), :e, :r, :t, cast(:u as uuid), :n, now() + make_interval(days => :d))
           returning id::text, email, role, expires_at""",
        o=org_id,
        e=addr,
        r=role,
        t=token,
        u=user_id,
        n=user_name,
        d=INVITE_DAYS,
    )
    assert inv is not None
    await write_audit(
        session, org_id, user_id, user_name, "Invited someone to the workspace", "user", None,
        {"email": addr, "role": role},
    )  # fmt: skip
    return {"invitation": _iso(inv, "expires_at"), "token": token, "has_account": bool(existing)}


async def access_ended(session: AsyncSession, org_id: str, *, email: str) -> bool:
    """Whether the workspace's directory (SCIM) has ended the access of whoever has this address."""
    row = await _one(
        session,
        """select 1 as x from scim_users s join users u on u.id = s.user_id
            where s.org_id = cast(:o as uuid) and not s.active
              and (lower(u.email) = lower(:e) or lower(s.email) = lower(:e))
            limit 1""",
        o=org_id,
        e=email,
    )
    return row is not None


async def leave(session: AsyncSession, org_id: str, member_id: str) -> bool:
    """Takes someone out of a workspace with what they had in it: their sign-ins to its MCP servers,
    their sessions through its own provider. False when they were not in it."""
    gone = await _one(
        session,
        "delete from memberships where user_id = cast(:u as uuid) and org_id = cast(:o as uuid) returning id",
        u=member_id,
        o=org_id,
    )
    for table in ("oauth_tokens", "oauth_states"):
        await session.execute(
            text(f"delete from {table} where user_id = cast(:u as uuid) and org_id = cast(:o as uuid)"),
            {"u": member_id, "o": org_id},
        )
    await end_for_workspace(session, member_id, org_id, "Removed from the workspace")
    # Somewhere they still belong on their next request.
    await session.execute(
        text(
            """update users
                  set active_org_id = (select org_id from memberships where user_id = cast(:u as uuid) limit 1)
                where id = cast(:u as uuid) and active_org_id = cast(:o as uuid)"""
        ),
        {"u": member_id, "o": org_id},
    )
    return gone is not None


async def _owner_of(session: AsyncSession, org_id: str) -> str | None:
    row = await _one(session, "select owner_id::text from orgs where id = cast(:o as uuid)", o=org_id)
    return row["owner_id"] if row else None


async def change_role(
    session: AsyncSession, *, org_id: str, user_id: str, user_name: str, member_id: str | None, role: Any
) -> str:
    """`member_id` is None when it is not an id at all (nobody can have it)."""
    if role not in ROLES:
        raise MemberRefused(400, "Choose a role.")
    if member_id is not None and await _owner_of(session, org_id) == member_id:
        raise MemberRefused(400, "The workspace owner's role cannot be changed.")
    row = (
        await _one(
            session,
            """update memberships set role = :r
                where user_id = cast(:u as uuid) and org_id = cast(:o as uuid) returning role""",
            r=role,
            u=member_id,
            o=org_id,
        )
        if member_id
        else None
    )
    if not row:
        raise MemberRefused(404, "Not found")
    who = await _one(session, "select name, email from users where id = cast(:u as uuid)", u=member_id)
    await write_audit(
        session, org_id, user_id, user_name, "Changed a member's role", "user", member_id,
        {"member": who["email"] if who else None, "role": role},
    )  # fmt: skip
    return str(row["role"])


async def remove_member(
    session: AsyncSession, *, org_id: str, user_id: str, user_name: str, member_id: str | None
) -> None:
    """Takes away their access to this workspace; their own workspace is untouched."""
    if member_id is not None and await _owner_of(session, org_id) == member_id:
        raise MemberRefused(400, "The workspace owner cannot be removed.")
    if member_id is None:
        raise MemberRefused(404, "Not found")
    who = await _one(session, "select name, email from users where id = cast(:u as uuid)", u=member_id)
    if not await leave(session, org_id, member_id):
        raise MemberRefused(404, "Not found")
    await write_audit(
        session, org_id, user_id, user_name, "Removed a member", "user", member_id,
        {"member": who["email"] if who else None},
    )  # fmt: skip


async def withdraw_invitation(
    session: AsyncSession, *, org_id: str, user_id: str, user_name: str, invitation_id: str | None
) -> None:
    inv = (
        await _one(
            session,
            """update invitations set status = 'revoked'
                where id = cast(:i as uuid) and org_id = cast(:o as uuid) and status = 'pending'
                returning email""",
            i=invitation_id,
            o=org_id,
        )
        if invitation_id
        else None
    )
    if not inv:
        raise MemberRefused(404, "Not found, or already decided.")
    await write_audit(
        session, org_id, user_id, user_name, "Withdrew an invitation", "user", None, {"email": inv["email"]}
    )


async def take_ownership(session: AsyncSession, org_id: str, user_id: str) -> None:
    """For the first person into a workspace a platform administrator made for them: its owner,
    unless it has one by now."""
    await session.execute(
        text("update orgs set owner_id = cast(:u as uuid) where id = cast(:o as uuid) and owner_id is null"),
        {"u": user_id, "o": org_id},
    )


# ── invitations addressed to the signed-in person ──────────────────────────────


@across_workspaces("invitations come from workspaces the person is not in yet")
async def my_invitations(session: AsyncSession, *, user_id: str, email: str) -> list[dict[str, Any]]:
    """Waiting, unexpired, and for a workspace they are not already in."""
    rows = await _all(
        session,
        """select i.id::text, i.role, i.created_at, i.expires_at, i.invited_by_name, o.name as org_name
             from invitations i join orgs o on o.id = i.org_id
            where lower(i.email) = lower(:e) and i.status = 'pending' and i.expires_at > now()
              and not exists (select 1 from memberships m where m.user_id = cast(:u as uuid) and m.org_id = i.org_id)
            order by i.created_at desc""",
        e=email,
        u=user_id,
    )
    return [_iso(r, "created_at", "expires_at") for r in rows]


@across_workspaces("a person answers an invitation from another workspace")
async def decide_invitation(
    session: AsyncSession,
    *,
    user_id: str,
    user_name: str,
    email: str,
    invitation_id: str | None,
    token: str | None,
    action: str,
) -> dict[str, Any]:
    """Accept or decline an invitation sent to this person's address, picked by id or
    by link token. Accepting joins the workspace and makes it the one they view."""
    inv = await _one(
        session,
        """select i.id::text, i.org_id::text, i.role, i.invited_by_name, i.as_owner, o.name as org_name
             from invitations i join orgs o on o.id = i.org_id
            where (cast(:i as uuid) is null or i.id = cast(:i as uuid))
              and (cast(:t as text) is null or i.token = cast(:t as text))
              and lower(i.email) = lower(:e) and i.status = 'pending' and i.expires_at > now()
            limit 1""",
        i=invitation_id,
        t=token,
        e=email,
    )
    if not inv:
        raise MemberRefused(404, "That invitation is no longer valid.")

    if action == "decline":
        await session.execute(
            text("update invitations set status = 'revoked', accepted_at = now() where id = cast(:i as uuid)"),
            {"i": inv["id"]},
        )
        return {"ok": True, "status": "declined"}

    if await access_ended(session, inv["org_id"], email=email):
        raise MemberRefused(403, ENDED)
    if inv["as_owner"]:
        await take_ownership(session, inv["org_id"], user_id)
    await session.execute(
        text(
            """insert into memberships (user_id, org_id, role) values (cast(:u as uuid), cast(:o as uuid), :r)
               on conflict (user_id, org_id) do update set role = excluded.role"""
        ),
        {"u": user_id, "o": inv["org_id"], "r": inv["role"]},
    )
    await session.execute(
        text(
            """update invitations set status = 'accepted', accepted_at = now(), accepted_by = cast(:u as uuid)
                where id = cast(:i as uuid)"""
        ),
        {"u": user_id, "i": inv["id"]},
    )
    await session.execute(
        text("update users set active_org_id = cast(:o as uuid) where id = cast(:u as uuid)"),
        {"u": user_id, "o": inv["org_id"]},
    )
    await write_audit(
        session, inv["org_id"], user_id, user_name, "Joined workspace", "user", user_id,
        {"role": inv["role"], "invitedBy": inv["invited_by_name"]},
    )  # fmt: skip
    return {"ok": True, "status": "accepted", "orgName": inv["org_name"]}
