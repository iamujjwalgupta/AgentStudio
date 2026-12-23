"""Signing in through a workspace's identity provider: where the browser is sent, and where it
comes back to. No password is involved, and nothing here says whether an address has an account.

What a sign-in began with is kept in the browser that began it, sealed, for ten minutes: the
answer is taken only from that browser, and only for that sign-in. Refusals are codes; the
sign-in page has the words.
"""

import json
import re
import secrets
import time
from typing import Any
from urllib.parse import urlencode

import structlog
from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.exc import IntegrityError

from app.api.deps import Session, signed_in
from app.api.signing import give, open_session
from app.integrations import oidc
from app.integrations.oauth import OAuthError, new_verifier
from app.repositories import workspace_identity as identity
from app.repositories.identity import user_by_id, write_audit
from app.repositories.platform import controls
from app.repositories.workspace import set_active_org
from app.security.crypto import decrypt, encrypt
from app.security.ssrf import UnsafeUrl

log = structlog.get_logger(__name__)
router = APIRouter(tags=["auth"])

COOKIE = "as_sso"
PATH = "/api/auth/sso"
SECONDS = 600
_NEXT = re.compile(r"/(?![/\\])[^\\\s]{0,500}")


def redirect_address(request: Request) -> str:
    """Where the provider sends people back: this installation's own address, never one a request
    claims for it."""
    settings = request.app.state.settings
    return f"{(settings.app_url or 'http://localhost:5190').rstrip('/')}{PATH}/callback"


def _to_login(code: str, name: str | None = None) -> RedirectResponse:
    query = urlencode({"sso_error": code, **({"sso": name} if name else {})})
    r = RedirectResponse(f"/login?{query}", status_code=303, headers={"referrer-policy": "no-referrer"})
    _forget(r)
    return r


def _forget(r: RedirectResponse) -> None:
    r.set_cookie(COOKIE, "", max_age=0, path=PATH, httponly=True, samesite="lax")


@router.get("/auth/sso/start", operation_id="startSso", response_class=RedirectResponse)
async def start(request: Request, session: Session, name: str = "", next: str = "") -> RedirectResponse:
    """?name=<the workspace's sign-in name>: sends the browser to its identity provider."""
    settings = request.app.state.settings
    i = await identity.by_name(session, name)
    if i is None or not settings.sso_enabled:
        return _to_login("unknown")
    check = oidc.address_check(settings.sso_allow_private_urls)
    try:
        provider = await oidc.discover(request.app.state.http, i["issuer"], check)
    except (OAuthError, UnsafeUrl) as e:
        log.warning("sso.provider_not_usable", org=i["org_id"], why=str(e))
        return _to_login("provider", i["sign_in_name"])
    state, nonce, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(32), new_verifier()
    begun = {
        "org": i["org_id"],
        "issuer": provider.issuer,
        "state": state,
        "nonce": nonce,
        "verifier": verifier,
        "next": next if _NEXT.fullmatch(next) else "",
        "until": int(time.time()) + SECONDS,
    }
    r = RedirectResponse(
        oidc.authorize_address(
            provider, i["client_id"], redirect=redirect_address(request), state=state, nonce=nonce, verifier=verifier
        ),
        status_code=303,
        headers={"cache-control": "no-store"},
    )
    r.set_cookie(
        COOKIE, encrypt(json.dumps(begun), settings.secrets), max_age=SECONDS, path=PATH, httponly=True,
        samesite="lax", secure=settings.env in ("staging", "production"),
    )  # fmt: skip
    return r


def _begun(request: Request, state: str) -> dict[str, Any] | None:
    """The sign-in this browser began, when `state` is its own and it is not too late."""
    try:
        d = json.loads(decrypt(request.cookies.get(COOKIE) or "", request.app.state.settings.secrets))
    except Exception:  # noqa: BLE001 - not one of ours, or changed on the way
        return None
    if not isinstance(d, dict) or not state or not secrets.compare_digest(str(d.get("state")), state):
        return None
    return d if d.get("until", 0) >= time.time() else None


@router.get("/auth/sso/callback", operation_id="finishSso", response_class=RedirectResponse)
async def callback(
    request: Request,
    session: Session,
    state: str = "",
    code: str = "",
    iss: str | None = None,
    error: str | None = None,
) -> RedirectResponse:
    """Where the provider sends the browser back."""
    settings = request.app.state.settings
    begun = _begun(request, state)
    if begun is None:
        return _to_login("lost")
    i = await identity.of_workspace(session, begun["org"])
    if not i["enabled"] or not settings.sso_enabled:
        return _to_login("unknown")
    name = i["sign_in_name"]
    if error or not code or (iss is not None and iss != begun["issuer"]):
        return _to_login("refused", name)
    check = oidc.address_check(settings.sso_allow_private_urls)
    try:
        provider = await oidc.discover(request.app.state.http, i["issuer"], check)
        if provider.issuer != begun["issuer"]:
            return _to_login("lost", name)
        secret = decrypt(i["client_secret_enc"], settings.secrets) if i["client_secret_enc"] else ""
        person = await oidc.finish(
            request.app.state.http,
            provider,
            oidc.client_of(provider, i["client_id"], secret),
            check,
            code=code,
            redirect=redirect_address(request),
            verifier=begun["verifier"],
            nonce=begun["nonce"],
            groups_claim=i["groups_claim"],
            want_groups=any((i["role_groups"] or {}).values()),
        )
    except (OAuthError, UnsafeUrl) as e:
        log.warning("sso.not_completed", org=i["org_id"], why=str(e))
        return _to_login("failed", name)

    org_id = i["org_id"]
    if (await controls(session, org_id)).suspended:
        return _to_login("suspended", name)
    before = await signed_in(request, session)
    mine = before[0].id if before and before[1].everywhere else None
    # The issuer the provider gives for itself is the one identities are kept under.
    try:
        user_id = await identity.person_for(session, {**i, "issuer": provider.issuer}, person, mine)
    except identity.SsoRefused as e:
        await session.rollback()
        await write_audit(
            session, org_id, None, "Single sign-on", "Refused a single sign-on", "user", None,
            {"email": person.email, "why": e.code},
        )  # fmt: skip
        await session.commit()
        return _to_login(e.code, name)
    except IntegrityError:  # the same person's first sign-in, twice at once
        await session.rollback()
        return _to_login("lost", name)
    user = await user_by_id(session, user_id)
    assert user is not None
    await set_active_org(session, user_id, org_id)
    signed = await open_session(request, session, user_id, method="sso", org_id=org_id)
    await write_audit(session, org_id, user_id, user.name, "Signed in", "user", user_id, {"through": "single sign-on"})
    await session.commit()
    r = RedirectResponse(begun["next"] or "/agents", status_code=303, headers={"referrer-policy": "no-referrer"})
    _forget(r)
    give(r, request, user_id, signed)
    return r
