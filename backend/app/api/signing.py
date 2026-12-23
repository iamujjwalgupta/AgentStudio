"""Opening a session for someone who has just proved who they are (with their password, or through
a workspace's identity provider)."""

from fastapi import Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import signed_in
from app.repositories import sessions
from app.security.limits import client_ip
from app.security.sessions import COOKIE, read_session, set_session_cookie


async def open_session(
    request: Request, session: AsyncSession, user_id: str, *, method: str, org_id: str | None = None
) -> sessions.SignIn:
    """A new session, in the caller's transaction; the one this browser had ends. Someone signed in
    with their password who now comes through a workspace's provider keeps both, for no longer
    than the first would have lasted."""
    settings = request.app.state.settings
    before = await signed_in(request, session)
    everywhere, org_ids, until = method == "password", tuple(o for o in (org_id,) if o), None
    if before and before[0].id == user_id and method != "password":
        everywhere, until = before[1].everywhere, before[1].expires_at
        org_ids = tuple(dict.fromkeys((*before[1].org_ids, *org_ids)))
    token = read_session(request.cookies.get(COOKIE) or "", settings.auth_secret.get_secret_value())
    if before and token:
        await sessions.end(session, token, "Signed in again")
    return await sessions.start(
        session,
        user_id,
        method=method,
        ip=client_ip(request, settings.trusted_proxy_hops),
        user_agent=request.headers.get("user-agent") or "",
        everywhere=everywhere,
        org_ids=org_ids,
        until=until,
    )


def give(response: Response, request: Request, user_id: str, signed: sessions.SignIn) -> None:
    """The cookie for a session, once it has been committed."""
    set_session_cookie(
        response, user_id, request.app.state.settings, session_id=signed.id, limited=not signed.everywhere
    )
