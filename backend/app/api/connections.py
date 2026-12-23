"""Connections: the systems agents reach through their actions, and the model keys
that run them. Same paths, rules, messages and answers as the Next.js app
(src/app/api/connections), apart from the fixes in app/repositories/connections.py.
Credentials are encrypted and never sent back.

Everyone in the workspace sees them, attaches them to agents and tests them. The owner and
admins add, edit and remove them, and builders too when the workspace's security settings
say so (app/domain/security_policy.py); in the Next.js app anyone may. The workspace AI key
is for the owner and admins only."""

import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.api.deps import CurrentUser, Session, require
from app.api.mcp import probe
from app.domain import mcp
from app.domain.connection_types import CONNECTION_GROUPS, CONNECTION_TYPES, SINGLE_KINDS, powers
from app.domain.providers import PROVIDER_IDS, PROVIDER_LABEL
from app.engine.context import Deps
from app.integrations.testers import test_connection
from app.llm.access import AccessError, Keys, workspace_key_access
from app.llm.calls import test_workspace_key
from app.repositories.connections import (
    IN_USE,
    IS_WORKSPACE_KEY,
    ConnectionRefused,
    add_connection,
    edit_connection,
    get_owned,
    history,
    list_connections,
    record_test,
    remove_connection,
)
from app.repositories.identity import write_audit
from app.repositories.mcp import AGENTS_NOT_ALLOWED, NOT_ALLOWED, address_check, ask_again
from app.repositories.platform import policy as platform_policy
from app.repositories.workspace_key import (
    set_workspace_key,
    value_of,
    workspace_key,
    workspace_key_for,
    workspace_key_options,
)
from app.schemas.identity import Me, Permission
from app.security.crypto import decrypt
from app.security.ssrf import UnsafeUrl

router = APIRouter(tags=["connections"])

NOT_YOURS = (
    "Only the workspace owner and admins can add, change or remove connections. Ask one of them, or ask them to let "
    "builders do it under Security."
)


def _may_manage(user: Me) -> None:
    require(user, Permission.MANAGE_CONNECTIONS, NOT_YOURS)


def _uuid_or_none(value: str) -> str | None:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        return None


def _refused(e: ConnectionRefused) -> HTTPException:
    return HTTPException(status_code=e.status, detail=e.message)


