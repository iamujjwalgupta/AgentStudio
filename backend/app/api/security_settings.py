"""The workspace's security settings: who may change connections and apps, what every run masks,
and what a run may open after reading text that tries to instruct it. For its owner and
admins; everyone else sees the effect on what they may do (GET /api/me)."""

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.api.deps import CurrentUser, Session
from app.domain.security_policy import (
    InvalidPolicy,
    access_of,
    checked_access,
    checked_masking,
    checked_urls,
    masking_of,
    urls_of,
)
from app.repositories.identity import write_audit
from app.repositories.security_policy import locked_policy, policy_of, save_policy
from app.schemas.identity import Me

router = APIRouter(tags=["security"])

FORBIDDEN = "Only the workspace owner and admins can see or change its security settings."


def _admin(user: Me) -> None:
    if not user.can_manage_members:
        raise HTTPException(status_code=403, detail=FORBIDDEN)


def _out(policy: dict[str, Any]) -> dict[str, Any]:
    return {"access": access_of(policy), "urlsAfterWarning": urls_of(policy), "masking": masking_of(policy)}


@router.get("/workspace/security", operation_id="securitySettings")
async def get_settings(user: CurrentUser, session: Session) -> dict:
    _admin(user)
    return _out(await policy_of(session, user.org_id))


class SecurityIn(BaseModel):
    access: Any = None
    urlsAfterWarning: Any = None
    masking: Any = None


@router.put("/workspace/security", operation_id="saveSecuritySettings")
async def put_settings(body: SecurityIn, user: CurrentUser, session: Session) -> dict:
    """Only what is sent changes. Each change is in the audit trail with what it was before."""
    _admin(user)
    policy = await locked_policy(session, user.org_id)
    before = _out(policy)
    try:
        if body.access is not None:
            policy = {**policy, "access": {**access_of(policy), **checked_access(body.access)}}
        if body.urlsAfterWarning is not None:
            policy = {**policy, "urlsAfterWarning": checked_urls(body.urlsAfterWarning)}
        if body.masking is not None:
            policy = {**policy, "masking": {**masking_of(policy), **checked_masking(body.masking)}}
    except InvalidPolicy as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    after = _out(policy)
    changed = {k: {"from": before[k], "to": after[k]} for k in after if before[k] != after[k]}
    if changed:
        await save_policy(session, user.org_id, user.id, policy)
        await write_audit(
            session, user.org_id, user.id, user.name, "Changed security settings", "org", user.org_id, changed
        )
    await session.commit()
    return after
