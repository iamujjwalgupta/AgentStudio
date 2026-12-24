"""Tells people what the app needs them to know: a port of src/lib/notify.ts.

Delivery uses the workspace's own SMTP and Slack connections (the same ones agents
use), so nothing new has to be configured. Two rules hold throughout:

1. A delivery failure never fails the thing it reports. A share must not fail
   because the mail server was down.
2. Every attempt is recorded in `notifications`, including the ones skipped for
   want of a connection, so a notification that never arrived can be explained.
3. In a staging drill (app/staging/sink.py) nothing is sent by SMTP, nor by a client of
   its own: the notice is kept as a file and recorded as skipped.
"""

import asyncio
import smtplib
from email.message import EmailMessage
from typing import Any, Literal

import httpx
import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.security.crypto import Secret, decrypt
from app.security.ssrf import outside_client
from app.staging import sink

log = structlog.get_logger()

Event = Literal[
    "approval_waiting",
    "run_failed",
    "share_received",
    "invitation",
    "spend_cap",
    "needs_attention",
    "skill_download_requested",
    "skill_download_decided",
]
Channel = Literal["email", "slack"]

# What a workspace hears about unless it says otherwise.
DEFAULTS: dict[str, list[Channel]] = {
    "approval_waiting": ["email", "slack"],
    "run_failed": ["email", "slack"],
    "share_received": ["email"],
    "invitation": ["email"],
    "spend_cap": ["email", "slack"],
    "needs_attention": ["email", "slack"],
    "skill_download_requested": ["email", "slack"],
    "skill_download_decided": ["email"],
}

SMTP_TIMEOUT = 20
SLACK_TIMEOUT = 10
DRILL_KEPT = "Staging drill: kept as a file, not sent."


async def _channels_for(session: AsyncSession, org_id: str, event: str) -> list[Channel]:
    prefs = (
        await session.execute(text("select notify from orgs where id = cast(:o as uuid)"), {"o": org_id})
    ).scalar_one_or_none()
    configured = prefs.get(event) if isinstance(prefs, dict) else None
    if isinstance(configured, list):
        return [c for c in configured if c in ("email", "slack")]
    return DEFAULTS[event]


async def _log(
    session: AsyncSession,
    org_id: str,
    event: str,
    channel: Channel,
    status: str,
    detail: str,
    recipient: str,
    subject: str,
    entity_id: str | None,
) -> None:
    try:
        async with session.begin_nested():
            await session.execute(
                text(
                    """insert into notifications (org_id, event, channel, recipient, subject, status, detail, entity_id)
                       values (cast(:o as uuid), :e, :c, :r, :s, :st, :d, :id)"""
                ),
                {
                    "o": org_id,
                    "e": event,
                    "c": channel,
                    "r": recipient,
                    "s": subject,
                    "st": status,
                    "d": detail[:500],
                    "id": entity_id,
                },
            )
    except Exception:  # noqa: BLE001 - the log is not worth failing over either
        log.warning("notification_log_failed", event=event, channel=channel)


