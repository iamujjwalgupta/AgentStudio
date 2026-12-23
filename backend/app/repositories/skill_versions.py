"""The releases of a skill, and the files in them (migration 0017).

A release is never changed. Agents use the row in `skills`, which is the latest one; every change
to it goes through `record`, in the same transaction."""

import hashlib
import json
from collections.abc import Iterable, Mapping
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.schedule import to_iso_string
from app.domain.skill_package import check_files, check_listing

OUTSIDE = "Changed outside the version history"
_CONTENT = ("name", "label", "description", "instructions")


async def _one(session: AsyncSession, sql: str, **params: Any) -> dict[str, Any] | None:
    row = (await session.execute(text(sql), params)).mappings().first()
    return dict(row) if row else None


async def _latest(session: AsyncSession, org_id: str, skill_id: str) -> dict[str, Any] | None:
    return await _one(
        session,
        """select version, name, label, description, instructions, extra, files from skill_versions
            where skill_id = cast(:s as uuid) and org_id = cast(:o as uuid) order by version desc limit 1""",
        s=skill_id,
        o=org_id,
    )


async def record(
    session: AsyncSession,
    org_id: str,
    skill_id: str,
    user_id: str | None,
    note: str = "",
    *,
    extra: dict[str, Any] | None = None,
    files: Mapping[str, bytes] | list[dict[str, Any]] | None = None,
) -> int:
    """The skill as its row is now, as a new release; its number. Front matter and files not given
    stay as they were; `files` may be another release's own list. Nothing new is made when nothing
    changed."""
    # Held until the transaction ends, so two people saving at once get two numbers.
    row = await _one(
        session,
        """select name, label, description, instructions, version from skills
            where id = cast(:s as uuid) and org_id = cast(:o as uuid) for update""",
        s=skill_id,
        o=org_id,
    )
    assert row is not None
    last = await _latest(session, org_id, skill_id)
    listed = (last or {}).get("files") or []
    if isinstance(files, list):
        listed = files
    elif files is not None:
        listed = await _store(session, org_id, files)
    kept = (last or {}).get("extra") or {} if extra is None else extra
    if last and all(row[k] == last[k] for k in _CONTENT) and listed == last["files"] and kept == last["extra"]:
        number = last["version"]
    else:
        number = (last["version"] if last else 0) + 1
        await session.execute(
            text(
                """insert into skill_versions (org_id, skill_id, version, name, label, description, instructions,
                                               extra, files, note, created_by)
                   values (cast(:o as uuid), cast(:s as uuid), :v, :name, :label, :description, :instructions,
                           cast(:extra as jsonb), cast(:files as jsonb), :note, cast(:u as uuid))"""
            ),
            {
                "o": org_id,
                "s": skill_id,
                "v": number,
                **{k: row[k] for k in _CONTENT},
                "extra": json.dumps(kept),
                "files": json.dumps(listed),
                "note": "" if not last and note == OUTSIDE else note[:500],
                "u": user_id,
            },
        )
    if row["version"] != number:
        await session.execute(
            text("update skills set version = :v where id = cast(:s as uuid) and org_id = cast(:o as uuid)"),
            {"v": number, "s": skill_id, "o": org_id},
        )
    return number


async def change_files(
    session: AsyncSession, org_id: str, skill_id: str, add: Mapping[str, bytes], remove: Iterable[str] = ()
) -> list[dict[str, Any]]:
    """The latest release's list of files with these added or replaced, and those taken out."""
    last = await _latest(session, org_id, skill_id)
    add = check_files(add)
    gone = {*remove, *add}
    kept = [f for f in (last or {}).get("files") or [] if f["path"] not in gone]
    return check_listing([*kept, *await _store(session, org_id, add)])


async def _blobs_lock(session: AsyncSession, org_id: str) -> None:
    """So that a content being stored again is not removed as unused at the same moment."""
    await session.execute(text("select pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": f"skill_blobs:{org_id}"})


async def _store(session: AsyncSession, org_id: str, files: Mapping[str, bytes]) -> list[dict[str, Any]]:
    listed: list[dict[str, Any]] = []
    if files:
        await _blobs_lock(session, org_id)
    for path, content in sorted(files.items()):
        digest = hashlib.sha256(content).hexdigest()
        await session.execute(
            text(
                """insert into skill_blobs (org_id, sha256, content) values (cast(:o as uuid), :d, :c)
                   on conflict (org_id, sha256) do nothing"""
            ),
            {"o": org_id, "d": digest, "c": content},
        )
        listed.append({"path": path, "sha256": digest, "size": len(content)})
    return listed


async def history(session: AsyncSession, org_id: str, skill_id: str) -> list[dict[str, Any]]:
    rows = await session.execute(
        text(
            """select v.version, v.label, v.note, v.created_at, u.name as author,
                      jsonb_array_length(v.files) as files, length(v.instructions) as length
                 from skill_versions v left join users u on u.id = v.created_by
                where v.skill_id = cast(:s as uuid) and v.org_id = cast(:o as uuid) order by v.version desc"""
        ),
        {"s": skill_id, "o": org_id},
    )
    return [{**r, "created_at": to_iso_string(r["created_at"])} for r in rows.mappings()]


async def version(session: AsyncSession, org_id: str, skill_id: str, number: int) -> dict[str, Any] | None:
    return await _one(
        session,
        """select version, name, label, description, instructions, extra, files, note from skill_versions
            where skill_id = cast(:s as uuid) and org_id = cast(:o as uuid) and version = :v""",
        s=skill_id,
        o=org_id,
        v=number,
    )


async def content(session: AsyncSession, org_id: str, digest: str) -> bytes | None:
    row = await _one(
        session,
        "select content from skill_blobs where org_id = cast(:o as uuid) and sha256 = :d",
        o=org_id,
        d=digest,
    )
    return bytes(row["content"]) if row else None


async def contents(session: AsyncSession, org_id: str, files: list[dict[str, Any]]) -> dict[str, bytes]:
    """path -> content, for a version's list of files."""
    rows = await session.execute(
        text("select sha256, content from skill_blobs where org_id = cast(:o as uuid) and sha256 = any(:d)"),
        {"o": org_id, "d": [f["sha256"] for f in files]},
    )
    held = {r[0]: bytes(r[1]) for r in rows}
    return {f["path"]: held[f["sha256"]] for f in files if f["sha256"] in held}


async def forget_unused(session: AsyncSession, org_id: str) -> None:
    """Removes file contents no release has any more, after a skill was deleted. A copy that was
    approved and not yet taken still needs its own."""
    await _blobs_lock(session, org_id)
    await session.execute(
        text(
            """delete from skill_blobs b where b.org_id = cast(:o as uuid) and not exists (
                 select 1 from skill_versions v cross join lateral jsonb_array_elements(v.files) f
                  where v.org_id = b.org_id and f ->> 'sha256' = b.sha256)
                 and not exists (
                 select 1 from skill_download_requests r cross join lateral jsonb_array_elements(
                          case when jsonb_typeof(r.snapshot -> 'files') = 'array' then r.snapshot -> 'files'
                               else '[]'::jsonb end) f
                  where r.org_id = b.org_id and r.status = 'approved' and f ->> 'sha256' = b.sha256)"""
        ),
        {"o": org_id},
    )
