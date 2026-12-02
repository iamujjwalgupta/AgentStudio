"""The session cookie, compatible with the Next.js app (src/lib/auth.ts).

Same cookie name, same token: an HS256 JWT holding only the user id (`sub`), with
`iat` and a 7-day `exp`, signed with the UTF-8 bytes of AUTH_SECRET. With the same
AUTH_SECRET, a person signed in to either app is signed in to both.
"""

import time

import jwt
from fastapi import Response

from app.core.config import Settings

COOKIE = "as_session"
MAX_AGE = 60 * 60 * 24 * 7  # 7 days, as in the Next.js app


def issue_token(user_id: str, secret: str, now: int | None = None) -> str:
    iat = int(now if now is not None else time.time())
    return jwt.encode({"sub": user_id, "iat": iat, "exp": iat + MAX_AGE}, secret.encode(), algorithm="HS256")


def read_token(token: str, secret: str) -> str | None:
    """The user id in a valid, unexpired token; None for anything else."""
    try:
        payload = jwt.decode(token, secret.encode(), algorithms=["HS256"], options={"require": ["sub", "exp"]})
    except jwt.PyJWTError:
        return None
    sub = payload.get("sub")
    return str(sub) if sub else None


def set_session_cookie(response: Response, user_id: str, settings: Settings) -> None:
    response.set_cookie(
        COOKIE,
        issue_token(user_id, settings.auth_secret.get_secret_value()),
        max_age=MAX_AGE,
        path="/",
        httponly=True,
        samesite="lax",
        secure=settings.env in ("staging", "production"),
    )


def clear_session_cookie(response: Response) -> None:
    response.set_cookie(COOKIE, "", max_age=0, path="/", httponly=True, samesite="lax")
