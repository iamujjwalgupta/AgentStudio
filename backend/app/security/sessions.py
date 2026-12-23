"""The session cookie, compatible with the Next.js app (src/lib/auth.ts).

Same cookie name, same token: an HS256 JWT holding the user id (`sub`), with `iat` and a 7-day
`exp`, signed with the UTF-8 bytes of AUTH_SECRET. With the same AUTH_SECRET, a person signed in
to either app is signed in to both.

A token made here also names its session (`sid`), a row in auth_sessions that can be ended
(app/repositories/sessions.py). One made by the Next.js app names none; its session is found by a
digest of the token itself, so it can be ended here as well.

A sign-in through one workspace's identity provider opens that workspace only, which the Next.js
app knows nothing about: such a token is signed with a key of its own, so that app refuses it
rather than opening everything.
"""

import hashlib
import hmac
import time
import uuid
from dataclasses import dataclass

import jwt
from fastapi import Response

from app.core.config import Settings

COOKIE = "as_session"
MAX_AGE = 60 * 60 * 24 * 7  # 7 days, as in the Next.js app
_UNNAMED = uuid.UUID("6f1f0b0e-6e0b-4d5c-9a51-3f0d6a7f4c19")


@dataclass(frozen=True)
class Token:
    user_id: str
    # The session it names, or the id a token that names none is known by.
    session_id: str
    named: bool
    # Signed so that only this app takes it: good for the session's own workspaces alone.
    limited: bool
    issued_at: float


def _limited_key(secret: str) -> bytes:
    return hmac.new(secret.encode(), b"agent-studio limited session v1", hashlib.sha256).digest()


def issue_token(
    user_id: str, secret: str, now: int | None = None, *, session_id: str | None = None, limited: bool = False
) -> str:
    iat = int(now if now is not None else time.time())
    claims = {"sub": user_id, "iat": iat, "exp": iat + MAX_AGE, **({"sid": session_id} if session_id else {})}
    return jwt.encode(claims, _limited_key(secret) if limited else secret.encode(), algorithm="HS256")


def _claims(token: str, key: bytes) -> dict | None:
    try:
        claims: dict = jwt.decode(token, key, algorithms=["HS256"], options={"require": ["sub", "exp"]})
    except jwt.PyJWTError:
        return None
    return claims if claims.get("sub") else None


def read_token(token: str, secret: str) -> str | None:
    """The user id in a valid, unexpired token of either app; None for anything else."""
    claims = _claims(token, secret.encode())
    return str(claims["sub"]) if claims else None


def read_session(token: str, secret: str) -> Token | None:
    """Everything a valid, unexpired token says; None for anything else. Whether its session has
    been ended is for the database (app/repositories/sessions.py)."""
    claims, limited = _claims(token, secret.encode()), False
    if claims is None:
        claims, limited = _claims(token, _limited_key(secret)), True
    if claims is None:
        return None
    sid = claims.get("sid")
    try:
        user_id = str(uuid.UUID(str(claims["sub"])))
        session_id = str(uuid.UUID(str(sid))) if sid else str(uuid.uuid5(_UNNAMED, token))
    except ValueError:
        return None
    if limited and not sid:
        return None
    issued = claims.get("iat")
    return Token(user_id, session_id, bool(sid), limited, float(issued) if isinstance(issued, (int, float)) else 0.0)


def set_session_cookie(
    response: Response, user_id: str, settings: Settings, *, session_id: str | None = None, limited: bool = False
) -> None:
    response.set_cookie(
        COOKIE,
        issue_token(user_id, settings.auth_secret.get_secret_value(), session_id=session_id, limited=limited),
        max_age=MAX_AGE,
        path="/",
        httponly=True,
        samesite="lax",
        secure=settings.env in ("staging", "production"),
    )


def clear_session_cookie(response: Response) -> None:
    response.set_cookie(COOKIE, "", max_age=0, path="/", httponly=True, samesite="lax")
