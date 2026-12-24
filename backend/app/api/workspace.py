"""Switching workspace, starting one, and the sidebar's counts.

POST /api/workspace keeps the Next.js app's request shape, so its workspace menu
can be pointed here unchanged: {"orgId": ...} switches, {"action": "create",
"name": ...} starts a workspace (admins and owners of the current one only), in the time
zone its creator's browser gives ("timezone"; UTC without one).
"""

import uuid

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.api.deps import CurrentUser, Session
from app.db.tenancy import cross_workspace
from app.repositories.identity import write_audit
from app.repositories.platform import policy as platform_policy
from app.repositories.workspace import create_org, is_member, nav_counts, set_active_org
from app.repositories.workspace_time import for_new_workspace

router = APIRouter(tags=["workspace"])

NAME_MAX = 80
LIMITED = (
    "You are signed in through this workspace's own sign-in, which opens this workspace only. Sign in with your "
    "password to do this."
)


class WorkspaceIn(BaseModel):
    action: str | None = None
    org_id: str | None = Field(default=None, alias="orgId")
    name: str | None = None
    timezone: str | None = None


class WorkspaceOut(BaseModel):
    ok: bool = True
    org_id: str | None = Field(default=None, serialization_alias="orgId")
    name: str | None = None


class NavCountsOut(BaseModel):
    approvals: int = Field(description="Held actions waiting for a decision (plus skill download requests for admins).")
    shares: int = Field(description="Agents shared with you, waiting to be accepted.")
    running: int = Field(description="Runs started in the last 30 minutes that are still running.")


def _uuid_or_none(value: str | None) -> str | None:
    try:
        return str(uuid.UUID(str(value)))
    except ValueError:
        return None


@router.post("/workspace", operation_id="workspace", response_model=WorkspaceOut, response_model_exclude_none=True)
async def workspace(body: WorkspaceIn, user: CurrentUser, session: Session) -> WorkspaceOut:
    if body.action == "create":
        # Starting a workspace is an admin's call: admin (or owner) where you are now.
        if not (user.is_owner or user.role == "admin"):
            raise HTTPException(status_code=403, detail="Only workspace admins can create a workspace.")
        if user.limited:
            raise HTTPException(status_code=403, detail=LIMITED)
        if (await platform_policy(session)).creators != "admins" and not user.platform_admin:
            raise HTTPException(status_code=403, detail="Only platform administrators can create a workspace here.")
        name = (body.name or "").strip()[:NAME_MAX]
        if not name:
            raise HTTPException(status_code=400, detail="Give the workspace a name.")
        timezone = await for_new_workspace(session, body.timezone)
        org_id = await create_org(session, user.id, name, timezone)
        with cross_workspace("the new workspace's own trail"):
            await write_audit(
                session, org_id, user.id, user.name, "Created workspace", "org", org_id,
                {"role": "admin", "name": name, "timezone": timezone},
            )  # fmt: skip
        await session.commit()
        return WorkspaceOut(org_id=org_id, name=name)

    target = _uuid_or_none(body.org_id)
    if not target or not await is_member(session, user.id, target):
        raise HTTPException(status_code=403, detail="You are not a member of that workspace.")
    place = next((m for m in user.memberships if m.org_id == target), None)
    if place is None or place.blocked:
        why = "It is suspended." if place and place.blocked == "suspended" else "Sign in to it with its own sign-in."
        raise HTTPException(status_code=403, detail=f"That workspace cannot be opened with this sign-in. {why}")
    await set_active_org(session, user.id, target)
    await session.commit()
    return WorkspaceOut()


@router.get("/nav-counts", operation_id="navCounts", response_model=NavCountsOut)
async def get_nav_counts(user: CurrentUser, session: Session) -> NavCountsOut:
    """What is waiting, for the sidebar's badges, in the workspace being viewed."""
    c = await nav_counts(session, user.id, user.org_id, include_downloads=user.can_publish, here_only=user.limited)
    return NavCountsOut(approvals=c.approvals, shares=c.shares, running=c.running)
