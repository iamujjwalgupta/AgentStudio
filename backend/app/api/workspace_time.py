"""The workspace's time zone, for its owner and admins: every time in the app is shown in it,
scheduled agents run by its clock, and daily and monthly limits start again at its midnight
(app/repositories/workspace_time.py)."""

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.api.deps import CurrentUser, Session
from app.repositories import workspace_time
from app.repositories.identity import write_audit
from app.repositories.workspace_time import Moved
from app.schemas.identity import Me

router = APIRouter(tags=["workspace"])

FORBIDDEN = "Only the workspace owner and admins can see or change its time zone settings."
UNKNOWN = "That is not a time zone this workspace can use. Choose one from the list."
NAMED_IN_AUDIT = 50


def _admin(user: Me) -> None:
    if not user.can_manage_members:
        raise HTTPException(status_code=403, detail=FORBIDDEN)


def _out(m: Moved) -> dict[str, Any]:
    return {"id": m.id, "name": m.name, "schedule": m.schedule, "before": m.before, "after": m.after}


async def _checked(session: Session, name: Any) -> str:
    tz = await workspace_time.usable(session, name)
    if not tz:
        raise HTTPException(status_code=400, detail=UNKNOWN)
    return tz


@router.get("/workspace/timezone", operation_id="workspaceTimezone")
async def get_timezone(user: CurrentUser, session: Session, mine: str = "") -> dict:
    """{timezone, zones, mine}: the workspace's zone, every zone it may use, and today's name for
    `mine`, the browser's own (null when it is not one to use)."""
    _admin(user)
    return {
        "timezone": await workspace_time.current(session, user.org_id),
        "zones": await workspace_time.zones(session),
        "mine": await workspace_time.usable(session, mine),
    }


@router.get("/workspace/timezone/preview", operation_id="previewWorkspaceTimezone")
async def preview_timezone(to: str, user: CurrentUser, session: Session) -> dict:
    """What choosing `to` would do to the scheduled agents: each one's next run now and then."""
    _admin(user)
    tz = await _checked(session, to)
    moved = await workspace_time.preview(session, user.org_id, tz)
    return {"timezone": tz, "agents": [_out(m) for m in moved]}


class TimezoneIn(BaseModel):
    timezone: Any = None


@router.put("/workspace/timezone", operation_id="changeWorkspaceTimezone")
async def put_timezone(body: TimezoneIn, user: CurrentUser, session: Session) -> dict:
    """{timezone}: changes it, and plans the scheduled agents' next runs again by its clock."""
    _admin(user)
    tz = await _checked(session, body.timezone)
    before, moved = await workspace_time.change(session, user.org_id, tz)
    if before != tz:
        await write_audit(
            session,
            user.org_id,
            user.id,
            user.name,
            "Changed workspace time zone",
            "org",
            user.org_id,
            {
                "from": before,
                "to": tz,
                "rescheduled": len(moved),
                "agents": [m.name for m in moved[:NAMED_IN_AUDIT]],
            },
        )
    await session.commit()
    return {"timezone": tz, "agents": [_out(m) for m in moved]}
