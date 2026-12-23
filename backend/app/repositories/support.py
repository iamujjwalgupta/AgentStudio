"""Leave for the platform's administrators to read a workspace's runs.

They run the installation and see who has a workspace and what it spends, never what is in it.
To look into a run they ask, saying why; the workspace's owner decides, for a time, and can end it
at any moment. Asking, deciding and each run opened are in the workspace's own audit trail.
"""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.schedule import to_iso_string
from app.repositories.identity import write_audit
from app.repositories.platform import write_platform_audit

HOURS = (1, 24, 168)
_COLUMNS = """id::text as id, status, reason, requested_by::text as requested_by, requested_by_name, created_at,
              decided_by_name, decided_at, expires_at"""


def _out(r: Any) -> dict[str, Any]:
    over = r["status"] == "approved" and r["expires_at"] <= datetime.now(UTC)
    iso = lambda k: to_iso_string(r[k]) if r[k] else None  # noqa: E731
    return {
        "id": r["id"],
        "status": "expired" if over else r["status"],
        "reason": r["reason"],
        "requestedBy": r["requested_by_name"],
        "createdAt": iso("created_at"),
        "decidedBy": r["decided_by_name"],
        "decidedAt": iso("decided_at"),
        "expiresAt": iso("expires_at"),
    }


async def of_workspace(session: AsyncSession, org_id: str) -> list[dict[str, Any]]:
    rows = await session.execute(
        text(
            f"select {_COLUMNS} from support_access where org_id = cast(:o as uuid) order by created_at desc limit 50"
        ),
        {"o": org_id},
    )
    return [_out(r) for r in rows.mappings()]


async def ask(session: AsyncSession, org: tuple[str, str], actor: dict[str, Any], reason: str) -> bool:
    """False when this administrator already has a request waiting or approved there."""
    row = await session.execute(
        text(
            """insert into support_access (org_id, reason, requested_by, requested_by_name)
               select cast(:o as uuid), :r, cast(:u as uuid), :n
                where not exists (select 1 from support_access where org_id = cast(:o as uuid)
                                   and requested_by = cast(:u as uuid)
                                   and (status = 'requested' or (status = 'approved' and expires_at > now())))
               returning id"""
        ),
        {"o": org[0], "r": reason, "u": actor["id"], "n": actor["name"]},
    )
    if not row.first():
        return False
    await _tell_both(session, org, actor, "Asked to read the workspace's runs", {"reason": reason})
    return True


async def _tell_both(
    session: AsyncSession, org: tuple[str, str], actor: dict[str, Any], action: str, detail: dict[str, Any]
) -> None:
    await write_audit(session, org[0], actor["id"], actor["name"], action, "org", org[0], detail)
    await write_platform_audit(session, actor, action, "support", None, org=org, detail=detail)


async def decide(
    session: AsyncSession, org: tuple[str, str], request_id: str, action: str, hours: int, actor: dict[str, Any]
) -> bool:
    status = {"approve": "approved", "decline": "declined", "end": "ended"}[action]
    row = (
        await session.execute(
            text(
                """update support_access
                      set status = :s, decided_by = cast(:u as uuid), decided_by_name = :n, decided_at = now(),
                          expires_at = case when :s = 'approved' then now() + make_interval(hours => :h) else now() end
                    where id = cast(:i as uuid) and org_id = cast(:o as uuid) and status = :from
                      and (:s <> 'ended' or expires_at > now())
                    returning requested_by_name, reason"""
            ),
            {
                "s": status, "u": actor["id"], "n": actor["name"], "h": hours, "i": request_id, "o": org[0],
                "from": "approved" if action == "end" else "requested",
            },
        )
    ).first()  # fmt: skip
    if not row:
        return False
    said = {
        "approve": "Let the platform administrator read runs",
        "decline": "Refused the platform administrator's request to read runs",
        "end": "Ended the platform administrator's leave to read runs",
    }[action]
    detail = {"for": row.requested_by_name, "reason": row.reason, **({"hours": hours} if action == "approve" else {})}
    await _tell_both(session, org, actor, said, detail)
    return True


async def leave_of(session: AsyncSession, org_id: str, user_id: str) -> dict[str, Any] | None:
    """The leave this administrator, and no other, has to read the workspace's runs now."""
    row = (
        (
            await session.execute(
                text(
                    f"""select {_COLUMNS} from support_access
                         where org_id = cast(:o as uuid) and requested_by = cast(:u as uuid) and status = 'approved'
                           and expires_at > now() order by expires_at desc limit 1"""
                ),
                {"o": org_id, "u": user_id},
            )
        )
        .mappings()
        .first()
    )
    return _out(row) if row else None
