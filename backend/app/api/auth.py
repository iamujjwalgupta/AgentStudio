"""Sign in, sign out, and who is signed in.

Sign-in sets the same cookie the Next.js app sets, so with a shared database and
AUTH_SECRET a person signed in here is signed in there too, and the other way round.
Registration, including signing up through an invitation link, stays in the Next.js
app for now (invitations themselves are in app/api/members.py).
"""

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

from app.api.deps import CurrentUser, Session
from app.repositories.identity import memberships_of, user_by_email, write_audit
from app.schemas.identity import LoginIn, Me, Ok
from app.security.passwords import verify_password
from app.security.sessions import clear_session_cookie, set_session_cookie

router = APIRouter(tags=["auth"])


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    return forwarded.split(",")[0].strip() or (request.client.host if request.client else "local")


@router.post("/auth/login", operation_id="login", response_model=Ok)
async def login(body: LoginIn, request: Request, response: Response, session: Session) -> Ok:
    email = body.email.strip().lower()
    limiter = request.app.state.login_limiter
    key = f"{_client_ip(request)}:{email}"
    wait = limiter.retry_after(key)
    if wait:
        raise HTTPException(status_code=429, detail=f"Too many failed attempts. Please try again in {wait} seconds.")

    user = await user_by_email(session, email)
    if not user or not verify_password(body.password, user.password_hash):
        limiter.failed(key)
        raise HTTPException(status_code=401, detail="That email and password do not match.")

    memberships = await memberships_of(session, user.id)
    if not memberships:
        # Correct password, but removed from every workspace: say so rather than
        # signing them in to nothing.
        raise HTTPException(
            status_code=403,
            detail="This account isn't a member of any workspace. Ask a workspace admin to invite you again.",
        )

    limiter.succeeded(key)
    set_session_cookie(response, user.id, request.app.state.settings)
    # Recorded in a workspace they belong to (the one they are viewing).
    org_id = next((m.org_id for m in memberships if m.org_id == user.active_org_id), memberships[0].org_id)
    await write_audit(session, org_id, user.id, user.name, "Signed in", "user", user.id)
    await session.commit()
    return Ok()


@router.post("/auth/logout", operation_id="logout", response_model=Ok)
async def logout(response: Response) -> Ok:
    clear_session_cookie(response)
    return Ok()


class LegacyAuthIn(BaseModel):
    action: str = "login"
    email: str | None = None
    password: str | None = None


@router.post("/auth", operation_id="authLegacy", response_model=Ok, include_in_schema=False)
async def auth_legacy(body: LegacyAuthIn, request: Request, response: Response, session: Session) -> Ok:
    """The Next.js app's request shape, {"action": "login" | "logout", ...}, so its sign-in
    page can be pointed here unchanged when the route moves across."""
    if body.action == "logout":
        return await logout(response)
    if body.action != "login":
        raise HTTPException(status_code=501, detail="Creating an account is still handled by the current app.")
    if not body.email or not body.password:
        raise HTTPException(status_code=400, detail="Enter an email address and a password.")
    return await login(LoginIn(email=body.email, password=body.password), request, response, session)


@router.get("/me", operation_id="me", response_model=Me)
async def me(user: CurrentUser) -> Me:
    """The signed-in person, their workspaces, and what they may do in the one they are viewing."""
    return user
