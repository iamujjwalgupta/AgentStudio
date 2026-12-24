"""Signing up, signing in (joining a workspace through an invitation link on the way),
signing out, and who is signed in. A port of src/app/api/auth/route.ts.

Sign-in sets the same cookie the Next.js app sets, so with a shared database and
AUTH_SECRET a person signed in here is signed in there too, and the other way round.

POST /api/auth keeps the Next.js request shape ({"action": "login" | "register" |
"logout", ...}) and its answers ({"error": ...} on refusal), so the sign-in page works
against either app; /api/auth/login and /api/auth/register are the same, by name.
"""

from typing import Any

import structlog
from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import text

from app.api.deps import CurrentUser, Session
from app.api.signing import give, open_session
from app.domain.security_policy import NEW_WORKSPACE
from app.export.js import text as js_text
from app.repositories import sessions
from app.repositories.identity import memberships_of, user_by_email, write_audit
from app.repositories.members import ENDED, access_ended, decide_invitation, take_ownership
from app.repositories.platform import policy as platform_policy
from app.repositories.security_policy import save_policy
from app.repositories.workspace_time import for_new_workspace
from app.schemas.identity import Me, Ok
from app.security.limits import client_ip
from app.security.passwords import NO_ACCOUNT_HASH, hash_password, verify_password
from app.security.sessions import COOKIE, clear_session_cookie, read_session

log = structlog.get_logger(__name__)
router = APIRouter(tags=["auth"])

NEED_BOTH = "Enter an email address and a password."
OFF = "This account has been switched off by the platform administrator."
_PENDING = """select i.id::text as id, i.org_id::text as org_id, i.email, i.role, i.invited_by_name, i.as_owner,
                     o.name as org_name
                from invitations i join orgs o on o.id = i.org_id
               where i.token = :t and i.status = 'pending' and i.expires_at > now()"""


def _len16(s: str) -> int:
    """s.length, in UTF-16 code units as JavaScript counts."""
    return len(s.encode("utf-16-le", "surrogatepass")) // 2


def _str(v: Any) -> str:
    """String(v) for what a form sends; "" for nothing."""
    return "" if v is None else js_text(v)


class AuthIn(BaseModel):
    """Sign-in and sign-up both, as the Next.js route takes them."""

    action: str = "login"
    email: Any = None
    password: Any = None
    name: Any = None
    org: Any = None
    invite: Any = None
    # The browser's own, for a workspace started here.
    timezone: Any = None


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


async def _sign_in(body: AuthIn, request: Request, session: Any) -> JSONResponse:
    """Signs in; an invitation token for this address joins that workspace on the way.
    A spent or mismatched token doesn't block signing in; any invitation still waiting
    for this address shows in the app's banner."""
    if not body.email or not body.password:
        return _error(400, NEED_BOTH)
    email = _str(body.email).strip().lower()
    limiter = request.app.state.login_limiter
    ip = client_ip(request, request.app.state.settings.trusted_proxy_hops)
    wait = await limiter.attempt(ip, email)
    if wait:
        return _error(429, f"Too many failed attempts. Please try again in {wait} seconds.")

    user = await user_by_email(session, email)
    # An address with no account takes as long to refuse as one with the wrong password.
    if not verify_password(_str(body.password), user.password_hash if user else NO_ACCOUNT_HASH) or not user:
        return _error(401, "That email and password do not match.")
    await limiter.succeeded(ip, email)
    if user.disabled_at is not None:
        return _error(403, OFF)

    token = _str(body.invite) if body.invite else None
    invited = (
        (await session.execute(text(_PENDING + " and lower(i.email) = lower(:e)"), {"t": token, "e": email}))
        .mappings()
        .first()
        if token
        else None
    )
    memberships = await memberships_of(session, user.id)
    if not memberships and not invited:
        # Correct password, but removed from every workspace: say so rather than
        # signing them in to nothing. An invitation brings them back in.
        return _error(403, "This account isn't a member of any workspace. Ask a workspace admin to invite you again.")

    # Recorded in a workspace they belong to (the one they are viewing), or the one
    # they are joining.
    org_id = (
        next((m.org_id for m in memberships if m.org_id == user.active_org_id), memberships[0].org_id)
        if memberships
        else invited["org_id"]  # type: ignore[index]
    )
    await write_audit(session, org_id, user.id, user.name, "Signed in", "user", user.id)
    out: dict[str, Any] = {"ok": True}
    if invited:
        joined = await decide_invitation(
            session,
            user_id=user.id,
            user_name=user.name,
            email=email,
            invitation_id=None,
            token=token,
            action="accept",
        )
        out["joined"] = joined["orgName"]
    signed = await open_session(request, session, user.id, method="password")
    await session.commit()
    resp = JSONResponse(out)
    give(resp, request, user.id, signed)
    return resp


