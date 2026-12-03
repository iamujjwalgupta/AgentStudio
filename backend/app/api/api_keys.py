"""API keys: the API keys page's API. Same paths, rules, messages and answers as the
Next.js app (src/app/api/api-keys). Admins (and the owner) only."""

import uuid
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.api.deps import CurrentUser, Session
from app.repositories.api_keys import ADMINS_ONLY, KeyRefused, create_key, list_keys, revoke_key
from app.schemas.identity import Me

router = APIRouter(tags=["api-keys"])


def _admins_only(user: Me) -> None:
    if not (user.is_owner or user.role == "admin"):
        raise HTTPException(status_code=403, detail=ADMINS_ONLY)


@router.get("/api-keys", operation_id="listApiKeys")
async def get_keys(user: CurrentUser, session: Session) -> dict:
    """The workspace's keys (never the keys themselves), and its agents for choosing
    what a key may run."""
    _admins_only(user)
    return await list_keys(session, user.org_id)


class CreateIn(BaseModel):
    name: Any = None
    agentIds: Any = None  # noqa: N815 - the Next.js app's field names


@router.post("/api-keys", operation_id="createApiKey")
async def post_key(body: CreateIn, user: CurrentUser, session: Session) -> dict:
    """Create a key: {name, agentIds?}. Leaving out agentIds (or sending null) lets it
    run every agent. The key is in this answer and nowhere else, ever."""
    _admins_only(user)
    try:
        made = await create_key(
            session, org_id=user.org_id, user_id=user.id, user_name=user.name, name=body.name, agent_ids=body.agentIds
        )
    except KeyRefused as e:
        raise HTTPException(status_code=e.status, detail=e.message) from None
    await session.commit()
    return made


@router.delete("/api-keys/{key_id}", operation_id="revokeApiKey")
async def delete_key(key_id: str, user: CurrentUser, session: Session) -> dict:
    """Revoke a key. Calls with it fail from now on; runs it started stay in the record."""
    _admins_only(user)
    try:
        valid = str(uuid.UUID(key_id))
    except ValueError:
        valid = None
    try:
        await revoke_key(session, org_id=user.org_id, user_id=user.id, user_name=user.name, key_id=valid)
    except KeyRefused as e:
        raise HTTPException(status_code=e.status, detail=e.message) from None
    await session.commit()
    return {"ok": True}
