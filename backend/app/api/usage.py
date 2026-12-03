"""Usage & limits: the overview, setting or clearing a limit, and the CSV of every
model call in a month. Same paths, rules, messages and answers as the Next.js app
(src/app/api/usage), apart from the fixes listed in app/repositories/usage.py."""

import math
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel

from app.api.deps import CurrentUser, Session
from app.export.js import number
from app.repositories.usage import LimitRefused, set_limit, usage_csv, usage_overview

router = APIRouter(tags=["usage"])


def _first(request: Request, name: str) -> str | None:
    """The first value of a query parameter, as URLSearchParams.get gives it."""
    values = request.query_params.getlist(name)
    return values[0] if values else None


@router.get("/usage", operation_id="usageOverview")
async def get_usage(request: Request, user: CurrentUser, session: Session) -> dict:
    """Everything the Usage & limits page shows, over the last `days` (7-90, default
    30) for the daily series. Anyone in the workspace may look."""
    raw = number(_first(request, "days"))
    days = min(90.0, max(7.0, raw if raw and not math.isnan(raw) else 30.0))
    key = request.app.state.settings.gemini_api_key
    overview = await usage_overview(
        session, user.org_id, math.floor(days), server_gemini_key=bool(key and key.get_secret_value())
    )
    return {**overview, "canManage": user.can_publish, "timezone": user.timezone}


class LimitIn(BaseModel):
    scope: Any = None
    target: Any = None
    period: Any = None
    maxTokens: Any = None  # noqa: N815 - the Next.js app's field names
    maxUsd: Any = None  # noqa: N815


@router.put("/usage/limits", operation_id="setUsageLimit")
async def put_limit(body: LimitIn, user: CurrentUser, session: Session) -> dict:
    """Set a limit ({scope, target, period, maxTokens?, maxUsd?}), or clear it by
    sending neither. The owner and admins only: a limit stops everyone's runs."""
    if not user.can_publish:
        raise HTTPException(status_code=403, detail="Only the workspace owner and admins can change usage limits.")
    try:
        result = await set_limit(
            session,
            org_id=user.org_id,
            user_id=user.id,
            user_name=user.name,
            scope=body.scope,
            target=body.target,
            period=body.period,
            max_tokens=body.maxTokens,
            max_usd=body.maxUsd,
        )
    except LimitRefused as e:
        raise HTTPException(status_code=e.status, detail=e.message) from None
    await session.commit()
    return result


@router.get("/usage/export", operation_id="usageCsv", response_model=None)
async def export_usage(request: Request, user: CurrentUser, session: Session) -> Response:
    """Every model call this month (or ?month=previous), one row each, as CSV."""
    body, name = await usage_csv(session, user.org_id, previous=_first(request, "month") == "previous")
    return Response(
        body, media_type="text/csv; charset=utf-8", headers={"content-disposition": f'attachment; filename="{name}"'}
    )