async def _register(body: AuthIn, request: Request, session: Any) -> JSONResponse:
    """Creates an account: with an invitation, joining that workspace with its role;
    without, starting a workspace of one's own as its owner and admin."""
    if not body.email or not body.password:
        return _error(400, NEED_BOTH)
    addr = _str(body.email).strip().lower()
    password = _str(body.password)
    name = _str(body.name) if body.name else ""
    invite = _str(body.invite) if body.invite else ""

    existing = (await session.execute(text("select id from users where email = :e"), {"e": addr})).first()
    if existing:
        return _error(
            409,
            "That email already has an account. Sign in to join."
            if invite
            else "That email already has an account. Sign in instead. "
            "Workspace admins can add another workspace from the workspace menu.",
        )
    if _len16(password) < 8:
        return _error(400, "Use a password of at least 8 characters.")

    # An invitation means joining an existing workspace rather than starting one.
    inv = (await session.execute(text(_PENDING), {"t": invite})).mappings().first() if invite else None
    if invite and not inv:
        return _error(400, "That invitation is no longer valid. Ask for a new one.")
    if inv and inv["email"].lower() != addr:
        return _error(400, f"That invitation was sent to {inv['email']}. Sign up with that address.")
    if inv and await access_ended(session, inv["org_id"], email=addr):
        return _error(403, ENDED)
    if not inv:
        closed = (await platform_policy(session)).may_sign_up(addr)
        if closed:
            return _error(403, closed)

    role = inv["role"] if inv else "admin"
    timezone = "" if inv else await for_new_workspace(session, body.timezone)
    try:
        if inv:
            org_id = inv["org_id"]
        else:
            workspace = _str(body.org) if body.org else f"{name or addr}'s workspace"
            org_id = (
                await session.execute(
                    text("insert into orgs (name, timezone) values (:n, :tz) returning id::text"),
                    {"n": workspace, "tz": timezone},
                )
            ).scalar_one()
            await save_policy(session, org_id, None, NEW_WORKSPACE)
        user_id = (
            await session.execute(
                text(
                    """insert into users (org_id, active_org_id, email, name, password_hash, role)
                       values (cast(:o as uuid), cast(:o as uuid), :e, :n, :h, :r) returning id::text"""
                ),
                {"o": org_id, "e": addr, "n": name or addr.split("@")[0], "h": hash_password(password), "r": role},
            )
        ).scalar_one()
        await session.execute(
            text("insert into memberships (user_id, org_id, role) values (cast(:u as uuid), cast(:o as uuid), :r)"),
            {"u": user_id, "o": org_id, "r": role},
        )
        if inv:
            await session.execute(
                text(
                    """update invitations set status = 'accepted', accepted_at = now(), accepted_by = cast(:u as uuid)
                        where id = cast(:i as uuid)"""
                ),
                {"u": user_id, "i": inv["id"]},
            )
            if inv["as_owner"]:
                await take_ownership(session, org_id, user_id)
        else:
            await session.execute(
                text("update orgs set owner_id = cast(:u as uuid) where id = cast(:o as uuid)"),
                {"u": user_id, "o": org_id},
            )
        await session.commit()
    except Exception as e:  # noqa: BLE001 - nothing half-made is kept
        await session.rollback()
        log.error("auth.registration_failed", error=str(e))
        return _error(500, "Could not complete registration. Please try again.")

    await write_audit(
        session,
        org_id,
        user_id,
        name or addr,
        "Joined workspace" if inv else "Created workspace",
        "user" if inv else "org",
        user_id if inv else org_id,
        {"role": role, **({"invitedBy": inv["invited_by_name"]} if inv else {"timezone": timezone})},
    )
    signed = await open_session(request, session, user_id, method="password")
    await session.commit()
    resp = JSONResponse({"ok": True, **({"joined": inv["org_name"]} if inv else {})})
    give(resp, request, user_id, signed)
    return resp


