"""Skills: the workspace's reusable know-how, and taking one out as a file. Same
paths, rules, messages and answers as the Next.js app (src/app/api/skills and
src/app/api/skill-downloads)."""

import re
import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy import text

from app.api.deps import CurrentUser, Session
from app.domain.skills import skill_markdown
from app.export.js import slice16, trim, truthy
from app.export.js import text as js_text
from app.llm.access import Keys
from app.llm.drafting import draft_skill, drafting_error
from app.repositories.identity import write_audit
from app.repositories.skill_downloads import (
    DOWNLOAD_WINDOW_DAYS,
    DownloadRefused,
    consume_download,
    create_request,
    decide_request,
    list_requests,
    my_latest_requests,
)
from app.repositories.skill_library import (
    SkillRefused,
    create_skill,
    delete_skill,
    edit_skill,
    get_skill,
    list_skills,
    set_retired,
)
from app.schemas.identity import Me
from app.security.crypto import Secret
from app.security.passwords import verify_password

router = APIRouter(tags=["skills"])

ADMINS_DECIDE = "Only the workspace owner and admins decide skill downloads."


def _uuid_or_none(value: str) -> str | None:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        return None


def _user(u: Me) -> dict[str, str]:
    return {"id": u.id, "name": u.name}


def _secret(request: Request) -> Secret:
    return request.app.state.settings.secrets


def _markdown(body: str, filename: str, *, no_store: bool = False) -> Response:
    headers = {"content-disposition": f'attachment; filename="{filename}"'}
    if no_store:
        headers["cache-control"] = "no-store"
    return Response(body, media_type="text/markdown; charset=utf-8", headers=headers)


@router.get("/skills", operation_id="listSkills")
async def get_skills(user: CurrentUser, session: Session) -> dict:
    """Every skill, with how many agents hold it. Those who cannot restore, edit or
    download directly see their own latest download request on each skill."""
    skills = await list_skills(session, user.org_id)
    mine = {} if user.can_publish else await my_latest_requests(session, user.org_id, user.id)
    await session.commit()  # lapsed approvals were marked expired
    return {
        "skills": [{**s, "myRequest": mine.get(s["id"])} for s in skills],
        "canRestore": user.can_publish,
        "canEdit": user.can_publish,
        "downloadWindowDays": DOWNLOAD_WINDOW_DAYS,
    }


class SkillIn(BaseModel):
    label: Any = None
    description: Any = None
    instructions: Any = None
    note: Any = None


@router.post("/skills", operation_id="createSkill")
async def post_skill(body: SkillIn, user: CurrentUser, session: Session) -> dict:
    """Write a new skill. Anyone in the workspace may."""
    try:
        row = await create_skill(
            session,
            org_id=user.org_id,
            user_id=user.id,
            user_name=user.name,
            label=body.label,
            description=body.description,
            instructions=body.instructions,
        )
    except SkillRefused as e:
        raise HTTPException(status_code=e.status, detail=e.message) from None
    await session.commit()
    return {"skill": row}


class BriefIn(BaseModel):
    brief: Any = None


@router.post("/skills/draft", operation_id="draftSkill")
async def post_draft(body: BriefIn, request: Request, user: CurrentUser, session: Session) -> dict:
    """Draft a skill from a sentence about it, on the workspace AI key. Nothing is
    stored: the draft goes to the editor, and the person saves it themselves."""
    brief = js_text(body.brief) if truthy(body.brief) else ""
    if not trim(brief):
        raise HTTPException(status_code=400, detail="Describe the skill you want drafted.")
    settings = request.app.state.settings
    keys = Keys(
        secret=settings.secrets,
        server_gemini_key=settings.server_gemini_key,
        allow_private_model_urls=settings.allow_private_model_urls,
    )
    try:
        draft = await draft_skill(session, request.app.state.http, keys, user.org_id, slice16(brief, 4000), user.id)
    except Exception as e:  # noqa: BLE001 - every failure is told, in words for who is asking
        await session.commit()  # what was recorded on the way (the workspace key's default, alerts)
        raise HTTPException(
            status_code=400, detail=drafting_error(e, user.can_manage_members, "The skill could not be drafted.")
        ) from None
    await session.commit()
    return {"draft": draft}


