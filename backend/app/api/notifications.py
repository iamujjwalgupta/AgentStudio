"""Notifications: which messages the workspace sends and by which of its own channels, and what
became of the recent ones. The owner and admins only: a message names people and what they did."""

import json
import re
from typing import Any, Literal, get_args

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser, Session
from app.domain.schedule import to_iso_string
from app.notify import DEFAULTS, Channel, Event
from app.repositories.identity import write_audit

router = APIRouter(tags=["workspace"])

ONLY_ADMINS = "Only the workspace owner and admins can see or change notifications."
RECENT = 50
# (what happened, who is told)
EVENTS: dict[Event, tuple[str, str]] = {
    "approval_waiting": ("An action is waiting for approval", "The owner and approvers"),
    "run_failed": ("A run failed", "Whoever started it, or the owner and approvers if it was scheduled"),
    "needs_attention": ("Something needs attention in Operations", "The owner and admins"),
    "spend_cap": ("A usage limit was nearly or fully reached", "The owner and approvers"),
    "share_received": ("An agent was shared with someone", "The person it was shared with"),
    "invitation": ("Someone was invited to the workspace", "The person invited"),
    "skill_download_requested": ("Someone asked to download a skill", "The owner and admins"),
    "skill_download_decided": ("A skill download request was decided", "Whoever asked"),
}
KIND_OF: dict[Channel, str] = {"email": "smtp", "slack": "slack"}


class Choice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event: Event
    channels: list[Literal["email", "slack"]]


def _plain(detail: str) -> str:
    """Why a message did not go, without any address in it: a Slack address is itself the key."""
    return re.sub(r"https?://\S+", "[address]", detail)[:300]


def _chosen(notify: Any, event: str) -> list[str]:
    """As app/notify.py reads it."""
    configured = notify.get(event) if isinstance(notify, dict) else None
    if isinstance(configured, list):
        return [c for c in get_args(Channel) if c in configured]
    return list(DEFAULTS[event])


async def _page(session: AsyncSession, org_id: str) -> dict[str, Any]:
    p = {"o": org_id}
    notify = (await session.execute(text("select notify from orgs where id = cast(:o as uuid)"), p)).scalar_one()
    kinds = {
        r[0]
        for r in await session.execute(
            text("select distinct kind from connections where org_id = cast(:o as uuid) and kind in ('smtp', 'slack')"),
            p,
        )
    }
    recent = await session.execute(
        text(
            """select id::text, event, channel, recipient, subject, status, detail, created_at from notifications
                where org_id = cast(:o as uuid) order by created_at desc, id desc limit :n"""
        ),
        {**p, "n": RECENT},
    )
    return {
        "events": [
            {"id": e, "label": label, "to": to, "channels": _chosen(notify, e)} for e, (label, to) in EVENTS.items()
        ],
        "available": {channel: kind in kinds for channel, kind in KIND_OF.items()},
        "recent": [
            {
                "id": r.id,
                "event": r.event,
                "label": EVENTS[r.event][0] if r.event in EVENTS else r.event,
                "channel": r.channel,
                "recipient": r.recipient or "",
                "subject": r.subject or "",
                "status": r.status,
                "detail": _plain(r.detail or ""),
                "at": to_iso_string(r.created_at),
            }
            for r in recent
        ],
    }


@router.get("/workspace/notifications", operation_id="notificationSettings")
async def get_notifications(user: CurrentUser, session: Session) -> dict:
    if not user.can_manage_members:
        raise HTTPException(status_code=403, detail=ONLY_ADMINS)
    return await _page(session, user.org_id)


@router.put("/workspace/notifications", operation_id="setNotification")
async def set_notification(body: Choice, request: Request, user: CurrentUser, session: Session) -> dict:
    """One message's channels at a time, so two admins do not undo each other's choices."""
    if not user.can_manage_members:
        raise HTTPException(status_code=403, detail=ONLY_ADMINS)
    p = {"o": user.org_id}
    notify = (
        await session.execute(text("select notify from orgs where id = cast(:o as uuid) for update"), p)
    ).scalar_one()
    was, now = _chosen(notify, body.event), [c for c in get_args(Channel) if c in body.channels]
    if was != now:
        await session.execute(
            text(
                """update orgs set notify = (case when jsonb_typeof(notify) = 'object' then notify else '{}' end)
                                            || jsonb_build_object(cast(:e as text), cast(:c as jsonb))
                    where id = cast(:o as uuid)"""
            ),
            {**p, "e": body.event, "c": json.dumps(now)},
        )
        await write_audit(
            session,
            user.org_id,
            user.id,
            user.name,
            "Changed notification settings",
            "org",
            user.org_id,
            {"message": EVENTS[body.event][0], "from": was, "to": now},
        )
    await session.commit()
    return await _page(session, user.org_id)
