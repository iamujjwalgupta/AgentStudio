"""Sharing an agent with someone in another workspace (POST /api/shares). Same rules
and messages as the Next.js app. The Shares page itself (listing, accepting) moves
later."""

import uuid

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.api.deps import CurrentUser, Session
from app.notify import notify
from app.repositories.identity import write_audit
from app.repositories.sharing import ShareRefused, offer_agent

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
    await write_audit(
        session, to["org_id"], user.id, user.name, "Received a shared agent", "agent", agent_id,
        {"agent": agent["name"], "from": user.email, "fromWorkspace": user.org_name},
    )  # fmt: skip
    await session.commit()

    # To the recipient's own workspace, since that is where they will accept it.
    await notify(
        session,
        request.app.state.settings.auth_secret.get_secret_value(),
        to["org_id"],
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