@router.get("/skills/{skill_id}", operation_id="getSkill")
async def get_one(skill_id: str, user: CurrentUser, session: Session) -> dict:
    """One skill and the agents holding it: in their draft, their live version, or both."""
    found = await get_skill(session, user.org_id, _uuid_or_none(skill_id))
    if not found:
        raise HTTPException(status_code=404, detail="Not found")
    await session.commit()  # a change made outside the version history is in it now
    return found


@router.patch("/skills/{skill_id}", operation_id="editSkill")
async def patch_skill(skill_id: str, body: SkillIn, user: CurrentUser, session: Session) -> dict:
    """Edit a skill: it changes every agent holding it on their next run, so only the
    owner and admins may."""
    if not user.can_publish:
        raise HTTPException(status_code=403, detail="Only the workspace owner and admins can edit a skill.")
    try:
        row = await edit_skill(
            session,
            org_id=user.org_id,
            user_id=user.id,
            user_name=user.name,
            skill_id=_uuid_or_none(skill_id),
            label=body.label,
            description=body.description,
            instructions=body.instructions,
            note=body.note,
        )
    except SkillRefused as e:
        raise HTTPException(status_code=e.status, detail=e.message) from None
    await session.commit()
    return {"skill": row}


class DeleteIn(BaseModel):
    password: Any = None


@router.delete("/skills/{skill_id}", operation_id="deleteSkill")
async def delete_one(skill_id: str, user: CurrentUser, session: Session, body: DeleteIn | None = None) -> dict:
    """Delete a skill, with the person's password: it cannot be undone. Agents holding
    it lose that know-how and carry on."""
    sid = _uuid_or_none(skill_id)
    skill = (
        (
            await session.execute(
                text("select label from skills where id = cast(:i as uuid) and org_id = cast(:o as uuid)"),
                {"i": sid, "o": user.org_id},
            )
        ).first()
        if sid
        else None
    )
    if not skill or sid is None:
        raise HTTPException(status_code=404, detail="Not found")
    password = (body.password if body else None) or ""
    if not password:
        raise HTTPException(status_code=400, detail="Enter your password to confirm.")
    stored = (
        await session.execute(text("select password_hash from users where id = cast(:u as uuid)"), {"u": user.id})
    ).scalar_one_or_none()
    if not stored or not isinstance(password, str) or not verify_password(password, stored):
        # A failed confirmation is itself worth recording.
        await write_audit(
            session, user.org_id, user.id, user.name, "Failed password confirmation on skill deletion", "skill", sid,
            {"label": skill[0]},
        )  # fmt: skip
        await session.commit()
        raise HTTPException(status_code=403, detail="That password is not correct.")
    result = await delete_skill(session, org_id=user.org_id, user_id=user.id, user_name=user.name, skill_id=sid)
    await session.commit()
    return result


class RetireIn(BaseModel):
    action: Any = None


@router.post("/skills/{skill_id}/retire", operation_id="retireSkill")
async def post_retire(skill_id: str, body: RetireIn, user: CurrentUser, session: Session) -> dict:
    """Retire a skill (anyone) or restore it (owner and admins)."""
    try:
        result = await set_retired(
            session,
            org_id=user.org_id,
            user_id=user.id,
            user_name=user.name,
            can_publish=user.can_publish,
            skill_id=_uuid_or_none(skill_id),
            action=body.action,
        )
    except SkillRefused as e:
        raise HTTPException(status_code=e.status, detail=e.message) from None
    await session.commit()
    return result


