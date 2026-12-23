"""MCP servers, and agents that run somewhere else (A2A): finding the tools a server offers, an
admin's decision about each, and each person's own sign-in.

The server itself is a connection (kind "mcp" or "a2a", app/api/connections.py) and is added,
edited and removed there. Everyone in the workspace sees its tools and signs in as themselves;
whoever manages connections looks for its tools; only the owner and admins approve one."""

import uuid
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

from app.api.deps import CurrentUser, Session, require
from app.domain import mcp
from app.domain.schedule import to_iso_string
from app.engine.context import Deps
from app.integrations import oauth
from app.integrations.mcp import McpError, McpServer, ServerSaid, SignInNeeded
from app.repositories import mcp as store
from app.repositories.connections import get_owned
from app.repositories.identity import write_audit
from app.repositories.platform import policy as platform_policy
from app.schemas.identity import Me, Permission
from app.security.crypto import decrypt
from app.security.ssrf import UnsafeUrl
from app.tools.mcp_tools import connect

router = APIRouter(tags=["mcp"])

ADMINS_ONLY = "Only the workspace owner and admins can approve or block a tool."
NOT_MANAGER = "Only people who may change connections can look for a server's tools."
CHANGED = "The server has changed this tool since you opened it. Look at it again before you decide."
NO_APP_URL = "Signing in needs this installation's own address (APP_URL), which is not set. Ask whoever runs it."


async def _server_of(session: Session, user: Me, connection_id: str) -> dict[str, Any]:
    try:
        wanted = str(uuid.UUID(connection_id))
    except ValueError:
        raise HTTPException(status_code=404, detail="Not found") from None
    conn = await get_owned(session, user.org_id, wanted)
    if not conn or conn["kind"] not in mcp.KINDS:
        raise HTTPException(status_code=404, detail="Not found")
    return conn


def _app_url(request: Request) -> str:
    """Where people open this installation: what it registers with a sign-in service, so never
    taken from the request, except on a developer's own machine."""
    settings = request.app.state.settings
    if settings.app_url:
        return str(settings.app_url).rstrip("/")
    if settings.dev_routes_enabled:
        return "http://localhost:5190"
    raise HTTPException(status_code=409, detail=NO_APP_URL)


def _tool_out(r: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": r["id"],
        "toolId": r["tool_id"],
        "name": r["name"],
        "title": r["title"],
        "description": r["description"],
        "schema": r["input_schema"],
        "annotations": r["annotations"],
        "digest": r["digest"],
        "status": r["status"],
        "offered": r["offered"],
        "effect": r["effect"],
        "suggested": mcp.suggested(r["annotations"], r["tool_id"]),
        "repeatable": r["repeatable"],
        "previous": r["previous"],
        "warnings": mcp.warnings(r["description"], r["input_schema"]),
        "ratedBy": r["rated_by"],
        "ratedAt": to_iso_string(r["rated_at"]) if r["rated_at"] else None,
    }


@router.get("/connections/{connection_id}/mcp", operation_id="mcpServer")
async def get_server(connection_id: str, request: Request, user: CurrentUser, session: Session) -> dict:
    """The server's tools with what was decided about each, and whether you are signed in to it."""
    conn = await _server_of(session, user, connection_id)
    settings = request.app.state.settings
    how = store.auth_of(conn)
    return {
        "enabled": not store.off(settings, conn["kind"], await platform_policy(session)),
        "auth": how,
        "signIn": await store.sign_in_of(session, user.org_id, user.id, conn["id"]) if how == "oauth" else None,
        "redirect": oauth.redirect_address(settings.app_url) if settings.app_url else None,
        "canRate": user.can_manage_members,
        "tools": [_tool_out(r) for r in await store.workspace_tools(session, user.org_id, conn["id"])],
    }


async def probe(deps: Deps, user: Me, conn: dict[str, Any]) -> dict[str, Any]:
    """Whether the server answers this person, as a connection's test reports it."""
    try:
        server = await connect(deps, user.org_id, user.id, conn)
        try:
            found = await server.tools()
        finally:
            await server.close()
    except ServerSaid as e:
        return {"ok": False, "detail": f"{e} It said: {e.said}"}
    except RuntimeError as e:
        return {"ok": False, "detail": str(e)}
    if conn["kind"] == "a2a":
        return {"ok": True, "detail": f"Showed its Agent Card: {found[0]['title']} ({server.version})"}
    return {"ok": True, "detail": f"Answered with {len(found)} tool{'' if len(found) == 1 else 's'} ({server.version})"}


