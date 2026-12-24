"""Results agents present: one result with the run and agent it came from, and the result
as an Excel workbook, PDF report or PowerPoint deck. Same paths, rules and answers as the
Next.js app (src/app/api/deliverables). Another workspace's result reads as not found."""

import re
import uuid
from typing import Any

import structlog
from fastapi import APIRouter
from fastapi.responses import JSONResponse, Response
from sqlalchemy import text

from app.api.deps import CurrentUser, Session
from app.deliverables import files
from app.deliverables.model import file_base, normalize
from app.domain.schedule import to_iso_string
from app.repositories.identity import write_audit

log = structlog.get_logger(__name__)

router = APIRouter(tags=["deliverables"])

_ID = re.compile(r"^[0-9a-f-]{36}$", re.I)


def is_id(value: str) -> bool:
    """Shaped like an id, as Next.js checked. (Next.js then failed on one that was not a
    real UUID, such as 36 dashes; here that reads as not found.)"""
    if _ID.match(value) is None:
        return False
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


@router.get("/deliverables/{deliverable_id}", operation_id="getDeliverable", response_model=None)
async def get_deliverable(deliverable_id: str, user: CurrentUser, session: Session) -> dict | JSONResponse:
    """One presented result, with the run and agent it came from."""
    if not is_id(deliverable_id):
        return JSONResponse({"error": "Not found"}, status_code=404)
    row = (
        (
            await session.execute(
                text(
                    """select d.id::text as id, d.spec, d.created_at, d.run_id::text as run_id,
                          d.agent_id::text as agent_id, a.name as agent_name
                     from deliverables d left join agents a on a.id = d.agent_id
                    where d.id = cast(:id as uuid) and d.org_id = cast(:o as uuid)"""
                ),
                {"id": deliverable_id, "o": user.org_id},
            )
        )
        .mappings()
        .first()
    )
    if not row:
        return JSONResponse({"error": "Not found"}, status_code=404)
    out: dict[str, Any] = dict(row)
    out["created_at"] = to_iso_string(out["created_at"])
    out["spec"] = normalize(out["spec"])
    return out


def _plain(message: str, status: int) -> Response:
    """A plain-text answer, with the content type Next.js gave it."""
    return Response(message, status_code=status, headers={"content-type": "text/plain;charset=UTF-8"})


_FORMATS = {
    "xlsx": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "Excel"),
    "pdf": ("application/pdf", "PDF"),
    "pptx": ("application/vnd.openxmlformats-officedocument.presentationml.presentation", "PowerPoint"),
}


@router.get("/deliverables/{deliverable_id}/{fmt}", operation_id="downloadDeliverable", response_model=None)
async def download(deliverable_id: str, fmt: str, user: CurrentUser, session: Session) -> Response:
    """A presented result as an Excel workbook, PDF report or PowerPoint deck."""
    known = _FORMATS.get(fmt)
    if not known or not is_id(deliverable_id):
        return _plain("Not found", 404)
    row = (
        (
            await session.execute(
                text(
                    """select id::text as id, spec, run_id::text as run_id from deliverables
                    where id = cast(:id as uuid) and org_id = cast(:o as uuid)"""
                ),
                {"id": deliverable_id, "o": user.org_id},
            )
        )
        .mappings()
        .first()
    )
    if not row:
        return _plain("Not found", 404)
    media_type, label = known
    d = normalize(row["spec"])
    make = {"xlsx": files.to_xlsx, "pdf": files.to_pdf, "pptx": files.to_pptx}[fmt]
    try:
        body = make(d, user.timezone or "UTC")
    except Exception as e:  # noqa: BLE001 - told, as Next.js told it
        log.exception("deliverable.file_failed", format=fmt)
        return _plain(f"The {label} file could not be made: {e}", 500)
    await write_audit(
        session, user.org_id, user.id, user.name, f"Downloaded result as {label}", "run", row["run_id"],
        {"deliverable": deliverable_id, "title": d["title"]},
    )  # fmt: skip
    await session.commit()
    return Response(
        body,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{file_base(d)}.{fmt}"',
            "Cache-Control": "no-store",
        },
    )
