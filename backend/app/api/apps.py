"""Apps: the web apps, dashboards and agent front-ends a workspace opens inside Agent
Studio. Same paths, rules, messages and answers as the Next.js app (src/app/api/apps),
apart from the fixes listed in app/repositories/apps.py.

Everyone in the workspace opens them. The owner and admins add, edit, arrange and remove
them, and builders too when the workspace's security settings say so
(app/domain/security_policy.py); in the Next.js app anyone may."""

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.api.deps import CurrentUser, Session, require
from app.export.js import text as js_text
from app.export.js import trim, truthy
from app.repositories.apps import (
    create_app,
    delete_app,
    get_app,
    list_apps,
    removed_samples,
    reorder_apps,
    restore_samples,
    update_app,
)
from app.repositories.identity import write_audit
from app.schemas.identity import Me, Permission

router = APIRouter(tags=["apps"])

NOT_YOURS = (
    "Only the workspace owner and admins can add, change or remove apps. Ask one of them, or ask them to let builders "
    "do it under Security."
)


def _may_manage(user: Me) -> None:
    require(user, Permission.MANAGE_APPS, NOT_YOURS)


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


async def _body(request: Request) -> dict[str, Any]:
    """The JSON object sent, or an empty one (Next.js read a missing field the same way)."""
    try:
        body = await request.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


@router.get("/apps", operation_id="listApps")
async def get_apps(user: CurrentUser, session: Session) -> dict:
    """The workspace's apps in the order everyone sees, samples included."""
    return {
        "apps": await list_apps(session, user.org_id),
        "removedSamples": await removed_samples(session, user.org_id),
    }


@router.post("/apps", operation_id="createApp", response_model=None)
async def post_app(request: Request, user: CurrentUser, session: Session) -> JSONResponse:
    """Add an app by its address."""
    _may_manage(user)
    body = await _body(request)
    name = trim(js_text(body.get("name"))) if truthy(body.get("name")) else ""
    url = trim(js_text(body.get("url"))) if truthy(body.get("url")) else ""
    if not name:
        return _error(400, "Please provide an application name.")
    if not url:
        return _error(400, "Please provide a valid web application URL.")
    app = await create_app(session, user.org_id, user.id, {**body, "name": name, "url": url})
    await write_audit(
        session, user.org_id, user.id, user.name, "app.create", "app", app["id"],
        {"name": app["name"], "url": app["url"], "category": app["category"]},
    )  # fmt: skip
    await session.commit()
    return JSONResponse({"app": app}, status_code=201)


@router.put("/apps/reorder", operation_id="reorderApps", response_model=None)
async def put_order(request: Request, user: CurrentUser, session: Session) -> dict | JSONResponse:
    """The order everyone in the workspace sees, as a list of app ids."""
    _may_manage(user)
    body = await _body(request)
    ids = body.get("appIds")
    if not isinstance(ids, list) or not ids:
        return _error(400, "Missing appIds array.")
    await reorder_apps(session, user.org_id, [js_text(i) for i in ids])
    await session.commit()
    return {"success": True, "appIds": ids}


@router.post("/apps/restore", operation_id="restoreSampleApps")
async def post_restore(user: CurrentUser, session: Session) -> dict:
    """Bring back the sample apps the workspace removed."""
    _may_manage(user)
    await restore_samples(session, user.org_id)
    await write_audit(session, user.org_id, user.id, user.name, "app.restore_defaults", "app", "defaults", {})
    await session.commit()
    return {"success": True, "apps": await list_apps(session, user.org_id)}


@router.get("/apps/{app_id}", operation_id="getApp", response_model=None)
async def get_one(app_id: str, user: CurrentUser, session: Session) -> dict | JSONResponse:
    app = await get_app(session, user.org_id, app_id)
    if not app:
        return _error(404, "Application not found.")
    return {"app": app}


@router.get("/apps/{app_id}/canvas", operation_id="appCanvas", response_model=None)
async def get_canvas(app_id: str, user: CurrentUser, session: Session) -> dict | JSONResponse:
    """What the page that opens an app needs, as the Next.js page loaded it: the app,
    the workspace's apps, and its agents by name (to ask one about the app)."""
    app = await get_app(session, user.org_id, app_id)
    if not app:
        return _error(404, "Application not found.")
    agents = await session.execute(
        text(
            """select id::text as id, name, archetype, description from agents
                where org_id = cast(:o as uuid) order by name asc"""
        ),
        {"o": user.org_id},
    )
    return {"app": app, "apps": await list_apps(session, user.org_id), "agents": [dict(r) for r in agents.mappings()]}


@router.put("/apps/{app_id}", operation_id="updateApp")
async def put_app(app_id: str, request: Request, user: CurrentUser, session: Session) -> dict:
    """Change an app's details or how it loads. Only the fields sent change."""
    _may_manage(user)
    app = await update_app(session, user.org_id, app_id, await _body(request))
    await write_audit(
        session, user.org_id, user.id, user.name, "app.update", "app", app_id, {"name": app["name"], "url": app["url"]}
    )
    await session.commit()
    return {"app": app}


@router.delete("/apps/{app_id}", operation_id="deleteApp")
async def delete_one(app_id: str, user: CurrentUser, session: Session) -> dict:
    """Take an app off the workspace's list. The app itself is untouched."""
    _may_manage(user)
    existing = await get_app(session, user.org_id, app_id)
    await delete_app(session, user.org_id, app_id)
    await write_audit(
        session, user.org_id, user.id, user.name, "app.delete", "app", app_id,
        {"name": existing["name"]} if existing else {},
    )  # fmt: skip
    await session.commit()
    return {"ok": True}