@router.post("/connections/{connection_id}/mcp/tools", operation_id="findMcpTools")
async def find_tools(connection_id: str, request: Request, user: CurrentUser, session: Session) -> dict:
    """Asks the server what it offers now. New tools, and approved ones that have changed, wait
    for an admin."""
    require(user, Permission.MANAGE_CONNECTIONS, NOT_MANAGER)
    conn = await _server_of(session, user, connection_id)
    deps = Deps.of(request.app)
    try:
        server = await connect(deps, user.org_id, user.id, conn)
        try:
            raw = await server.tools()
        finally:
            await server.close()
    except ServerSaid as e:
        raise HTTPException(status_code=502, detail=f"{e} It said: {e.said}") from None
    except SignInNeeded as e:
        raise HTTPException(status_code=409, detail=str(e)) from None
    except RuntimeError as e:
        raise HTTPException(status_code=502, detail=str(e)) from None
    found: dict[str, mcp.Offered] = {}
    refused = []
    for t in raw:
        try:
            one = mcp.offered(t)
            if one.name in found:
                raise ValueError("the server lists it twice")
            found[one.name] = one
        except ValueError as e:
            refused.append({"name": str(t["name"])[:80], "why": str(e)})
    counts = await store.store_offered(session, user.org_id, conn, list(found.values()))
    did = "Read Agent Card" if conn["kind"] == "a2a" else "Looked for MCP tools"
    await write_audit(
        session, user.org_id, user.id, user.name, did, "connection", conn["id"],
        {"name": conn["name"], "found": len(found), **counts, "refused": len(refused)},
    )  # fmt: skip
    await session.commit()
    return {
        **counts,
        "refused": refused,
        "tools": [_tool_out(r) for r in await store.workspace_tools(session, user.org_id, conn["id"])],
    }


class RateIn(BaseModel):
    status: Any = None
    effect: Any = None
    repeatable: Any = None
    digest: Any = None


@router.patch("/connections/{connection_id}/mcp/tools/{row_id}", operation_id="rateMcpTool")
async def rate_tool(connection_id: str, row_id: str, body: RateIn, user: CurrentUser, session: Session) -> dict:
    """An admin approves a tool, saying what it does, or blocks it. `digest` is of the
    description they saw: if the server has changed it since, nothing is decided."""
    if not user.can_manage_members:
        raise HTTPException(status_code=403, detail=ADMINS_ONLY)
    conn = await _server_of(session, user, connection_id)
    row = next((r for r in await store.workspace_tools(session, user.org_id, conn["id"]) if r["id"] == row_id), None)
    if row is None:
        raise HTTPException(status_code=404, detail="Not found")
    if body.status not in ("approved", "blocked"):
        raise HTTPException(status_code=400, detail="Approve the tool or block it.")
    effect = body.effect if body.effect in mcp.EFFECTS else None
    if body.status == "approved":
        if effect is None:
            raise HTTPException(
                status_code=400,
                detail="Say what the tool does: only reads, changes something, or can destroy something.",
            )
        why = mcp.contradicts(effect, row["annotations"])
        if why:
            raise HTTPException(status_code=400, detail=why)
    done = await store.rate(
        session,
        user.org_id,
        row_id,
        user_id=user.id,
        status=body.status,
        effect=effect,
        repeatable=body.repeatable is True and effect in ("write", "destructive"),
        digest=body.digest if isinstance(body.digest, str) else "",
    )
    if done is None:
        raise HTTPException(status_code=409, detail=CHANGED)
    await write_audit(
        session, user.org_id, user.id, user.name,
        f"{'Approved' if body.status == 'approved' else 'Blocked'} "
        f"{'outside agent' if conn['kind'] == 'a2a' else 'MCP tool'}", "connection", conn["id"],
        {"name": conn["name"], "tool": done["tool_id"], "effect": done["effect"], "repeatable": done["repeatable"]},
    )  # fmt: skip
    await session.commit()
    rows = await store.workspace_tools(session, user.org_id, conn["id"])
    return {"tool": _tool_out(next(r for r in rows if r["id"] == row_id))}


# ── signing in ─────────────────────────────────────────────────────────────────


async def _nobody(_renew: bool) -> dict[str, str]:
    return {}


async def _challenge(deps: Deps, conn: dict[str, Any], url: str) -> str:
    """What the server says to somebody who is not signed in: where its sign-in is."""
    try:
        await McpServer(deps.http, url, _nobody, name=conn["name"]).tools()
    except SignInNeeded as e:
        return e.challenge
    except ServerSaid:
        return ""
    return ""


