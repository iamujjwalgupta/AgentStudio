"""The scheduler's endpoint, a port of src/app/api/cron/route.ts. POST fires whatever
is due (only for a caller holding CRON_SECRET); GET says what is due and next in the
signed-in person's workspace, without firing anything. The firing itself lives in
app/engine/scheduler.py, which the API can also run in-process."""

import hashlib
import hmac
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.api.deps import Session, optional_user
from app.api.runs import js_row
from app.engine.context import Deps, message_of
from app.engine.scheduler import fire_due
from app.schemas.identity import Me

router = APIRouter(tags=["scheduler"])


def secret_matches(presented: str | None, secret: str) -> bool:
    """Whether the presented secret is CRON_SECRET, compared in constant time. Both are
    hashed first so the comparison never depends on, or reveals, the secret's length."""
    if not presented:
        return False
    a = hashlib.sha256(presented.encode()).digest()
    b = hashlib.sha256(secret.encode()).digest()
    return hmac.compare_digest(a, b)


@router.post("/cron", operation_id="fireSchedules", response_model=None)
async def fire(request: Request) -> JSONResponse:
    """Fires every agent that has come due, in every workspace. Only the scheduler may
    call it: a signed-in person, owner or not, cannot fire other workspaces' schedules
    or see their names."""
    settings = request.app.state.settings
    secret = settings.cron_secret.get_secret_value() if settings.cron_secret else ""
    if not secret:
        return JSONResponse({"error": "Scheduling is not configured: CRON_SECRET is not set."}, status_code=503)
    if not secret_matches(request.headers.get("x-cron-secret"), secret):
        return JSONResponse({"error": "Not authorised."}, status_code=401)
    try:
        return JSONResponse(await fire_due(Deps.of(request.app)))
    except Exception as e:  # noqa: BLE001 - claiming failed: nothing was fired
        return JSONResponse({"error": message_of(e)}, status_code=500)


@router.get("/cron", operation_id="scheduleState", response_model=None)
async def state(user: Annotated[Me | None, Depends(optional_user)], session: Session) -> JSONResponse:
    """What is due and what is next, without firing anything."""
    if not user:
        return JSONResponse({"error": "Not authorised."}, status_code=401)
    row = (
        (
            await session.execute(
                text(
                    """select count(*) filter (where next_run_at <= now())::int as due,
                              count(*)::int as armed,
                              min(next_run_at) filter (where next_run_at > now()) as next
                         from agents where org_id = cast(:o as uuid) and status = 'published'
                          and next_run_at is not null"""
                ),
                {"o": user.org_id},
            )
        )
        .mappings()
        .one()
    )
    return JSONResponse(js_row(row))
