"""The platform's administration (/api/platform): who has a workspace here, what holds for all of
them, and who may decide that.

A role of its own, given by another administrator or on the server (python -m app.platform_admin),
never by a workspace. Every request needs three things: a session opened with a password, the
role, and a token given a short while ago for typing that password again. The token is sent as a
header and is in no cookie, so a page shown from this site (app/api/app_proxy.py) cannot act with
an administrator's cookies.
"""

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel

from app.api.deps import AccessBlocked, Session, optional_user, signed_in
from app.domain.platform_policy import InvalidPolicy, Policy, checked, checked_usd
from app.domain.providers import PROVIDER_IDS, PROVIDER_LABEL
from app.domain.schedule import to_iso_string
from app.engine.context import Deps
from app.engine.orchestrator import request_cancel
from app.repositories import platform, sessions, support, workspace_time
from app.repositories import platform_admin as store
from app.repositories.audit import _cell
from app.repositories.platform_admin import PlatformRefused
from app.repositories.platform_health import platform_health
from app.repositories.runs import recovers
from app.security.limits import client_ip
from app.security.passwords import verify_password

router = APIRouter(prefix="/platform", tags=["platform"])

HEADER = "x-platform-token"
NOT_ADMIN = "Only platform administrators can do this."
CLOSED = "Confirm your password to open the platform's administration."


class PlatformClosed(Exception):
    """An administrator, whose password check is missing or too long ago."""


async def _administrator(request: Request, session: Session) -> tuple[Any, sessions.SignIn]:
    found = await signed_in(request, session)
    if found is None:
        raise HTTPException(status_code=401, detail="Sign in to continue.")
    user, signed = found
    if not signed.everywhere or not await platform.is_platform_admin(session, user.id):
        raise HTTPException(status_code=403, detail=NOT_ADMIN)
    return user, signed


async def _admin(request: Request, session: Session) -> dict[str, Any]:
    user, signed = await _administrator(request, session)
    if not sessions.platform_open(signed, request.headers.get(HEADER) or ""):
        raise PlatformClosed
    return {"id": user.id, "name": user.name}


Admin = Annotated[dict[str, Any], Depends(_admin)]


def closed(request: Request, e: Exception) -> JSONResponse:
    return JSONResponse({"detail": CLOSED, "code": "platform_closed"}, status_code=403)


def refused(request: Request, e: Exception) -> JSONResponse:
    assert isinstance(e, PlatformRefused)
    return JSONResponse({"detail": e.message}, status_code=e.status)


def _csv(v: Any) -> str:
    """A CSV cell. Workspaces choose their own names: one that a spreadsheet would take for a
    formula is shown to it as text."""
    s = _cell(v)
    return _cell(f"'{v}") if s.lstrip('"')[:1] in ("=", "+", "-", "@", "\t", "\r") else s