@router.post("/connections/{connection_id}/oauth", operation_id="startMcpSignIn")
async def start_sign_in(connection_id: str, request: Request, user: CurrentUser, session: Session) -> dict:
    """Where to send your browser to sign in to this server as yourself."""
    conn = await _server_of(session, user, connection_id)
    deps = Deps.of(request.app)
    settings = deps.settings
    policy = await platform_policy(session)
    off = store.off(settings, conn["kind"], policy)
    if off:
        raise HTTPException(status_code=409, detail=off)
    if store.auth_of(conn) != "oauth":
        raise HTTPException(status_code=400, detail="This server is not set up for people to sign in to.")
    app_url = _app_url(request)
    redirect = oauth.redirect_address(app_url)
    url = store.url_of(conn)
    check = store.address_check(settings)
    try:
        await store.address_check(settings, server=True, policy=policy)(url)
        service = await oauth.discover(deps.http, url, await _challenge(deps, conn, url), check)
        entered = str((conn["config"] or {}).get("clientId") or "").strip()
        client: oauth.Client | None
        if entered:
            secret = decrypt(conn["secret_enc"], settings.secrets) if conn["secret_enc"] else None
            client = oauth.Client(entered, secret, oauth.method_for(service, bool(secret)))
        else:
            client = await store.client_for(
                session, settings.secrets, user.org_id, conn["id"], url=url, issuer=service.issuer, redirect=redirect
            ) or await oauth.register(deps.http, service, app_url, check)
    except (oauth.OAuthError, UnsafeUrl, McpError) as e:
        raise HTTPException(status_code=502, detail=f"{conn['name']}: {e}") from None
    # Asked for as well: what an agent's call was refused for want of.
    before = await store.sign_in_of(session, user.org_id, user.id, conn["id"])
    chosen = str((conn["config"] or {}).get("scopes") or "").strip()
    scopes = {
        *(chosen or service.scope or "").split(),
        *((before or {}).get("scope") or "").split(),
        *((before or {}).get("wanted_scope") or "").split(),
    }
    await store.keep_client(
        session, settings.secrets, user.org_id, conn["id"], client, service, url=url, redirect=redirect
    )
    scope = " ".join(sorted(scopes)) or None
    state, verifier = await store.begin(session, settings.secrets, user.org_id, user.id, conn["id"], scope)
    await session.commit()
    to = oauth.authorize_address(service, client, redirect=redirect, state=state, verifier=verifier, scope=scope)
    return {"url": to}


def _back(connection_id: str | None, why: str | None = None) -> RedirectResponse:
    query = {**({"open": connection_id} if connection_id else {}), "signin": why or "done"}
    # 303, and no referrer: the address they came by holds the code.
    return RedirectResponse(
        f"/connections?{urlencode(query)}", status_code=303, headers={"referrer-policy": "no-referrer"}
    )


@router.get("/oauth/callback", operation_id="finishMcpSignIn", response_class=RedirectResponse)
async def finish_sign_in(
    request: Request,
    user: CurrentUser,
    session: Session,
    state: str = "",
    code: str = "",
    iss: str | None = None,
    error: str | None = None,
) -> RedirectResponse:
    """Where a sign-in service sends a person back. Good once, for the person who began it."""
    settings = request.app.state.settings
    begun = await store.finish(session, settings.secrets, user.org_id, user.id, state) if state else None
    await session.commit()
    if begun is None:
        return _back(None, "lost")
    cid, service = begun["connection_id"], begun["service"]
    # Who is answering is settled before anything they say is looked at (RFC 9207).
    if not oauth.came_from(service, iss):
        return _back(cid, "other")
    if error or not code:
        return _back(cid, "refused")
    try:
        tokens = await oauth.exchange(
            request.app.state.http,
            service,
            begun["client"],
            store.address_check(settings),
            code=code,
            redirect=begun["redirect"],
            verifier=begun["verifier"],
        )
    except (oauth.OAuthError, UnsafeUrl):
        return _back(cid, "refused")
    await store.keep_tokens(session, settings.secrets, user.org_id, user.id, cid, tokens, begun["scope"])
    await write_audit(
        session, user.org_id, user.id, user.name, "Signed in to MCP server", "connection", cid,
        {"name": begun["name"], "scope": tokens.scope or begun["scope"]},
    )  # fmt: skip
    await session.commit()
    return _back(cid)


@router.delete("/connections/{connection_id}/oauth", operation_id="endMcpSignIn")
async def end_sign_in(connection_id: str, request: Request, user: CurrentUser, session: Session) -> dict:
    """Forgets your own sign-in to this server, and tells its sign-in service."""
    conn = await _server_of(session, user, connection_id)
    gone = await store.sign_out(
        session, request.app.state.http, request.app.state.settings, user.org_id, user.id, conn["id"]
    )
    if gone:
        await write_audit(
            session, user.org_id, user.id, user.name, "Signed out of MCP server", "connection", conn["id"],
            {"name": conn["name"]},
        )  # fmt: skip
        await session.commit()
    return {"ok": True}


@router.get("/oauth/client.json", operation_id="oauthClientMetadata")
async def client_metadata(request: Request) -> dict:
    """Who this installation is, for sign-in services that read it from here (Client ID Metadata
    Documents). Public, and says nothing but its name and address."""
    if not request.app.state.settings.app_url:
        raise HTTPException(status_code=404, detail="Not found")
    return oauth.client_metadata(request.app.state.settings.app_url)
