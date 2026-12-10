"""Liveness and readiness. Unauthenticated by design; says nothing about any workspace.

Same response shape as the Next.js /api/health: {ok, db, build}.
"""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

router = APIRouter(tags=["health"])


@router.get("/health", operation_id="health")
async def health(request: Request) -> JSONResponse:
    build = request.app.state.build
    try:
        async with request.app.state.engine.connect() as conn:
            await conn.execute(text("select 1"))
        body = {"ok": True, "db": True, "build": build}
        if request.app.state.settings.staging_drills_enabled:
            body["drills"] = True  # drills/run.py refuses a target that does not say so
        return JSONResponse(body)
    except Exception:
        return JSONResponse({"ok": False, "db": False, "build": build}, status_code=503)
