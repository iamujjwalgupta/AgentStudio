"""Operations: how the workspace's agents are doing, one agent's health, what needs attention, and
the rules that decide it. Everyone in the workspace may look (they see its runs already); the owner
and admins change the rules and say what is known about."""

import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import text

from app.api.deps import CurrentUser, Session
from app.domain.alert_rules import KINDS, NUMBERS, RulesRefused, checked
from app.repositories import alerts
from app.repositories.identity import write_audit
from app.repositories.operations import PERIODS, findings, health
from app.repositories.runs import recovers

router = APIRouter(tags=["operations"])

ONLY_ADMINS = "Only the workspace owner and admins can change this."


def _days(days: int) -> int:
    return days if days in PERIODS else 7


async def _attention(
    request: Request, session: Session, org_id: str, rules: dict[str, Any], agent_id: str | None = None
) -> list[dict[str, Any]]:
    known = await alerts.known(session, org_id)
    found = await findings(session, org_id, rules, recovering=recovers(request.app.state.settings))
    return [{**f, "known": known.get((f["kind"], f["target"]))} for f in found if agent_id in (None, f["agentId"])]


@router.get("/operations", operation_id="operations")
async def operations(request: Request, user: CurrentUser, session: Session, days: int = 7) -> dict:
    rules = await alerts.rules(session, user.org_id)
    return {
        **await health(session, user.org_id, days=_days(days), timezone=user.timezone),
        "attention": await _attention(request, session, user.org_id, rules),
        "rules": rules,
        "kinds": [{"id": k, "label": v} for k, v in KINDS.items()],
        "bounds": {name: {"least": least, "most": most} for name, _, least, most in NUMBERS},
        "canManage": user.can_publish,
        # Whether this installation sends alerts at all (ALERTS_ENABLED); they are shown regardless.
        "sending": request.app.state.settings.alerts_enabled,
    }


@router.get("/agents/{agent_id}/health", operation_id="agentHealth")
async def agent_health(agent_id: str, request: Request, user: CurrentUser, session: Session, days: int = 30) -> dict:
    try:
        aid = str(uuid.UUID(agent_id))
    except ValueError:
        raise HTTPException(status_code=404, detail="Not found") from None
    mine = await session.execute(
        text("select 1 from agents where id = cast(:a as uuid) and org_id = cast(:o as uuid)"),
        {"a": aid, "o": user.org_id},
    )
    if mine.first() is None:
        raise HTTPException(status_code=404, detail="Not found")
    return {
        **await health(session, user.org_id, days=_days(days), timezone=user.timezone, agent_id=aid),
        "attention": await _attention(request, session, user.org_id, await alerts.rules(session, user.org_id), aid),
    }


@router.put("/operations/alerts", operation_id="saveAlertRules")
async def put_rules(body: dict[str, Any], user: CurrentUser, session: Session) -> dict:
    """What is sent replaces the rules; what is left out goes back to its default."""
    if not user.can_publish:
        raise HTTPException(status_code=403, detail=ONLY_ADMINS)
    before = await alerts.rules(session, user.org_id)
    try:
        after = checked(body)
    except RulesRefused as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    changes = {k: {"from": before[k], "to": after[k]} for k in after if before[k] != after[k]}
    if changes:
        await alerts.save_rules(session, user.org_id, user.id, after)
        await write_audit(
            session, user.org_id, user.id, user.name, "Changed alert settings", "org", user.org_id, changes
        )
        await session.commit()
    return {"rules": after}


class KnownIn(BaseModel):
    kind: str
    target: str


@router.post("/operations/attention/known", operation_id="acknowledgeAttention")
async def known_about(body: KnownIn, request: Request, user: CurrentUser, session: Session) -> dict:
    """Says somebody knows: it is not announced, and is kept out of the way, while it lasts."""
    if not user.can_publish:
        raise HTTPException(status_code=403, detail=ONLY_ADMINS)
    rules = await alerts.rules(session, user.org_id)
    found = next(
        (
            f
            for f in await findings(session, user.org_id, rules, recovering=recovers(request.app.state.settings))
            if (f["kind"], f["target"]) == (body.kind, body.target)
        ),
        None,
    )
    if found is None:
        raise HTTPException(status_code=404, detail="That is no longer so.")
    await alerts.acknowledge(session, user.org_id, found, user.id, user.name)
    await write_audit(
        session,
        user.org_id,
        user.id,
        user.name,
        "Acknowledged an alert",
        "run" if found["runId"] == found["target"] else "agent",
        found["target"],
        {"alert": found["title"], "agent": found["agentName"]},
    )
    await session.commit()
    return {"ok": True}
