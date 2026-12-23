"""Skills as packages: bringing one in, taking one out, its files and its versions
(app/domain/skill_package.py). Reading is for every member, as a skill's text is; changing a skill
that is there, and taking a copy out, are for the owner and admins."""

import uuid
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from starlette.datastructures import FormData, UploadFile

from app.api.deps import CurrentUser, Session
from app.domain.skill_package import (
    FILES_MAX,
    PACKAGE_BYTES_MAX,
    Package,
    PackageRefused,
    file_path,
    read_skill_md,
    read_zip,
    write_zip,
)
from app.repositories import skill_versions as versions
from app.repositories.skill_library import (
    SkillRefused,
    change_files,
    create_skill,
    get_skill,
    import_over,
    named,
    restore_version,
)
from app.schemas.identity import Me
from app.security.skill_check import concerns
from app.tools.actions_basic import RESOURCE_CHARS

router = APIRouter(tags=["skills"])

ADMINS_CHANGE = "Only the workspace owner and admins can edit a skill."
ADMINS_COPY = "Only the workspace owner and admins can download a skill."


def _id(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise HTTPException(status_code=404, detail="Skill not found") from None


def _only(allowed: bool, why: str) -> None:
    if not allowed:
        raise HTTPException(status_code=403, detail=why)


async def _uploads(form: FormData, field: str) -> list[tuple[str, bytes]]:
    given = [f for f in form.getlist(field) if isinstance(f, UploadFile) and f.filename]
    if not given:
        raise HTTPException(status_code=400, detail="Choose a file.")
    if sum(f.size or 0 for f in given) > PACKAGE_BYTES_MAX * 2:
        raise HTTPException(status_code=413, detail=f"That is too large (at most {PACKAGE_BYTES_MAX >> 20} MB).")
    return [(f.filename or "", await f.read()) for f in given]


def _read(name: str, data: bytes) -> Package:
    if data[:2] == b"PK":
        return read_zip(data)
    if not name.lower().endswith((".md", ".markdown")):
        raise PackageRefused("Choose a skill as a .zip, or its SKILL.md.")
    try:
        return read_skill_md(data.decode("utf-8"))
    except UnicodeDecodeError:
        raise PackageRefused("SKILL.md is not text in UTF-8.") from None


@router.post("/skills/import", operation_id="importSkill")
async def post_import(request: Request, user: CurrentUser, session: Session) -> dict:
    """Bring in a skill: multipart `file`, a package as .zip or a SKILL.md. With `check` = 1
    nothing is stored: the answer is what it holds and what to look at first. A skill of that name
    is only written over, as its next version, with `replace` = 1."""
    form = await request.form(max_files=1, max_fields=10)
    [(name, data)] = await _uploads(form, "file")
    try:
        package = _read(name, data)
    except PackageRefused as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    there = await named(session, user.org_id, package.name)
    if form.get("check") == "1":
        return {
            "name": package.name,
            "label": package.label,
            "description": package.description,
            "instructions": package.instructions,
            "files": [{"path": p, "size": len(d)} for p, d in package.files.items()],
            "notes": package.notes,
            "concerns": concerns(package, RESOURCE_CHARS),
            "existing": there,
            "canReplace": user.can_publish,
        }
    who = {"org_id": user.org_id, "user_id": user.id, "user_name": user.name}
    try:
        if there and form.get("replace") == "1":
            _only(user.can_publish, ADMINS_CHANGE)
            skill = await import_over(session, **who, skill_id=there["id"], package=package)
        else:
            skill = await create_skill(
                session,
                **who,
                label=package.label,
                description=package.description,
                instructions=package.instructions,
                package=package,
            )
    except SkillRefused as e:
        raise HTTPException(status_code=e.status, detail=e.message) from None
    await session.commit()
    return {"skill": skill, "replaced": bool(there)}


@router.get("/skills/{skill_id}/package", operation_id="downloadSkillPackage", response_model=None)
async def get_package(skill_id: str, user: CurrentUser, session: Session, version: int | None = None) -> Response:
    """The skill as a package other platforms read: a .zip with SKILL.md and its files."""
    _only(user.can_publish, ADMINS_COPY)
    held = await _version(session, user, _id(skill_id), version)
    data = write_zip(held, await versions.contents(session, user.org_id, held["files"]))
    return Response(
        data,
        media_type="application/zip",
        headers={"content-disposition": f'attachment; filename="{held["name"]}.zip"'},
    )


async def _version(session: Session, user: Me, skill_id: str, number: int | None) -> dict[str, Any]:
    """One version, the latest when none is named."""
    found = await get_skill(session, user.org_id, skill_id)
    await session.commit()  # a change made outside the history is in it now
    if not found:
        raise HTTPException(status_code=404, detail="Skill not found")
    held = await versions.version(session, user.org_id, skill_id, number or found["skill"]["version"])
    if not held:
        raise HTTPException(status_code=404, detail="That version does not exist.")
    return held


@router.get("/skills/{skill_id}/versions/{number}", operation_id="getSkillVersion")
async def get_version(skill_id: str, number: int, user: CurrentUser, session: Session) -> dict:
    held = await _version(session, user, _id(skill_id), number)
    return {"version": {**held, "files": [{"path": f["path"], "size": f["size"]} for f in held["files"]]}}


@router.post("/skills/{skill_id}/versions/{number}/restore", operation_id="restoreSkillVersion")
async def post_restore(skill_id: str, number: int, user: CurrentUser, session: Session) -> dict:
    """Make an earlier version the latest again, as a new version."""
    _only(user.can_publish, ADMINS_CHANGE)
    await _version(session, user, _id(skill_id), number)
    try:
        skill = await restore_version(
            session,
            org_id=user.org_id,
            user_id=user.id,
            user_name=user.name,
            skill_id=_id(skill_id),
            number=number,
        )
    except SkillRefused as e:
        raise HTTPException(status_code=e.status, detail=e.message) from None
    await session.commit()
    return {"skill": skill}


@router.get("/skills/{skill_id}/file", operation_id="getSkillFile", response_model=None)
async def get_file(
    skill_id: str, path: str, user: CurrentUser, session: Session, version: int | None = None, download: bool = False
) -> dict | Response:
    """One of a skill's files, to read here; with `download`, the file itself."""
    if download:
        _only(user.can_publish, ADMINS_COPY)
    held = await _version(session, user, _id(skill_id), version)
    file = next((f for f in held["files"] if f["path"] == path), None)
    data = await versions.content(session, user.org_id, file["sha256"]) if file else None
    if data is None:
        raise HTTPException(status_code=404, detail="This skill has no such file.")
    if download:
        # Never shown as a page: it is somebody's file, on this site's own address.
        return Response(
            data,
            media_type="application/octet-stream",
            headers={
                "content-disposition": f"attachment; filename*=UTF-8''{quote(PurePosixPath(path).name)}",
                "x-content-type-options": "nosniff",
            },
        )
    try:
        body: str | None = data.decode("utf-8")
    except UnicodeDecodeError:
        body = None
    return {"path": path, "size": len(data), "text": body}


@router.post("/skills/{skill_id}/files", operation_id="addSkillFiles")
async def post_files(skill_id: str, request: Request, user: CurrentUser, session: Session) -> dict:
    """Add files, or replace those of the same name: multipart `files`, and the `folder` they go in
    (references, assets or scripts). Makes one new version."""
    _only(user.can_publish, ADMINS_CHANGE)
    sid = _id(skill_id)
    await _version(session, user, sid, None)
    form = await request.form(max_files=FILES_MAX, max_fields=10)
    folder = str(form.get("folder") or "references")
    try:
        add = {file_path(f"{folder}/{PurePosixPath(n).name}"): d for n, d in await _uploads(form, "files")}
        number = await change_files(
            session, org_id=user.org_id, user_id=user.id, user_name=user.name, skill_id=sid, add=add, remove=[]
        )
    except PackageRefused as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    await session.commit()
    return {"version": number}


@router.delete("/skills/{skill_id}/files", operation_id="removeSkillFile")
async def delete_file(skill_id: str, path: str, user: CurrentUser, session: Session) -> dict:
    """Take a file out, as a new version. Earlier versions keep it."""
    _only(user.can_publish, ADMINS_CHANGE)
    held = await _version(session, user, _id(skill_id), None)
    if not any(f["path"] == path for f in held["files"]):
        raise HTTPException(status_code=404, detail="This skill has no such file.")
    number = await change_files(
        session,
        org_id=user.org_id,
        user_id=user.id,
        user_name=user.name,
        skill_id=_id(skill_id),
        add={},
        remove=[path],
    )
    await session.commit()
    return {"version": number}