@router.post("/auth/login", operation_id="login", response_model=None)
async def login(body: AuthIn, request: Request, session: Session) -> JSONResponse:
    """Signs in. {"invite": token} also joins the workspace it is for: {"joined": name}."""
    return await _sign_in(body, request, session)


@router.post("/auth/register", operation_id="register", response_model=None)
async def register(body: AuthIn, request: Request, session: Session) -> JSONResponse:
    """Creates an account and signs in: {"name", "org"} start a workspace; {"invite": token}
    joins the one it is for instead ({"joined": name})."""
    return await _register(body, request, session)


@router.post("/auth/logout", operation_id="logout", response_model=Ok)
async def logout(request: Request, response: Response, session: Session) -> Ok:
    """Ends the session itself, not only this browser's cookie: a copy of it is no use to anyone."""
    token = read_session(request.cookies.get(COOKIE) or "", request.app.state.settings.auth_secret.get_secret_value())
    if token:
        await sessions.end(session, token, "Signed out")
        await session.commit()
    clear_session_cookie(response)
    return Ok()


@router.post("/auth", operation_id="authLegacy", response_model=None, include_in_schema=False)
async def auth_legacy(body: AuthIn, request: Request, response: Response, session: Session) -> Any:
    """The Next.js app's request shape: {"action": "login" | "register" | "logout", ...}."""
    if body.action == "logout":
        return await logout(request, response, session)
    if body.action == "register":
        return await _register(body, request, session)
    return await _sign_in(body, request, session)


@router.get("/auth", operation_id="invitationLookup", response_model=None)
async def lookup(request: Request, session: Session) -> dict:
    """?invite=<token>: who an invitation is from, so the sign-in page can say which
    workspace you are joining, and whether the invited address already has an account
    (then the page asks them to sign in rather than sign up). Holding the token is what
    proves you were invited; an unknown or spent token says only that it is not valid.
    Without a token: the database health check."""
    token = request.query_params.get("invite")
    if token:
        inv = (await session.execute(text(_PENDING), {"t": token})).mappings().first()
        if not inv:
            return {"valid": False}
        account = (
            await session.execute(text("select 1 from users where lower(email) = lower(:e)"), {"e": inv["email"]})
        ).first()
        return {
            "valid": True,
            "email": inv["email"],
            "org": inv["org_name"],
            "invitedBy": inv["invited_by_name"],
            "hasAccount": bool(account),
        }
    rows = (await session.execute(text("select 1 as ok"))).all()
    return {"db": len(rows) == 1}


@router.get("/auth/options", operation_id="signInOptions")
async def options(session: Session) -> dict:
    """What the sign-in page offers: whether an account can be made without an invitation."""
    p = await platform_policy(session)
    return {"signUps": p.sign_ups, "signUpDomains": list(p.sign_up_domains) if p.sign_ups == "domains" else []}


@router.get("/me", operation_id="me", response_model=Me, response_model_exclude_none=True)
async def me(user: CurrentUser) -> Me:
    """The signed-in person, their workspaces, and what they may do in the one they are viewing."""
    return user
