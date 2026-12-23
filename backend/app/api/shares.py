"""Shares: offering an agent to someone in another workspace, the lists behind the
Shares page, accepting or declining an offer, and withdrawing one. Same rules and
messages as the Next.js app (src/app/api/shares)."""

import uuid

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.api.deps import CurrentUser, Session
from app.db.tenancy import cross_workspace
from app.notify import notify
from app.repositories.identity import write_audit
from app.repositories.sharing import ShareRefused, decide, list_shares, offer_agent, withdraw

router = APIRouter(tags=["shares"])


class ShareIn(BaseModel):
    agentId: str | None = None  # noqa: N815 - the Next.js app's field names
    email: str | None = None
    note: str | None = None


@router.post("/shares", operation_id="shareAgent")
async def share_agent(body: ShareIn, request: Request, user: CurrentUser, session: Session) -> dict:
    """Offers an agent to a person with an account in another workspace. Nothing is
    copied until they accept, and its connections never leave this workspace."""
    if not body.agentId or not (body.email or "").strip():
        raise HTTPException(status_code=400, detail="Choose an agent and enter the person's email address.")
    try:
        agent_id = str(uuid.UUID(body.agentId))
    except ValueError:
        raise HTTPException(status_code=404, detail="Not found") from None
    try:
        share = await offer_agent(
            session,
            org_id=user.org_id,
            org_name=user.org_name,
            user_id=user.id,
            user_name=user.name,
            agent_id=agent_id,
            email=body.email or "",
            note=body.note or "",
        )
    except ShareRefused as e:
        raise HTTPException(status_code=e.status, detail=e.message) from None

    to, agent, note = share["to"], share["agent"], body.note or ""
    # Recorded in the recipient's trail too, so an offer is visible from both sides.
    with cross_workspace("telling the workspace the agent is offered to"):
        await write_audit(
            session, to["org_id"], user.id, user.name, "Received a shared agent", "agent", agent_id,
            {"agent": agent["name"], "from": user.email, "fromWorkspace": user.org_name},
        )  # fmt: skip
    await session.commit()

    # To the recipient's own workspace, since that is where they will accept it.
    with cross_workspace("telling the person the agent is offered to"):
        await notify(
            session,
            request.app.state.settings.secrets,
            to["org_id"],
            http=request.app.state.http,
            event="share_received",
            entity_id=share["id"],
            to=[to["email"]],
            subject=f"{user.name} shared an agent with you",
            body=(
                f'{user.name} ({user.org_name}) sent you the agent "{agent["name"]}".\n\n'
                + (f"They said: {note}\n\n" if note else "")
                + "It is waiting under Shares. Accepting copies it into your workspace as a draft; "
                "its connections and skills are not included, so you grant your own before publishing."
            ),
        )
    await session.commit()
    return {"ok": True, "id": share["id"], "to": {"name": to["name"], "org": to["org_name"]}}


def _share_id(share_id: str) -> str:
    try:
        return str(uuid.UUID(share_id))
    except ValueError:
        raise HTTPException(status_code=404, detail="Not found") from None


@router.get("/shares", operation_id="listShares")
async def get_shares(user: CurrentUser, session: Session) -> dict:
    """Everything the signed-in person has been sent, and everything their workspace has
    sent. `workspace` names where an accepted agent would land: the one being viewed."""
    return {**await list_shares(session, user.id, user.org_id, here_only=user.limited), "workspace": user.org_name}


class DecideIn(BaseModel):
    action: str | None = None


@router.post("/shares/{share_id}", operation_id="decideShare")
async def decide_share(share_id: str, body: DecideIn, user: CurrentUser, session: Session) -> dict:
    """Accept ({"action": "accept"}) or decline an offer sent to you. Accepting adds a
    draft copy, owned by you, to the workspace you are viewing."""
    if body.action not in ("accept", "decline"):
        raise HTTPException(status_code=400, detail="Choose accept or decline.")
    try:
        result = await decide(
            session,
            share_id=_share_id(share_id),
            action=body.action,
            user_id=user.id,
            user_name=user.name,
            user_email=user.email,
            org_id=user.org_id,
            here_only=user.limited,
        )
    except ShareRefused as e:
        raise HTTPException(status_code=e.status, detail=e.message) from None
    await session.commit()
    return result


@router.delete("/shares/{share_id}", operation_id="withdrawShare")
async def withdraw_share(share_id: str, user: CurrentUser, session: Session) -> dict:
    """Withdraw an offer this workspace sent, while it is still waiting."""
    try:
        await withdraw(session, share_id=_share_id(share_id), user_id=user.id, user_name=user.name, org_id=user.org_id)
    except ShareRefused as e:
        raise HTTPException(status_code=e.status, detail=e.message) from None
    await session.commit()
    return {"ok": True}
