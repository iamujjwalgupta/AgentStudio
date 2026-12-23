"""What a workspace's owner decides about signing in to it: its identity provider, the directory
that adds and removes people, and whether the platform's administrators may read its runs. Only
the owner: whoever sets these decides who can be anyone here.

And, for everyone, their own sign-ins (GET /api/account/sessions), to look at and to end.
"""

import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.api.deps import CurrentUser, Session
from app.api.scim import base_of
from app.api.sso import redirect_address
from app.domain.platform_policy import InvalidPolicy
from app.integrations import oidc
from app.integrations.oauth import OAuthError
from app.repositories import scim, sessions, support
from app.repositories import workspace_identity as store
from app.repositories.identity import write_audit
from app.schemas.identity import Me
from app.security.ssrf import UnsafeUrl

router = APIRouter(tags=["identity"])

OWNER_ONLY = "Only the workspace owner can see or change how people sign in."


def _owner(user: Me) -> dict[str, Any]:
    if not user.is_owner:
        raise HTTPException(status_code=403, detail=OWNER_ONLY)
    return {"id": user.id, "name": user.name}


def _uuid(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise HTTPException(status_code=404, detail="Not found") from None


async def _all(request: Request, session: Session, user: Me) -> dict[str, Any]:
    settings = request.app.state.settings
    i = await store.of_workspace(session, user.org_id)
    app_url = (settings.app_url or "http://localhost:5190").rstrip("/")
    return {
        "available": settings.sso_enabled,
        "settings": store.shown(i),
        "redirect": redirect_address(request),
        "signInLink": f"{app_url}/login?sso={i['sign_in_name']}" if i["enabled"] else None,
        "linked": await store.linked(session, user.org_id, i["issuer"]),
        "directory": {"address": base_of(request), "tokens": await scim.tokens(session, user.org_id)},
    }


@router.get("/workspace/identity", operation_id="workspaceIdentity")
async def get_identity(request: Request, user: CurrentUser, session: Session) -> dict:
    _owner(user)
    return await _all(request, session, user)


async def _provider(request: Request, issuer: str) -> oidc.Provider:
    settings = request.app.state.settings
    try:
        return await oidc.discover(request.app.state.http, issuer, oidc.address_check(settings.sso_allow_private_urls))
    except (OAuthError, UnsafeUrl) as e:
        raise HTTPException(status_code=400, detail=str(e)) from None


@router.put("/workspace/identity", operation_id="saveWorkspaceIdentity")
async def put_identity(body: dict[str, Any], request: Request, user: CurrentUser, session: Session) -> dict:
    """Only what is sent changes. The provider is looked up before it is switched on. Each change is
    in the audit trail with what it was before (never the client secret)."""
    actor = _owner(user)
    before = await store.of_workspace(session, user.org_id)
    try:
        after = store.changed(before, body, request.app.state.settings.secrets)
        if after["issuer"] and (after["issuer"] != before["issuer"] or (after["enabled"] and not before["enabled"])):
            # As the provider writes it: that is what its tokens are checked against.
            after["issuer"] = (await _provider(request, after["issuer"])).issuer
        was, now = store.shown(before), store.shown(after)
        changes = {k: {"from": was[k], "to": now[k]} for k in now if was[k] != now[k]}
        if body.get("clientSecret"):
            changes["clientSecret"] = {"to": "replaced"}
        if changes:
            await store.save(session, after, user.id)
    except InvalidPolicy as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    if changes:
        await write_audit(
            session, user.org_id, user.id, user.name, "Changed single sign-on settings", "org", user.org_id, changes
        )
        if {"issuer", "clientId"} & changes.keys() or (before["enabled"] and not after["enabled"]):
            # What the former provider let in, it let in under settings that are gone.
            await sessions.end_provider(session, user.org_id, "Single sign-on was changed")
        if {"roleGroups", "defaultRole"} & changes.keys():
            await scim.sync_roles(session, user.org_id, None, actor["name"])
    await session.commit()
    return await _all(request, session, user)


@router.post("/workspace/identity/check", operation_id="checkIdentityProvider")
async def check_provider(body: dict[str, Any], request: Request, user: CurrentUser) -> dict:
    """{issuer}: whether an identity provider answers there."""
    _owner(user)
    issuer = body.get("issuer")
    if not isinstance(issuer, str) or not issuer.strip():
        raise HTTPException(status_code=400, detail="Enter the issuer's web address.")
    return {"ok": True, "issuer": (await _provider(request, issuer.strip())).issuer}


@router.delete("/workspace/identity/links/{link_id}", operation_id="unlinkIdentity")
async def unlink(link_id: str, user: CurrentUser, session: Session) -> dict:
    if not await store.unlink(session, user.org_id, _uuid(link_id), _owner(user)):
        raise HTTPException(status_code=404, detail="Not found")
    await session.commit()
    return {"ok": True}


class TokenIn(BaseModel):
    name: str = ""


@router.post("/workspace/scim-tokens", operation_id="createScimToken")
async def make_token(body: TokenIn, user: CurrentUser, session: Session) -> dict:
    """A token for the directory: {token} is in this answer and never again."""
    actor = _owner(user)
    name = body.name.strip()[:80]
    if not name:
        raise HTTPException(status_code=400, detail="Give the token a name, such as the directory it is for.")
    if len(await scim.tokens(session, user.org_id)) >= 10:
        raise HTTPException(status_code=400, detail="Revoke a token you no longer use first.")
    made = await scim.make_token(session, user.org_id, name, actor)
    await session.commit()
    return made


@router.delete("/workspace/scim-tokens/{token_id}", operation_id="revokeScimToken")
async def revoke_token(token_id: str, user: CurrentUser, session: Session) -> dict:
    if not await scim.revoke_token(session, user.org_id, _uuid(token_id), _owner(user)):
        raise HTTPException(status_code=404, detail="Not found")
    await session.commit()
    return {"ok": True}


# ── leave for the platform's administrators to read runs ───────────────────────


@router.get("/workspace/support-access", operation_id="supportAccess")
async def get_support(user: CurrentUser, session: Session) -> dict:
    """Requests from platform administrators to read this workspace's runs, and what was decided.
    Its admins may see them; its owner decides."""
    if not user.can_manage_members:
        raise HTTPException(status_code=403, detail="Only the workspace owner and admins can see this.")
    return {"requests": await support.of_workspace(session, user.org_id), "canDecide": user.is_owner}


class SupportIn(BaseModel):
    action: str = ""
    hours: int = 24


@router.post("/workspace/support-access/{request_id}", operation_id="decideSupportAccess")
async def decide_support(request_id: str, body: SupportIn, user: CurrentUser, session: Session) -> dict:
    """{action: approve, hours} | {action: decline} | {action: end}"""
    actor = _owner(user)
    if body.action not in ("approve", "decline", "end"):
        raise HTTPException(status_code=400, detail="Choose approve, decline or end.")
    if body.action == "approve" and body.hours not in support.HOURS:
        raise HTTPException(status_code=400, detail="Choose how long: 1 hour, 1 day or 7 days.")
    if not await support.decide(
        session, (user.org_id, user.org_name), _uuid(request_id), body.action, body.hours, actor
    ):
        raise HTTPException(status_code=409, detail="That request has already been decided.")
    await session.commit()
    return {"requests": await support.of_workspace(session, user.org_id), "canDecide": True}


# ── a person's own sign-ins ────────────────────────────────────────────────────


@router.get("/account/sessions", operation_id="mySessions")
async def my_sessions(request: Request, user: CurrentUser, session: Session) -> dict:
    """Where you are signed in. Not everywhere, when you came through one workspace's provider: it
    shows this sign-in only."""
    mine = await sessions.mine(session, user.id, request.state.signed.id)
    return {"sessions": [s for s in mine if s["current"] or not user.limited]}


@router.delete("/account/sessions/{session_id}", operation_id="endSession")
async def end_session(session_id: str, request: Request, user: CurrentUser, session: Session) -> dict:
    sid = _uuid(session_id)
    if user.limited and sid != request.state.signed.id:
        raise HTTPException(status_code=404, detail="Not found")
    if not await sessions.end_one(session, user.id, sid, "Ended by the person"):
        raise HTTPException(status_code=404, detail="Not found")
    await write_audit(session, user.org_id, user.id, user.name, "Ended a sign-in", "user", user.id)
    await session.commit()
    return {"ok": True}


@router.post("/account/sessions/end-others", operation_id="endOtherSessions")
async def end_others(request: Request, user: CurrentUser, session: Session) -> dict:
    """Signs you out everywhere but here."""
    if user.limited:
        raise HTTPException(status_code=403, detail="Sign in with your password to sign out everywhere else.")
    n = await sessions.end_all(session, user.id, "Signed out everywhere else", but=request.state.signed.id)
    await write_audit(
        session, user.org_id, user.id, user.name, "Signed out everywhere else", "user", user.id, {"sessions": n}
    )
    await session.commit()
    return {"ok": True, "ended": n}
