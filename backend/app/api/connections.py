"""Connections: the systems agents reach through their actions, and the model keys
that run them. Same paths, rules, messages and answers as the Next.js app
(src/app/api/connections), apart from the fixes in app/repositories/connections.py.
Credentials are encrypted and never sent back.

Anyone in the workspace may add, edit and remove connections, as in Next.js, except
the workspace AI key, which only the owner and admins may change."""

import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.api.deps import CurrentUser, Session
from app.domain.connection_types import CONNECTION_GROUPS, CONNECTION_TYPES, powers
from app.repositories.connections import (
    IN_USE,
    IS_WORKSPACE_KEY,
    ConnectionRefused,
    add_connection,
    edit_connection,
    get_owned,
    history,
    list_connections,
    remove_connection,
)
from app.repositories.workspace_key import workspace_key
from app.schemas.identity import Me

router = APIRouter(tags=["connections"])


def _uuid_or_none(value: str) -> str | None:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        return None


def _refused(e: ConnectionRefused) -> HTTPException:
    return HTTPException(status_code=e.status, detail=e.message)


async def _is_workspace_key(request: Request, session: Session, user: Me, connection_id: str) -> bool:
    key = await workspace_key(
        session, user.org_id, server_gemini_key=bool(request.app.state.settings.server_gemini_key)
    )
    # Reading it the first time records the workspace's default choice.
    await session.commit()
    return bool(key and key.get("connectionId") == connection_id)


@router.get("/connections/types", operation_id="connectionTypes")
async def get_types(user: CurrentUser) -> dict:
    """The kinds of connection agents can use, grouped, with what each asks for and
    what it powers. One source for the page and the API's checks."""
    return {"groups": CONNECTION_GROUPS, "types": CONNECTION_TYPES, "powers": powers()}


@router.get("/connections", operation_id="listConnections")
async def get_connections(user: CurrentUser, session: Session) -> dict:
    """The workspace's connections, each with the agents attached. Secrets never."""
    return {"connections": await list_connections(session, user.org_id)}


class AddIn(BaseModel):
    name: Any = None
    kind: Any = None
    config: Any = None
    secret: Any = None


@router.post("/connections", operation_id="addConnection")
async def post_connection(body: AddIn, request: Request, user: CurrentUser, session: Session) -> dict:
    """Add a connection ({name, kind, config, secret}). The secret is encrypted."""
    try:
        row = await add_connection(
            session,
            org_id=user.org_id,
            user_id=user.id,
            user_name=user.name,
            secret_key=request.app.state.settings.auth_secret.get_secret_value(),
            name=body.name,
            kind=body.kind,
            config=body.config,
            secret=body.secret,
        )
    except ConnectionRefused as e:
        raise _refused(e) from None
    await session.commit()
    return {"connection": row}


class EditIn(BaseModel):
    name: Any = None
    config: Any = None
    secret: Any = None


@router.patch("/connections/{connection_id}", operation_id="editConnection")
async def patch_connection(
    connection_id: str, body: EditIn, request: Request, user: CurrentUser, session: Session
) -> dict:
    """Change a connection's name, settings or secret; an empty secret keeps the stored
    one. Editing the workspace AI key is for the owner and admins."""
    conn = await get_owned(session, user.org_id, _uuid_or_none(connection_id))
    if not conn:
        raise HTTPException(status_code=404, detail="Not found")
    if not user.can_manage_members and await _is_workspace_key(request, session, user, conn["id"]):
        raise HTTPException(status_code=403, detail=IN_USE)
    try:
        row = await edit_connection(
            session,
            conn=conn,
            org_id=user.org_id,
            user_id=user.id,
            user_name=user.name,
            secret_key=request.app.state.settings.auth_secret.get_secret_value(),
            name=body.name,
            config=body.config,
            secret=body.secret,
        )
    except ConnectionRefused as e:
        raise _refused(e) from None
    await session.commit()
    return {"connection": row}


@router.delete("/connections/{connection_id}", operation_id="removeConnection")
async def delete_connection(connection_id: str, request: Request, user: CurrentUser, session: Session) -> dict:
    """Remove a connection. Not the workspace AI key: choose another first."""
    valid = _uuid_or_none(connection_id)
    if valid and await _is_workspace_key(request, session, user, valid):
        if user.can_manage_members:
            raise HTTPException(status_code=409, detail=IS_WORKSPACE_KEY)
        raise HTTPException(status_code=403, detail=IN_USE)
    try:
        await remove_connection(session, org_id=user.org_id, user_id=user.id, user_name=user.name, connection_id=valid)
    except ConnectionRefused as e:
        raise _refused(e) from None
    await session.commit()
    return {"ok": True}


@router.get("/connections/{connection_id}", operation_id="connectionHistory")
async def get_history(connection_id: str, user: CurrentUser, session: Session) -> dict:
    """A connection's history from the audit trail: who added, edited, tested it."""
    conn = await get_owned(session, user.org_id, _uuid_or_none(connection_id))
    if not conn:
        raise HTTPException(status_code=404, detail="Not found")
    return {"activity": await history(session, user.org_id, conn["id"])}
