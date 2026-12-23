"""Request dependencies: who is signed in.

`current_user` is the Python port of getUser() in the Next.js app: it reads the
session cookie, loads the person and their workspaces on every request (so role
changes apply at once), and picks the workspace they are viewing.
"""

import uuid
from typing import Annotated, Any

from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import tenancy
from app.db.session import get_session
from app.domain.security_policy import may_manage
from app.repositories.identity import memberships_of, user_by_id
from app.schemas.identity import Me, Membership, Permission
from app.security.sessions import COOKIE, read_token

Session = Annotated[AsyncSession, Depends(get_session)]


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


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


async def optional_user(request: Request, session: Session) -> Me | None:
    token = request.cookies.get(COOKIE)
    if not token:
        return None
    user_id = read_token(token, request.app.state.settings.auth_secret.get_secret_value())
    if not user_id or not _is_uuid(user_id):
        return None
    user = await user_by_id(session, user_id)
    if not user:
        return None
    rows = await memberships_of(session, user.id)
    if not rows:
        # Removed from every workspace: no access anywhere.
        return None
    memberships = [
        Membership(org_id=r.org_id, org_name=r.org_name, role=r.role, is_owner=r.owner_id == user.id) for r in rows
    ]
    # The workspace they last chose; the first one if they have since left it.
    active = next((m for m in memberships if m.org_id == user.active_org_id), memberships[0])
    active_row = next(r for r in rows if r.org_id == active.org_id)
    manage = active.is_owner or active.role == "admin"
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
    )


async def current_user(user: Annotated[Me | None, Depends(optional_user)]) -> Me:
    if user is None:
        raise HTTPException(status_code=401, detail="Sign in to continue.")
    return user


CurrentUser = Annotated[Me, Depends(current_user)]
