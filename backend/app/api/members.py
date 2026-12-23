"""Members and invitations: the Members page's API, and the invitations waiting for
the signed-in person (the banner across the top of every page). Same paths, rules,
messages and answers as the Next.js app (src/app/api/members, src/app/api/invitations).

The invitation link leads to the sign-in page (APP_URL), where signing up or signing
in joins the workspace (app/api/auth.py)."""

import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.api.deps import CurrentUser, Session
from app.api.workspace import LIMITED
from app.notify import notify
from app.repositories.members import (
    INVITE_DAYS,
    MemberRefused,
    change_role,
    decide_invitation,
    invite,
    list_members,
    my_invitations,
    remove_member,
    withdraw_invitation,
)

router = APIRouter(tags=["members"])


def _uuid_or_none(value: Any) -> str | None:
    """A well-formed id, else None: nothing can have it."""
    try:
        return str(uuid.UUID(str(value)))
    except ValueError:
        return None


def _refused(e: MemberRefused) -> HTTPException:
    return HTTPException(status_code=e.status, detail=e.message)


@router.get("/members", operation_id="listMembers")
async def get_members(user: CurrentUser, session: Session) -> dict:
    """Members of the workspace being viewed, plus invitations still standing (for
    those who may manage members). `viewer` says who is looking: only the owner may
    change roles or remove people."""
    lists = await list_members(session, user.org_id, can_manage=user.can_manage_members)
    return {
        **lists,
        "canManageMembers": user.can_manage_members,
        "viewer": {"id": user.id, "isOwner": user.is_owner, "role": user.role},
        "inviteDays": INVITE_DAYS,
    }


class InviteIn(BaseModel):
    email: Any = None
    role: Any = None


@router.post("/members", operation_id="inviteMember")
async def invite_member(body: InviteIn, request: Request, user: CurrentUser, session: Session) -> dict:
    """Invite someone, with or without an account, to this workspace. Owner and admins
    only. Nobody is added until they accept."""
    if not user.can_manage_members:
        raise HTTPException(status_code=403, detail="Only the workspace owner and admins can invite people.")
    try:
        made = await invite(
            session, org_id=user.org_id, user_id=user.id, user_name=user.name, email=body.email, role=body.role
        )
    except MemberRefused as e:
        raise _refused(e) from None
    await session.commit()

    inv, path = made["invitation"], f"/login?invite={made['token']}"
    settings = request.app.state.settings
    # The new app's sign-in page, which signs up or signs in and joins.
    link = (settings.app_url or "http://localhost:5190").rstrip("/") + path
    await notify(
        session,
        settings.secrets,
        user.org_id,
        http=request.app.state.http,
        event="invitation",
        entity_id=inv["id"],
        to=[inv["email"]],
        subject=f"{user.name} invited you to {user.org_name}",
        body=(
            f'{user.name} invited you to join the workspace "{user.org_name}" as {inv["role"]}.\n\n'
            + (
                "You already have an account — sign in and the invitation is waiting for you."
                if made["has_account"]
                else "Use this link to sign up and join:"
            )
            + f"\n{link}\n\nThe invitation expires in {INVITE_DAYS} days."
        ),
    )
    await session.commit()
    # Emailed when the workspace has an email connection; returned either way so the
    # inviter can always pass it on themselves.
    return {"invitation": inv, "link": path, "hasAccount": made["has_account"]}


class RoleIn(BaseModel):
    role: Any = None


@router.patch("/members/{member_id}", operation_id="changeMemberRole")
async def patch_member(member_id: str, body: RoleIn, user: CurrentUser, session: Session) -> dict:
    """Change someone's role in this workspace. Owner only."""
    if not user.is_owner:
        raise HTTPException(status_code=403, detail="Only the workspace owner can change roles.")
    try:
        role = await change_role(
            session,
            org_id=user.org_id,
            user_id=user.id,
            user_name=user.name,
            member_id=_uuid_or_none(member_id),
            role=body.role,
        )
    except MemberRefused as e:
        raise _refused(e) from None
    await session.commit()
    return {"ok": True, "role": role}


@router.delete("/members/{member_id}", operation_id="removeMember")
async def delete_member(member_id: str, user: CurrentUser, session: Session) -> dict:
    """Remove someone from this workspace. Owner only. Their own workspace is untouched."""
    if not user.is_owner:
        raise HTTPException(status_code=403, detail="Only the workspace owner can remove members.")
    try:
        await remove_member(
            session, org_id=user.org_id, user_id=user.id, user_name=user.name, member_id=_uuid_or_none(member_id)
        )
    except MemberRefused as e:
        raise _refused(e) from None
    await session.commit()
    return {"ok": True}


@router.delete("/invitations/{invitation_id}", operation_id="withdrawInvitation")
async def delete_invitation(invitation_id: str, user: CurrentUser, session: Session) -> dict:
    """Withdraw an invitation that has not been accepted. Owner and admins."""
    if not user.can_manage_members:
        raise HTTPException(status_code=403, detail="Only the workspace owner and admins can withdraw invitations.")
    try:
        await withdraw_invitation(
            session,
            org_id=user.org_id,
            user_id=user.id,
            user_name=user.name,
            invitation_id=_uuid_or_none(invitation_id),
        )
    except MemberRefused as e:
        raise _refused(e) from None
    await session.commit()
    return {"ok": True}


@router.get("/invitations", operation_id="myInvitations")
async def get_my_invitations(user: CurrentUser, session: Session) -> dict:
    """Invitations waiting for the signed-in person, addressed by their email. Not shown to
    someone a workspace's own provider vouched for: that address is only its word."""
    if user.limited:
        return {"invitations": []}
    return {"invitations": await my_invitations(session, user_id=user.id, email=user.email)}


class DecideIn(BaseModel):
    id: Any = None
    token: Any = None
    action: Any = None


@router.post("/invitations", operation_id="decideInvitation")
async def post_invitation(body: DecideIn, user: CurrentUser, session: Session) -> dict:
    """Accept or decline an invitation addressed to you, by id (or link token).
    Accepting drops you straight into the workspace you just joined."""
    if body.action not in ("accept", "decline"):
        raise HTTPException(status_code=400, detail="Choose accept or decline.")
    if user.limited:
        raise HTTPException(status_code=403, detail=LIMITED)
    invitation_id = _uuid_or_none(body.id) if body.id else None
    if body.id and invitation_id is None:
        raise HTTPException(status_code=404, detail="That invitation is no longer valid.")
    try:
        result = await decide_invitation(
            session,
            user_id=user.id,
            user_name=user.name,
            email=user.email,
            invitation_id=invitation_id,
            token=str(body.token) if body.token else None,
            action=body.action,
        )
    except MemberRefused as e:
        raise _refused(e) from None
    await session.commit()
    return result