async def _connection(session: AsyncSession, org_id: str, kind: str) -> dict[str, Any] | None:
    row = (
        (
            await session.execute(
                text(
                    "select name, config, secret_enc from connections"
                    " where org_id = cast(:o as uuid) and kind = :k limit 1"
                ),
                {"o": org_id, "k": kind},
            )
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


def _send_mail(config: dict[str, Any], password: str, to: list[str], subject: str, body: str) -> None:
    """As nodemailer: implicit TLS when `secure`, otherwise STARTTLS when the server offers it."""
    if sink.armed():  # a staging drill: never by SMTP, whoever calls
        sink.keep("email", to=to, subject=subject, body=body)
        return
    host, port = str(config.get("host") or ""), int(config.get("port") or 587)
    user = config.get("user") or ""
    msg = EmailMessage()
    msg["From"] = config.get("from") or user
    msg["To"] = ", ".join(to)
    msg["Subject"] = subject
    msg.set_content(body)
    smtp: smtplib.SMTP
    if config.get("secure"):
        smtp = smtplib.SMTP_SSL(host, port, timeout=SMTP_TIMEOUT)
    else:
        smtp = smtplib.SMTP(host, port, timeout=SMTP_TIMEOUT)
        smtp.ehlo()
        if smtp.has_extn("starttls"):
            smtp.starttls()
            smtp.ehlo()
    with smtp:
        if user:
            smtp.login(user, password)
        smtp.send_message(msg)


async def _send_email(
    session: AsyncSession,
    secret: Secret,
    org_id: str,
    event: str,
    subject: str,
    body: str,
    to: list[str],
    entity_id: str | None,
) -> None:
    c = await _connection(session, org_id, "smtp")
    who = ", ".join(to)
    if not c:
        return await _log(
            session,
            org_id,
            event,
            "email",
            "skipped",
            "No email connection in this workspace.",
            who,
            subject,
            entity_id,
        )
    if not to:
        return await _log(session, org_id, event, "email", "skipped", "Nobody to send to.", "", subject, entity_id)
    config = c["config"] if isinstance(c["config"], dict) else {}
    password = decrypt(c["secret_enc"], secret) if c["secret_enc"] else ""
    try:
        drill = sink.armed()
        await asyncio.to_thread(_send_mail, config, password, to, subject, body)
        if drill:
            await _log(session, org_id, event, "email", "skipped", DRILL_KEPT, who, subject, entity_id)
        else:
            await _log(session, org_id, event, "email", "sent", "", who, subject, entity_id)
    except Exception as e:  # noqa: BLE001 - recorded, never raised
        await _log(session, org_id, event, "email", "failed", str(e) or type(e).__name__, who, subject, entity_id)


async def _send_slack(
    session: AsyncSession,
    secret: Secret,
    org_id: str,
    event: str,
    subject: str,
    body: str,
    entity_id: str | None,
    http: httpx.AsyncClient | None = None,
) -> None:
    c = await _connection(session, org_id, "slack")
    if not c or not c["secret_enc"]:
        return await _log(
            session, org_id, event, "slack", "skipped", "No Slack connection in this workspace.", "", subject, entity_id
        )
    config = c["config"] if isinstance(c["config"], dict) else {}
    where = config.get("channel") or c["name"]
    try:
        url = decrypt(c["secret_enc"], secret)
        payload = {"text": f"*{subject}*\n{body}"}
        if http is not None:
            res = await http.post(url, json=payload, timeout=SLACK_TIMEOUT)
        elif sink.armed():  # a staging drill, and no drill client to send through: kept
            sink.keep("slack", to=where, subject=subject, body=body)
            return await _log(session, org_id, event, "slack", "skipped", DRILL_KEPT, where, subject, entity_id)
        else:
            async with outside_client(timeout=SLACK_TIMEOUT) as client:
                res = await client.post(url, json=payload)
        if res.status_code >= 400:
            raise RuntimeError(res.text or f"HTTP {res.status_code}")
        await _log(session, org_id, event, "slack", "sent", "", where, subject, entity_id)
    except Exception as e:  # noqa: BLE001 - recorded, never raised
        await _log(session, org_id, event, "slack", "failed", str(e) or type(e).__name__, where, subject, entity_id)


async def notify(
    session: AsyncSession,
    secret: Secret,
    org_id: str,
    *,
    event: Event,
    subject: str,
    body: str,
    to: list[str] | None = None,
    entity_id: str | None = None,
    http: httpx.AsyncClient | None = None,
) -> None:
    """Send a notification. Never raises: callers are reporting something that has
    already happened, and must not be derailed by how it is announced. `secret` is
    AUTH_SECRET, which unlocks the stored SMTP password and Slack webhook; `http` is the
    app's outbound client, when the caller has it."""
    try:
        channels = await _channels_for(session, org_id, event)
        if "email" in channels:
            await _send_email(session, secret, org_id, event, subject, body, to or [], entity_id)
        if "slack" in channels:
            await _send_slack(session, secret, org_id, event, subject, body, entity_id, http)
    except Exception:  # noqa: BLE001 - deliberately swallowed: see the contract above
        log.warning("notify_failed", event=event)


async def _emails(session: AsyncSession, org_id: str, role: str) -> list[str]:
    rows = await session.execute(
        text(
            """select distinct us.email
                 from memberships m
                 join users us on us.id = m.user_id
                 join orgs o on o.id = m.org_id
                where m.org_id = cast(:o as uuid) and (m.role = :r or o.owner_id = m.user_id)"""
        ),
        {"o": org_id, "r": role},
    )
    return [r[0] for r in rows.all()]


async def admin_emails(session: AsyncSession, org_id: str) -> list[str]:
    """The owner and admins: who decides skill download requests."""
    return await _emails(session, org_id, "admin")


async def approver_emails(session: AsyncSession, org_id: str) -> list[str]:
    """The owner and approvers: who hears about usage limits and held actions."""
    return await _emails(session, org_id, "approver")