@router.get("/skills/{skill_id}/download", operation_id="downloadSkill", response_model=None)
async def get_download(skill_id: str, user: CurrentUser, session: Session) -> Response:
    """The skill as a Markdown file. Copying a skill out is for the owner and admins."""
    if not user.can_publish:
        raise HTTPException(status_code=403, detail="Only the workspace owner and admins can download a skill.")
    sid = _uuid_or_none(skill_id)
    row = (
        (
            await session.execute(
                text(
                    """select name, label, description, instructions from skills
                        where id = cast(:i as uuid) and org_id = cast(:o as uuid)"""
                ),
                {"i": sid, "o": user.org_id},
            )
        )
        .mappings()
        .first()
        if sid
        else None
    )
    if not row:
        raise HTTPException(status_code=404, detail="Skill not found")
    return _markdown(skill_markdown(dict(row)), f"{row['name'] or 'skill'}.md")


class ReasonIn(BaseModel):
    reason: Any = None


@router.post("/skills/{skill_id}/download-request", operation_id="requestSkillDownload")
async def post_download_request(
    skill_id: str, body: ReasonIn, request: Request, user: CurrentUser, session: Session
) -> dict:
    """Ask an admin for permission to download a skill as a file."""
    if user.can_publish:
        raise HTTPException(status_code=400, detail="Admins can download skills directly; no request is needed.")
    try:
        made = await create_request(
            session,
            org_id=user.org_id,
            user=_user(user),
            skill_id=_uuid_or_none(skill_id),
            reason=body.reason,
            secret=_secret(request),
            app_url=request.app.state.settings.app_url,
            http=request.app.state.http,
        )
    except DownloadRefused as e:
        await session.commit()  # lapsed approvals were marked expired
        raise HTTPException(status_code=e.status, detail=e.message) from None
    return {"request": made}


@router.get("/skill-downloads", operation_id="listSkillDownloads")
async def get_requests(request: Request, user: CurrentUser, session: Session) -> dict:
    """The admin queue: ?status=pending (default) or ?status=decided."""
    if not user.can_publish:
        raise HTTPException(status_code=403, detail=ADMINS_DECIDE)
    values = request.query_params.getlist("status")
    which = "decided" if values and values[0] == "decided" else "pending"
    rows = await list_requests(session, user.org_id, which)
    await session.commit()
    return {"requests": rows}


class DecisionIn(BaseModel):
    decision: Any = None
    note: Any = None


@router.post("/skill-downloads/{request_id}", operation_id="decideSkillDownload")
async def post_decision(
    request_id: str, body: DecisionIn, request: Request, user: CurrentUser, session: Session
) -> dict:
    """Approve or reject a skill download request. Owner and admins only."""
    if not user.can_publish:
        raise HTTPException(status_code=403, detail=ADMINS_DECIDE)
    if body.decision not in ("approved", "rejected"):
        raise HTTPException(status_code=400, detail="Decision must be approved or rejected.")
    try:
        await decide_request(
            session,
            org_id=user.org_id,
            admin=_user(user),
            request_id=_uuid_or_none(request_id),
            decision=body.decision,
            note=slice16(trim(js_text(body.note if body.note is not None else "")), 500),
            secret=_secret(request),
            app_url=request.app.state.settings.app_url,
            http=request.app.state.http,
        )
    except DownloadRefused as e:
        raise HTTPException(status_code=e.status, detail=e.message) from None
    return {"ok": True}


@router.get("/skill-downloads/{request_id}/file", operation_id="skillDownloadFile", response_model=None)
async def get_file(request_id: str, user: CurrentUser, session: Session) -> Response:
    """The single download an approved request allows, of the snapshot the admin approved."""
    try:
        filename, body = await consume_download(
            session, org_id=user.org_id, user=_user(user), request_id=_uuid_or_none(request_id)
        )
    except DownloadRefused as e:
        raise HTTPException(status_code=e.status, detail=e.message) from None
    await session.commit()
    if isinstance(body, bytes):
        return Response(
            body,
            media_type="application/zip",
            headers={"content-disposition": f'attachment; filename="{filename}"', "cache-control": "no-store"},
        )
    return _markdown(body, re.sub(r"[^A-Za-z0-9_.-]+", "-", filename), no_store=True)