def _uuid(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise HTTPException(status_code=404, detail="Not found") from None


# ── opening it ─────────────────────────────────────────────────────────────────


@router.get("/me", operation_id="platformMe")
async def me(request: Request, session: Session) -> dict:
    """Whether you administer the platform. Answers even when no workspace of yours can be opened."""
    user, _ = await _administrator(request, session)
    try:
        workspace = await optional_user(request, session)
    except AccessBlocked:
        workspace = None
    return {"id": user.id, "name": user.name, "email": user.email, "hasWorkspace": workspace is not None}


class EnterIn(BaseModel):
    password: str = ""


@router.post("/enter", operation_id="enterPlatform")
async def enter(body: EnterIn, request: Request, session: Session) -> dict:
    """{password}: {token, until}, to be sent as X-Platform-Token. Wrong passwords count as failed
    sign-ins do."""
    user, signed = await _administrator(request, session)
    limiter = request.app.state.login_limiter
    ip = client_ip(request, request.app.state.settings.trusted_proxy_hops)
    wait = await limiter.attempt(ip, user.email)
    if wait:
        raise HTTPException(status_code=429, detail=f"Too many failed attempts. Please try again in {wait} seconds.")
    actor = {"id": user.id, "name": user.name}
    if not verify_password(body.password, user.password_hash):
        await platform.write_platform_audit(
            session, actor, "Failed to confirm their password for the platform pages", "platform"
        )
        await session.commit()
        raise HTTPException(status_code=403, detail="That is not your password.")
    await limiter.succeeded(ip, user.email)
    opened = await sessions.open_platform(session, signed.id)
    if opened is None:
        raise HTTPException(status_code=409, detail="Sign out and in again first, then open the platform pages.")
    token, until = opened
    await platform.write_platform_audit(session, actor, "Opened the platform pages", "platform")
    await session.commit()
    return {"token": token, "until": to_iso_string(until)}


# ── workspaces ─────────────────────────────────────────────────────────────────


@router.get("/workspaces", operation_id="platformWorkspaces")
async def list_workspaces(admin: Admin, session: Session, q: str = "", status: str = "", page: int = 1) -> dict:
    return await store.workspaces(session, await platform.policy(session), q, status, max(1, min(page, 100_000)))


@router.get("/timezones", operation_id="platformTimezones")
async def timezones(admin: Admin, session: Session, mine: str = "") -> dict:
    """{zones, mine}: the zones a workspace may use, and today's name for the browser's own."""
    return {"zones": await workspace_time.zones(session), "mine": await workspace_time.usable(session, mine)}


class WorkspaceIn(BaseModel):
    name: str = ""
    ownerEmail: str = ""
    timezone: str | None = None


@router.post("/workspaces", operation_id="platformCreateWorkspace")
async def create_workspace(body: WorkspaceIn, request: Request, admin: Admin, session: Session) -> dict:
    """{name, ownerEmail, timezone}: {id, link}. `link` is for an owner who has no account yet, to pass on."""
    timezone = await workspace_time.for_new_workspace(session, body.timezone)
    made = await store.create_workspace(session, admin, body.name.strip()[:80], body.ownerEmail, timezone)
    await session.commit()
    app_url = (request.app.state.settings.app_url or "http://localhost:5190").rstrip("/")
    return {"id": made["id"], "link": f"{app_url}/login?invite={made['token']}" if made["token"] else None}


async def _one_workspace(session: Session, admin: dict[str, Any], org_id: str) -> dict[str, Any]:
    shown = await store.workspace(session, await platform.policy(session), org_id)
    requests = await support.of_workspace(session, org_id)
    return {**shown, "support": requests, "mayReadRuns": await support.leave_of(session, org_id, admin["id"])}


@router.get("/workspaces/{org_id}", operation_id="platformWorkspace")
async def get_workspace(org_id: str, admin: Admin, session: Session) -> dict:
    return await _one_workspace(session, admin, _uuid(org_id))


@router.patch("/workspaces/{org_id}", operation_id="platformChangeWorkspace")
async def change_workspace(org_id: str, body: dict[str, Any], admin: Admin, session: Session) -> dict:
    """Any of {name, monthlyUsd (null: the platform's own limit), ownerEmail}."""
    org = await store.named(session, _uuid(org_id))
    if "name" in body:
        org = await store.rename(session, admin, org, str(body["name"] or "").strip()[:80])
    if "monthlyUsd" in body:
        try:
            usd = checked_usd(body["monthlyUsd"])
        except InvalidPolicy as e:
            raise HTTPException(status_code=400, detail=str(e)) from None
        await store.set_limit(session, admin, org, usd)
    if body.get("ownerEmail"):
        await store.set_owner(session, admin, org, str(body["ownerEmail"]))
    await session.commit()
    return await _one_workspace(session, admin, org[0])


class ReasonIn(BaseModel):
    reason: str = ""


@router.post("/workspaces/{org_id}/suspend", operation_id="platformSuspend")
async def suspend(org_id: str, body: ReasonIn, request: Request, admin: Admin, session: Session) -> dict:
    """{reason}, which its people see. Runs being worked on stop at their next step; those waiting for
    a decision stay as they are until the workspace is opened again."""
    org = await store.named(session, _uuid(org_id))
    running = await store.suspend(session, admin, org, body.reason.strip()[:500])
    await session.commit()
    deps = Deps.of(request.app)
    for run_id in running:
        await request_cancel(deps, run_id)
    return await _one_workspace(session, admin, org[0])


@router.post("/workspaces/{org_id}/reactivate", operation_id="platformReactivate")
async def reactivate(org_id: str, admin: Admin, session: Session) -> dict:
    org = await store.named(session, _uuid(org_id))
    await store.reactivate(session, admin, org)
    await session.commit()
    return await _one_workspace(session, admin, org[0])


# ── a workspace's runs, with its owner's leave ─────────────────────────────────


@router.post("/workspaces/{org_id}/support-access", operation_id="platformAskSupport")
async def ask_support(org_id: str, body: ReasonIn, admin: Admin, session: Session) -> dict:
    """{reason}: asks the workspace's owner to let you read its runs."""
    org = await store.named(session, _uuid(org_id))
    reason = body.reason.strip()[:500]
    if not reason:
        raise HTTPException(status_code=400, detail="Say why you need to read this workspace's runs.")
    if not await support.ask(session, org, admin, reason):
        raise HTTPException(status_code=409, detail="You already have a request there.")
    await session.commit()
    return await _one_workspace(session, admin, org[0])


async def _leave(session: Session, admin: dict[str, Any], org_id: str) -> tuple[str, str]:
    org = await store.named(session, org_id)
    if await support.leave_of(session, org_id, admin["id"]) is None:
        raise HTTPException(
            status_code=403, detail="This workspace's runs are private. Ask its owner for leave to read them."
        )
    return org


@router.get("/workspaces/{org_id}/runs", operation_id="platformRuns")
async def list_runs(org_id: str, admin: Admin, session: Session) -> dict:
    org = await _leave(session, admin, _uuid(org_id))
    found = await store.runs(session, org[0])
    await store.both(session, admin, org, "Read the list of runs (platform support)", "org")
    await session.commit()
    return {"runs": found}


@router.get("/workspaces/{org_id}/runs/{run_id}", operation_id="platformRun")
async def get_run(org_id: str, run_id: str, admin: Admin, session: Session) -> dict:
    org = await _leave(session, admin, _uuid(org_id))
    run_id = _uuid(run_id)
    found = await store.run(session, org[0], run_id)
    detail = {"runId": run_id, "agent": found["run"]["agent"]}
    await store.both(session, admin, org, "Read a run (platform support)", "run", detail, run_id)
    await session.commit()
    return found


# ── what holds for every workspace ─────────────────────────────────────────────


def _limits_of_installation(request: Request) -> dict[str, Any]:
    """What the installation's own settings already rule out, whatever is chosen here."""
    s = request.app.state.settings
    return {
        "mcp": {"off": not s.mcp_enabled, "hosts": list(s.mcp_hosts)},
        "a2a": {"off": not s.a2a_enabled, "hosts": list(s.a2a_hosts)},
    }


async def _policy(request: Request, session: Session) -> dict[str, Any]:
    return {
        "policy": (await platform.policy(session)).as_json(),
        "providers": [{"id": p, "label": PROVIDER_LABEL[p]} for p in PROVIDER_IDS],
        "installation": _limits_of_installation(request),
    }


@router.get("/policy", operation_id="platformPolicy")
async def get_policy(request: Request, admin: Admin, session: Session) -> dict:
    return await _policy(request, session)


@router.put("/policy", operation_id="savePlatformPolicy")
async def put_policy(body: dict[str, Any], request: Request, admin: Admin, session: Session) -> dict:
    """Only what is sent changes, and holds from the next request, run or model call on."""
    stored = await platform.stored_policy(session, hold=True)
    try:
        after = checked(stored, body)
    except InvalidPolicy as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    before = Policy.of(stored).as_json()
    changes = {k: {"from": before[k], "to": after[k]} for k in after if before[k] != after[k]}
    if changes:
        await platform.save_policy(session, admin["id"], after)
        await platform.write_platform_audit(session, admin, "Changed platform policy", "policy", detail=changes)
    await session.commit()
    return await _policy(request, session)


# ── people and administrators ──────────────────────────────────────────────────


@router.get("/people", operation_id="platformPeople")
async def list_people(admin: Admin, session: Session, q: str = "", page: int = 1) -> dict:
    return await store.people(session, q, max(1, min(page, 100_000)))


_PEOPLE = {"disable": store.disable, "enable": store.enable, "sign-out": store.sign_out}


@router.post("/people/{user_id}/{action}", operation_id="platformChangePerson")
async def change_person(user_id: str, action: str, admin: Admin, session: Session) -> dict:
    """disable, enable or sign-out."""
    if action not in _PEOPLE:
        raise HTTPException(status_code=404, detail="Not found")
    await _PEOPLE[action](session, admin, _uuid(user_id))
    await session.commit()
    return {"ok": True}


@router.get("/admins", operation_id="platformAdmins")
async def list_admins(admin: Admin, session: Session) -> dict:
    return {"admins": await store.admins(session), "me": admin["id"]}


class AdminIn(BaseModel):
    email: str = ""


@router.post("/admins", operation_id="platformAddAdmin")
async def add_admin(body: AdminIn, admin: Admin, session: Session) -> dict:
    await store.add_admin(session, admin, body.email)
    await session.commit()
    return await list_admins(admin, session)


@router.delete("/admins/{user_id}", operation_id="platformRemoveAdmin")
async def remove_admin(user_id: str, admin: Admin, session: Session) -> dict:
    await store.remove_admin(session, admin, _uuid(user_id))
    await session.commit()
    return await list_admins(admin, session)


# ── the trail ──────────────────────────────────────────────────────────────────


@router.get("/health", operation_id="platformHealth")
async def get_health(request: Request, admin: Admin, session: Session) -> dict:
    """Whether work is moving across the platform, in counts, and which background workers this
    installation runs."""
    s = request.app.state.settings
    return {
        **await platform_health(session, recovering=recovers(s)),
        "workers": {
            "schedules": s.scheduler_enabled,
            "recovery": recovers(s),
            "reminders": s.outcome_checks_enabled,
            "alerts": s.alerts_enabled,
            "tracing": s.otel_exporter != "none",
        },
        "build": request.app.state.build,
    }


@router.get("/audit", operation_id="platformAudit", response_model=None)
async def get_trail(
    admin: Admin, session: Session, q: str = "", days: int = 30, workspace: str = "", before: str = "", format: str = ""
) -> dict | Response:
    """What platform administrators did, newest first. format=csv: up to 10,000 of them."""
    org_id = _uuid(workspace) if workspace else None
    days = min(max(days, 0), 3650)
    if format == "csv":
        found = await store.trail(session, q=q, days=days, org_id=org_id, before=None, limit=10_000)
        lines = ["time_utc,administrator,action,workspace,detail"] + [
            ",".join(
                _csv(v)
                for v in (e["at"], e["actor"], e["action"], (e["workspace"] or {}).get("name") or "", e["detail"])
            )
            for e in found["events"]
        ]
        return Response(
            "\r\n".join(lines),
            media_type="text/csv; charset=utf-8",
            headers={"content-disposition": 'attachment; filename="platform-audit-trail.csv"'},
        )
    marker = int(before) if before.isdigit() and len(before) < 19 else None
    return await store.trail(session, q=q, days=days, org_id=org_id, before=marker, limit=100)
