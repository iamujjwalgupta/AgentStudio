"""The files runs wrote, for showing them first: on the run's page and in the
conversation, as the deliverable, rather than as names mentioned in an answer.

A file is a run's when documents.run_id names it (files written since migration 0004),
or when one of the run's own write_file steps produced it (earlier ones).
"""

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.schedule import to_iso_string

# Formats people open as documents come first: they are the deliverable.
PRIMARY = ("docx", "pdf", "xlsx", "pptx")


def _ext(name: str) -> str:
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def order_key(f: dict[str, Any]) -> tuple[int, str]:
    ext = f["ext"]
    return (PRIMARY.index(ext) if ext in PRIMARY else len(PRIMARY), f["createdAt"])


async def run_outputs(session: AsyncSession, org_id: str, run_ids: list[str]) -> dict[str, list[dict[str, Any]]]:
    """Each run's files, the documents first, each with where to download it."""
    if not run_ids:
        return {}
    rows = (
        (
            await session.execute(
                text(
                    """with written as (
                         select s.run_id, cast(split_part(s.output->>'downloadUrl', '/', 4) as uuid) as doc_id,
                                s.output->>'copiedFrom' as copied_from, s.output->'rowsKept' as rows_kept,
                                s.output->'rowsDropped' as rows_dropped
                           from run_steps s
                          where s.run_id = any(cast(:ids as uuid[])) and s.tool = 'write_file'
                            and coalesce(s.status, '') <> 'error'
                            and s.output->>'downloadUrl' ~ '^/api/documents/[0-9a-f-]{36}$'
                       )
                       select d.id::text as id, d.name, d.size_bytes, d.created_at,
                              coalesce(d.run_id, w.run_id)::text as run_id, w.copied_from, w.rows_kept, w.rows_dropped
                         from documents d left join written w on w.doc_id = d.id
                        where d.org_id = cast(:o as uuid)
                          and (d.run_id = any(cast(:ids as uuid[])) or w.doc_id is not null)"""
                ),
                {"o": org_id, "ids": run_ids},
            )
        )
        .mappings()
        .all()
    )
    out: dict[str, list[dict[str, Any]]] = {r: [] for r in run_ids}
    seen: set[str] = set()
    for r in rows:
        if r["id"] in seen or r["run_id"] not in out:
            continue
        seen.add(r["id"])
        f: dict[str, Any] = {
            "id": r["id"],
            "name": r["name"],
            "ext": _ext(r["name"]),
            "sizeBytes": r["size_bytes"],
            "url": f"/api/documents/{r['id']}",
            "createdAt": to_iso_string(r["created_at"]),
        }
        if r["copied_from"]:
            dropped = r["rows_dropped"] if isinstance(r["rows_dropped"], list) else []
            f["copyOf"] = {"file": r["copied_from"], "rowsKept": r["rows_kept"], "rowsLeftOut": len(dropped)}
        out[r["run_id"]].append(f)
    for files in out.values():
        files.sort(key=order_key)
    return out


__all__ = ["PRIMARY", "run_outputs"]
