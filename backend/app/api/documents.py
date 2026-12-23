"""Documents: files people upload for agents to read (the run form's file inputs), and
files agents write. Same paths, rules and answers as the Next.js app
(src/app/api/documents). Another workspace's document reads as not found."""

import asyncio
import re
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse
from starlette.datastructures import UploadFile

from app.api.deps import CurrentUser
from app.domain.schedule import to_iso_string
from app.engine.context import Deps

router = APIRouter(tags=["documents"])


def safe_name(name: str) -> str:
    """The file's own name, with anything but letters, digits, dot, dash, underscore and
    space made an underscore (path.basename(name).replace(/[^\\w.\\- ]+/g, "_"))."""
    base = re.split(r"[\\/]", name)[-1]
    return re.sub(r"[^\w.\- ]+", "_", base, flags=re.ASCII)


@router.get("/documents", operation_id="listDocuments")
async def list_documents(request: Request, user: CurrentUser) -> dict:
    """The workspace's last 100 documents, newest first."""
    rows = await Deps.of(request.app).q(
        """select id::text as id, name, mime, size_bytes, created_at from documents
            where org_id = cast(:o as uuid)
              and not exists (select 1 from runs r where r.id = documents.run_id and r.eval_result_id is not null)
            order by created_at desc limit 100""",
        o=user.org_id,
    )
    return {"documents": [{**r, "created_at": to_iso_string(r["created_at"])} for r in rows]}


@router.post("/documents", operation_id="uploadDocument", response_model=None)
async def upload(request: Request, user: CurrentUser) -> dict | JSONResponse:
    """Upload one file (multipart field "file"). Answers {document: {id, name, size_bytes}}."""
    form = await request.form()
    file = form.get("file")
    if not isinstance(file, UploadFile) or not file.filename:
        return JSONResponse({"error": "Choose a file to upload."}, status_code=400)
    deps = Deps.of(request.app)
    name = safe_name(file.filename)
    folder = deps.storage_root / "uploads" / user.org_id
    target = folder / f"{int(time.time() * 1000)}-{name}"
    data = await file.read()

    def save() -> None:
        folder.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    await asyncio.to_thread(save)
    row = await deps.one(
        """insert into documents (org_id, name, mime, path, size_bytes, uploaded_by)
           values (cast(:o as uuid), :n, :m, :p, :s, cast(:u as uuid)) returning id::text as id, name, size_bytes""",
        o=user.org_id,
        n=name,
        m=file.content_type or "",
        p=str(target),
        s=len(data),
        u=user.id,
    )
    assert row is not None
    await deps.audit(
        user.org_id,
        {"id": user.id, "name": user.name},
        "Uploaded document",
        "document",
        row["id"],
        {"name": name, "bytes": len(data)},
    )
    return {"document": row}


def _is_uuid(v: str) -> bool:
    try:
        uuid.UUID(v)
    except ValueError:
        return False
    return True


@router.get("/documents/{document_id}", operation_id="downloadDocument", response_model=None)
async def download(document_id: str, request: Request, user: CurrentUser) -> Any:
    """The file itself, as an attachment."""
    deps = Deps.of(request.app)
    doc = (
        await deps.one(
            "select name, mime, path from documents where id = cast(:d as uuid) and org_id = cast(:o as uuid)",
            d=document_id,
            o=user.org_id,
        )
        if _is_uuid(document_id)
        else None
    )
    path: Path | None = deps.settings.stored_path(doc["path"]) if doc else None
    if doc is None or path is None or not await asyncio.to_thread(path.is_file):
        return JSONResponse({"error": "Not found"}, status_code=404)
    mime = doc["mime"] if doc["mime"] and doc["mime"] != "generated" else "application/octet-stream"
    # The name as given, and also in RFC 5987 form for names that are not plain ASCII.
    plain = doc["name"].encode("ascii", "replace").decode().replace('"', "_")
    return FileResponse(
        path,
        media_type=mime,
        headers={"content-disposition": f"attachment; filename=\"{plain}\"; filename*=UTF-8''{quote(doc['name'])}"},
    )
