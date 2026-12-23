"""Skill download requests: a port of src/lib/skill-downloads.ts.

Only the owner and admins may take a skill out of the workspace as a file. Anyone
else asks, with a reason; an admin approves or rejects; an approval allows exactly
one download, within DOWNLOAD_WINDOW_DAYS, of the skill as it was when approved (the
requester gets what the admin looked at, even if the skill is edited later). Every
step is audited, and admins hear of new requests by email and Slack."""

import json
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.schedule import to_iso_string
from app.domain.skill_package import write_zip
from app.domain.skills import skill_markdown
from app.export.js import text as js_text
from app.export.js import trim
from app.notify import admin_emails, notify
from app.repositories.identity import write_audit
from app.repositories.skill_versions import contents
from app.security.crypto import Secret

DOWNLOAD_WINDOW_DAYS = 7
REASON_MAX = 500


class DownloadRefused(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


async def _one(session: AsyncSession, sql: str, **params: Any) -> dict[str, Any] | None:
    row = (await session.execute(text(sql), params)).mappings().first()
    return dict(row) if row else None


def _times(row: dict[str, Any]) -> dict[str, Any]:
    for k in ("created_at", "decided_at", "expires_at", "downloaded_at"):
        if row.get(k) is not None:
            row[k] = to_iso_string(row[k])
    return row


async def expire_stale(session: AsyncSession, org_id: str) -> None:
    """Approvals nobody used in time lapse. Applied on read, so no scheduler is needed."""
    await session.execute(
        text(
            """update skill_download_requests set status = 'expired'
                where org_id = cast(:o as uuid) and status = 'approved' and expires_at < now()"""
        ),
        {"o": org_id},
    )


async def create_request(
    session: AsyncSession,
    *,
    org_id: str,
    user: dict[str, str],
    skill_id: str | None,
    reason: Any,
    secret: Secret,
    app_url: str,
    http: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    why = trim(js_text(reason if reason is not None else ""))
    if not why:
        raise DownloadRefused(400, "Say why you need the file.")
    if len(why.encode("utf-16-le")) // 2 > REASON_MAX:
        raise DownloadRefused(400, f"Keep the reason under {REASON_MAX} characters.")
    skill = (
        await _one(
            session,
            "select id::text, label, status from skills where id = cast(:i as uuid) and org_id = cast(:o as uuid)",
            i=skill_id,
            o=org_id,
        )
        if skill_id
        else None
    )
    if not skill:
        raise DownloadRefused(404, "Skill not found.")
    await expire_stale(session, org_id)
    open_ = await _one(
        session,
        """select status from skill_download_requests
            where org_id = cast(:o as uuid) and skill_id = cast(:s as uuid) and requested_by = cast(:u as uuid)
              and status in ('pending','approved')
            order by created_at desc limit 1""",
        o=org_id,
        s=skill_id,
        u=user["id"],
    )
    if open_ and open_["status"] == "pending":
        raise DownloadRefused(409, "You already have a request waiting for this skill.")
    if open_ and open_["status"] == "approved":
        raise DownloadRefused(409, "Your request is already approved — download it from the Skills page.")
    request = await _one(
        session,
        """insert into skill_download_requests (org_id, skill_id, skill_label, requested_by, requested_by_name, reason)
           values (cast(:o as uuid), cast(:s as uuid), :l, cast(:u as uuid), :n, :r)
           returning id::text, status, created_at""",
        o=org_id,
        s=skill_id,
        l=skill["label"],
        u=user["id"],
        n=user["name"],
        r=why,
    )
    assert request is not None
    await write_audit(
        session, org_id, user["id"], user["name"], "Requested a skill download", "skill", skill_id,
        {"label": skill["label"], "reason": why, "requestId": request["id"]},
    )  # fmt: skip
    await session.commit()
    link = f"\n\nReview it: {app_url.rstrip('/')}/approvals" if app_url else ""
    await notify(
        session,
        secret,
        org_id,
        event="skill_download_requested",
        subject=f'{user["name"]} asked to download the skill "{skill["label"]}"',
        body=f'{user["name"]} would like to download "{skill["label"]}" as a file.\n\nReason: {why}{link}',
        to=await admin_emails(session, org_id),
        entity_id=request["id"],
        http=http,
    )
    return _times(request)


async def list_requests(session: AsyncSession, org_id: str, which: str) -> list[dict[str, Any]]:
    """The admin queue: pending requests (oldest first), or the recent decided ones."""
    await expire_stale(session, org_id)
    pending = which == "pending"
    status = "r.status = 'pending'" if pending else "r.status <> 'pending'"
    order = "r.created_at asc" if pending else "coalesce(r.decided_at, r.created_at) desc"
    rows = (
        (
            await session.execute(
                text(
                    f"""select r.id::text, r.skill_id::text, r.skill_label, r.requested_by_name, r.reason, r.status,
                               r.created_at, r.decided_by_name, r.decided_at, r.decision_note, r.expires_at,
                               r.downloaded_at, s.status as skill_status
                          from skill_download_requests r
                          left join skills s on s.id = r.skill_id
                         where r.org_id = cast(:o as uuid) and {status}
                         order by {order}
                         limit 100"""
                ),
                {"o": org_id},
            )
        )
        .mappings()
        .all()
    )
    return [_times(dict(r)) for r in rows]


async def my_latest_requests(session: AsyncSession, org_id: str, user_id: str) -> dict[str, dict[str, Any]]:
    """Each skill's latest request by this person, for the Skills page."""
    await expire_stale(session, org_id)
    rows = (
        (
            await session.execute(
                text(
                    """select distinct on (skill_id) skill_id::text, id::text, status, expires_at, decision_note,
                              decided_by_name
                         from skill_download_requests
                        where org_id = cast(:o as uuid) and requested_by = cast(:u as uuid) and skill_id is not null
                        order by skill_id, created_at desc"""
                ),
                {"o": org_id, "u": user_id},
            )
        )
        .mappings()
        .all()
    )
    return {r["skill_id"]: _times(dict(r)) for r in rows}


async def decide_request(
    session: AsyncSession,
    *,
    org_id: str,
    admin: dict[str, str],
    request_id: str | None,
    decision: str,
    note: str,
    secret: Secret,
    app_url: str,
    http: httpx.AsyncClient | None = None,
) -> None:
    req = (
        await _one(
            session,
            """select r.id::text, r.skill_id::text, r.skill_label, r.status, r.requested_by::text,
                      r.requested_by_name, us.email as requester_email
                 from skill_download_requests r join users us on us.id = r.requested_by
                where r.id = cast(:i as uuid) and r.org_id = cast(:o as uuid)""",
            i=request_id,
            o=org_id,
        )
        if request_id
        else None
    )
    if not req:
        raise DownloadRefused(404, "Request not found.")
    if req["status"] != "pending":
        raise DownloadRefused(409, "This request has already been decided.")
    if req["requested_by"] == admin["id"]:
        raise DownloadRefused(403, "Someone else has to decide your own request.")
    snapshot = None
    if decision == "approved":
        # What the admin approves is the skill as it stands now; that is what gets downloaded.
        snapshot = (
            await _one(
                session,
                """select k.name, k.label, k.description, k.instructions, v.extra, v.files
                     from skills k left join skill_versions v on v.skill_id = k.id and v.version = k.version
                    where k.id = cast(:s as uuid) and k.org_id = cast(:o as uuid)""",
                s=req["skill_id"],
                o=org_id,
            )
            if req["skill_id"]
            else None
        )
        if not snapshot:
            raise DownloadRefused(409, "That skill no longer exists, so there is nothing to approve.")
    updated = await _one(
        session,
        """update skill_download_requests
              set status = :d, decided_by = cast(:a as uuid), decided_by_name = :an, decided_at = now(),
                  decision_note = :note, snapshot = cast(:snap as jsonb),
                  expires_at = case when :d = 'approved' then now() + make_interval(days => :days) end
            where id = cast(:i as uuid) and org_id = cast(:o as uuid) and status = 'pending'
            returning id""",
        d=decision,
        a=admin["id"],
        an=admin["name"],
        note=note or None,
        snap=json.dumps(snapshot) if snapshot else None,
        days=DOWNLOAD_WINDOW_DAYS,
        i=request_id,
        o=org_id,
    )
    if not updated:
        raise DownloadRefused(409, "This request has already been decided.")
    await write_audit(
        session, org_id, admin["id"], admin["name"],
        "Approved a skill download" if decision == "approved" else "Rejected a skill download",
        "skill", req["skill_id"],
        {"label": req["skill_label"], "requestedBy": req["requested_by_name"], "requestId": request_id, "note": note},
    )  # fmt: skip
    await session.commit()
    link = f"\n\n{app_url.rstrip('/')}/skills" if app_url else ""
    approved = decision == "approved"
    if approved:
        body = (
            f"{admin['name']} approved your request. You can download it once from the Skills page "
            f"within {DOWNLOAD_WINDOW_DAYS} days." + (f"\n\nNote: {note}" if note else "") + link
        )
    else:
        body = f"{admin['name']} did not approve your request." + (f"\n\nReason: {note}" if note else "")
    await notify(
        session,
        secret,
        org_id,
        event="skill_download_decided",
        subject=f'Your download of "{req["skill_label"]}" was {"approved" if approved else "not approved"}',
        body=body,
        to=[req["requester_email"]] if req["requester_email"] else [],
        entity_id=request_id,
        http=http,
    )


async def consume_download(
    session: AsyncSession, *, org_id: str, user: dict[str, str], request_id: str | None
) -> tuple[str, str | bytes]:
    """The one download an approval allows: one conditional update, so two clicks
    (or two tabs) cannot both get the file. Returns (filename, markdown),
    or a .zip when the skill has files."""
    await expire_stale(session, org_id)
    claimed = (
        await _one(
            session,
            """update skill_download_requests set status = 'downloaded', downloaded_at = now()
                where id = cast(:i as uuid) and org_id = cast(:o as uuid) and requested_by = cast(:u as uuid)
                  and status = 'approved' and expires_at > now()
                returning skill_id::text, skill_label, snapshot""",
            i=request_id,
            o=org_id,
            u=user["id"],
        )
        if request_id
        else None
    )
    if not claimed:
        r = (
            await _one(
                session,
                """select status from skill_download_requests
                    where id = cast(:i as uuid) and org_id = cast(:o as uuid) and requested_by = cast(:u as uuid)""",
                i=request_id,
                o=org_id,
                u=user["id"],
            )
            if request_id
            else None
        )
        await session.commit()  # the expiry above
        why = {
            "downloaded": "This approval has already been used. Request the download again if you need it.",
            "expired": f"This approval expired after {DOWNLOAD_WINDOW_DAYS} days. Request the download again.",
            "pending": "This request is still waiting for an admin.",
            "rejected": "This request was not approved.",
        }
        if not r:
            raise DownloadRefused(404, "Request not found.")
        raise DownloadRefused(409, why.get(r["status"], "This download is not available."))
    await write_audit(
        session, org_id, user["id"], user["name"], "Downloaded a skill (approved)", "skill", claimed["skill_id"],
        {"label": claimed["skill_label"], "requestId": request_id},
    )  # fmt: skip
    snap = claimed["snapshot"] or {}
    if snap.get("files"):
        return f"{snap['name']}.zip", write_zip(snap, await contents(session, org_id, snap["files"]))
    return f"{snap.get('name') or 'skill'}.md", skill_markdown(snap)
