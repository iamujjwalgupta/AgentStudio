"""Request dependencies: who is signed in.

`current_user` is the Python port of getUser() in the Next.js app: it reads the
session cookie, loads the person and their workspaces on every request (so role
changes apply at once), and picks the workspace they are viewing.
"""

from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import tenancy
from app.db.session import get_session
from app.domain.security_policy import may_manage
from app.repositories import sessions
from app.repositories.identity import MembershipRow, UserRow, memberships_of, user_by_id
from app.repositories.platform import SUSPENDED, is_platform_admin
from app.schemas.identity import Me, Membership, Permission
from app.security.sessions import COOKIE, read_session

Session = Annotated[AsyncSession, Depends(get_session)]


class AccessBlocked(Exception):
    """Signed in, and a member, but none of their workspaces may be opened with this session."""

    def __init__(self, m: MembershipRow, why: str) -> None:
        super().__init__(why)
        self.code = why
        self.workspace = m.org_name
        self.sso = m.sso_name if why == "sso" else None
        if why == "sso":
            self.message = f"{m.org_name} asks its people to use its own sign-in."
        else:
            self.message = f"{SUSPENDED} Reason: {m.suspended_why}" if m.suspended_why else SUSPENDED


def install_blocked(app: FastAPI) -> None:
    async def answer(request: Request, e: Exception) -> JSONResponse:
        assert isinstance(e, AccessBlocked)
        return JSONResponse(
            {"detail": e.message, "code": e.code, "workspace": e.workspace, "sso": e.sso}, status_code=403
        )

    app.add_exception_handler(AccessBlocked, answer)


def blocked(m: MembershipRow, user_id: str, signed: sessions.SignIn) -> str | None:
    """Why a workspace cannot be opened with this session, or None. An owner can always get in with
    their password: a provider that stops working must not lock everyone out."""
    if m.suspended:
        return "suspended"
    if m.sso_required and m.org_id not in signed.org_ids and m.owner_id != user_id:
        return "sso"
    return None


def _permissions(is_owner: bool, role: str, policy: Any = None) -> list[Permission]:
    perms: list[Permission] = []
    if is_owner or role == "admin":
        perms += [Permission.MANAGE_MEMBERS, Permission.PUBLISH_AGENTS, Permission.CREATE_WORKSPACE]
    if is_owner or role == "approver":
        perms.append(Permission.DECIDE_APPROVALS)
    for area, permission in (("connections", Permission.MANAGE_CONNECTIONS), ("apps", Permission.MANAGE_APPS)):
        if may_manage(area, is_admin=is_owner or role == "admin", role=role, policy=policy):
            perms.append(permission)
    return perms


def require(user: Me, permission: Permission, message: str) -> None:
    """403 with `message` unless the person has the permission where they are."""
    if permission not in user.permissions:
        raise HTTPException(status_code=403, detail=message)


async def signed_in(request: Request, session: AsyncSession) -> tuple[UserRow, sessions.SignIn] | None:
    """Whose session the cookie is, while it stands: not ended, and the account not switched off."""
    cookie = request.cookies.get(COOKIE)
    token = read_session(cookie, request.app.state.settings.auth_secret.get_secret_value()) if cookie else None
    if token is None:
        return None
    user = await user_by_id(session, token.user_id)
    if not user or user.disabled_at is not None:
        return None
    signed = await sessions.behind(session, token, user.sessions_valid_from)
    return (user, signed) if signed else None


async def optional_user(request: Request, session: Session) -> Me | None:
    found = await signed_in(request, session)
    if found is None:
        return None
    user, signed = found
    # A sign-in through one workspace's provider opens, and shows, that one alone.
    rows = [r for r in await memberships_of(session, user.id) if signed.everywhere or r.org_id in signed.org_ids]
    if not rows:
        # Removed from every workspace: no access anywhere.
        return None
    memberships = [
        Membership(
            org_id=r.org_id,
            org_name=r.org_name,
            role=r.role,
            is_owner=r.owner_id == user.id,
            blocked=(why := blocked(r, user.id, signed)),
            sso=r.sso_name if why == "sso" else None,
        )
        for r in rows
    ]
    usable = [m for m in memberships if m.blocked is None]
    if not usable:
        first = next((r for r in rows if r.org_id == user.active_org_id), rows[0])
        raise AccessBlocked(first, blocked(first, user.id, signed) or "suspended")
    # The workspace they last chose; the first one if they have since left it.
    active = next((m for m in usable if m.org_id == user.active_org_id), usable[0])
    active_row = next(r for r in rows if r.org_id == active.org_id)
    manage = active.is_owner or active.role == "admin"
    # Never through a workspace's provider: whoever runs it would decide who runs the platform.
    platform_admin = signed.everywhere and await is_platform_admin(session, user.id)
    request.state.signed = signed
    # What this request does from here on, it does for this workspace (app/db/tenancy.py).
    tenancy.enter(active.org_id, user.id)
    return Me(
        id=user.id,
        email=user.email,
        name=user.name,
        org_id=active.org_id,
        org_name=active.org_name,
        role=active.role,
        is_owner=active.is_owner,
        timezone=active_row.timezone or "UTC",
        memberships=memberships,
        permissions=_permissions(active.is_owner, active.role, active_row.policy),
        can_manage_members=manage,
        can_publish=manage,
        platform_admin=platform_admin,
        signed_in_with=signed.method,
        limited=not signed.everywhere,
    )


async def current_user(user: Annotated[Me | None, Depends(optional_user)]) -> Me:
    if user is None:
        raise HTTPException(status_code=401, detail="Sign in to continue.")
    return user


CurrentUser = Annotated[Me, Depends(current_user)]