async def _allowed(request: Request, session: Session, kind: Any, config: Any, *, new: bool) -> None:
    """What the platform's policy, or the address of an MCP server or an outside agent, rules out:
    refused when it is saved rather than on an agent's first run."""
    if not isinstance(kind, str) or kind not in (*PROVIDER_IDS, *mcp.KINDS):
        return
    settings = request.app.state.settings
    policy = await platform_policy(session)
    if kind in PROVIDER_IDS:
        if new and policy.providers is not None and kind not in policy.providers:
            raise HTTPException(
                status_code=400, detail=f"Your platform administrator does not allow {PROVIDER_LABEL[kind]}."
            )
        return
    if new and (policy.a2a if kind == "a2a" else policy.mcp).allow == "off":
        raise HTTPException(status_code=400, detail=AGENTS_NOT_ALLOWED if kind == "a2a" else NOT_ALLOWED)
    url = config.get("url") if isinstance(config, dict) else None
    if isinstance(url, str) and url.strip():
        try:
            await address_check(settings, server=True, kind=kind, policy=policy)(url.strip())
        except UnsafeUrl as e:
            raise HTTPException(status_code=400, detail=str(e)) from None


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
    what it powers, and which allow only one per workspace. One source for the page
    and the API's checks."""
    return {"groups": CONNECTION_GROUPS, "types": CONNECTION_TYPES, "powers": powers(), "single": sorted(SINGLE_KINDS)}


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
    _may_manage(user)
    await _allowed(request, session, body.kind, body.config, new=True)
    try:
        row = await add_connection(
            session,
            org_id=user.org_id,
            user_id=user.id,
            user_name=user.name,
            secret_key=request.app.state.settings.secrets,
            name=body.name,
            kind=body.kind,
            config=body.config,
            secret=body.secret,
            can_manage=user.can_manage_members,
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
    _may_manage(user)
    conn = await get_owned(session, user.org_id, _uuid_or_none(connection_id))
    if not conn:
        raise HTTPException(status_code=404, detail="Not found")
    if not user.can_manage_members and await _is_workspace_key(request, session, user, conn["id"]):
        raise HTTPException(status_code=403, detail=IN_USE)
    await _allowed(request, session, conn["kind"], body.config, new=False)
    try:
        row = await edit_connection(
            session,
            conn=conn,
            org_id=user.org_id,
            user_id=user.id,
            user_name=user.name,
            secret_key=request.app.state.settings.secrets,
            name=body.name,
            config=body.config,
            secret=body.secret,
            can_manage=user.can_manage_members,
        )
    except ConnectionRefused as e:
        raise _refused(e) from None
    if conn["kind"] in mcp.KINDS:
        was, now = conn["config"] or {}, row["config"] or {}
        moved = any((was.get(k) or "") != (now.get(k) or "") for k in ("url", "auth", "clientId"))
        if moved or (isinstance(body.secret, str) and body.secret.strip() and now.get("clientId")):
            # Whoever answers there now has been approved for nothing, and gets nobody's sign-in.
            await ask_again(session, user.org_id, conn["id"], tools=(was.get("url") or "") != (now.get("url") or ""))
    await session.commit()
    return {"connection": row}


@router.delete("/connections/{connection_id}", operation_id="removeConnection")
async def delete_connection(connection_id: str, request: Request, user: CurrentUser, session: Session) -> dict:
    """Remove a connection. Not the workspace AI key: choose another first."""
    _may_manage(user)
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


def _keys(request: Request) -> Keys:
    settings = request.app.state.settings
    return Keys(
        secret=settings.secrets,
        server_gemini_key=settings.server_gemini_key,
        allow_private_model_urls=settings.allow_private_model_urls,
    )


@router.post("/connections/{connection_id}", operation_id="testConnection")
async def post_test(connection_id: str, request: Request, user: CurrentUser, session: Session) -> dict:
    """Prove the credential works before an agent depends on it. The result is kept on
    the connection (config.lastTest) and in the audit trail. Messaging tests post a
    real test message."""
    conn = await get_owned(session, user.org_id, _uuid_or_none(connection_id))
    if not conn:
        raise HTTPException(status_code=404, detail="Not found")
    keys = _keys(request)
    if conn["kind"] in mcp.KINDS:
        result = await probe(Deps.of(request.app), user, conn)
    else:
        secret = decrypt(conn["secret_enc"], keys.secret) if conn["secret_enc"] else ""
        result = await test_connection(session, request.app.state.http, keys, user.org_id, conn, secret)
    await record_test(
        session,
        org_id=user.org_id,
        user_id=user.id,
        user_name=user.name,
        connection_id=conn["id"],
        ok=result["ok"],
        detail=result["detail"],
    )
    await session.commit()
    return result


# ── the workspace AI key ────────────────────────────────────────────────────

AI_KEY_FORBIDDEN = "Only the workspace owner and admins can see or change the workspace AI key."


@router.get("/workspace/ai-key", operation_id="workspaceAiKey")
async def get_ai_key(request: Request, user: CurrentUser, session: Session) -> dict:
    """The key drafting runs on, and the keys it could be. Owner and admins only."""
    if not user.can_manage_members:
        raise HTTPException(status_code=403, detail=AI_KEY_FORBIDDEN)
    server = bool(request.app.state.settings.server_gemini_key)
    key = await workspace_key(session, user.org_id, server_gemini_key=server)
    await session.commit()  # the first read records the workspace's default
    options = await workspace_key_options(session, user.org_id, server_gemini_key=server)
    value = value_of(key)
    # A chosen key that is no longer among the options (removed, env unset) leaves drafting off.
    return {"value": value, "broken": bool(value) and not any(o["value"] == value for o in options), "options": options}


class AiKeyIn(BaseModel):
    value: Any = None


@router.put("/workspace/ai-key", operation_id="setWorkspaceAiKey", response_model=None)
async def put_ai_key(body: AiKeyIn, request: Request, user: CurrentUser, session: Session) -> dict | JSONResponse:
    """Choose the workspace AI key. It is tested first and only saved when it works,
    so drafting is never pointed at a key that is already failing."""
    if not user.can_manage_members:
        raise HTTPException(status_code=403, detail=AI_KEY_FORBIDDEN)
    server = bool(request.app.state.settings.server_gemini_key)
    chosen = (
        await workspace_key_for(session, user.org_id, body.value, server_gemini_key=server)
        if isinstance(body.value, str)
        else None
    )
    if not chosen:
        raise HTTPException(status_code=400, detail="Choose one of this workspace's model keys.")
    try:
        access = await workspace_key_access(session, user.org_id, chosen, _keys(request))
        test = await test_workspace_key(request.app.state.http, access)
    except AccessError as e:
        test = {"ok": False, "detail": str(e)}
    if not test["ok"]:
        return JSONResponse(
            status_code=400, content={"detail": f"Not saved: the key did not work. {test['detail']}", "test": test}
        )
    before = await workspace_key(session, user.org_id, server_gemini_key=server)
    options = await workspace_key_options(session, user.org_id, server_gemini_key=server)

    def label_of(k: dict[str, str] | None) -> str:
        if not k:
            return "none"
        found = next((o["label"] for o in options if o["value"] == value_of(k)), None)
        return found or PROVIDER_LABEL[k["provider"]]

    await set_workspace_key(session, user.org_id, chosen)
    await write_audit(
        session, user.org_id, user.id, user.name, "Changed workspace AI key", "org", user.org_id,
        {"from": label_of(before), "to": label_of(chosen), "test": test["detail"]},
    )  # fmt: skip
    await session.commit()
    return {"ok": True, "value": value_of(chosen), "test": test}
