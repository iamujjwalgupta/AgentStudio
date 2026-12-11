"""Proving a connection works before an agent depends on it: a port of the test in
src/app/api/connections/[id]/route.ts, kind by kind, with its messages.

These reach out to whatever the connection points at, as in Next.js: data
connections are usually on private networks, so only AI model addresses are
checked (app.llm.access.assert_model_url). Messaging tests post a real message.

Where a test fails inside a library (a database driver, the mail client), the
detail is that library's own words, so it can read differently from Node's.
"""

import asyncio
import base64
import smtplib
import ssl
from typing import Any

import asyncpg
import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.connection_types import MODEL_KINDS
from app.export.js import number
from app.integrations.redis_store import test_redis
from app.integrations.s3 import test_s3
from app.llm.access import AccessError, Keys, engine_access
from app.llm.calls import gemini_key_check, test_model_key
from app.staging import sink

TEST_MESSAGE = "Agent Studio connection test — you can ignore this."


async def _postgres(secret: str) -> dict[str, Any]:
    conn = await asyncpg.connect(dsn=secret, timeout=8)
    try:
        r = await conn.fetchrow(
            """select current_database() as db, count(*)::int as tables
                 from information_schema.tables where table_schema not in ('pg_catalog','information_schema')"""
        )
    finally:
        await conn.close()
    assert r is not None
    return {"ok": True, "detail": f"Connected to {r['db']} · {r['tables']} tables visible"}


async def _http(http: httpx.AsyncClient, config: dict[str, Any], secret: str) -> dict[str, Any]:
    raw = str(config.get("baseUrl") or "")
    base = raw[:-1] if raw.endswith("/") else raw
    headers = {"authorization": f"{config.get('authScheme') or 'Bearer'} {secret}"} if secret else {}
    res = await http.get(base + (config.get("testPath") or "/"), headers=headers, timeout=10)
    return {"ok": res.status_code < 500, "detail": f"{base} responded {res.status_code}"}


def _smtp_check(config: dict[str, Any], secret: str) -> None:
    """As nodemailer's verify(): connect (TLS from the start when `secure`), upgrade
    with STARTTLS when offered, and log in when there is a user."""
    host = str(config.get("host") or "")
    port = int(number(config.get("port") or 587))
    ctx = ssl.create_default_context()
    client: smtplib.SMTP = (
        smtplib.SMTP_SSL(host, port, timeout=30, context=ctx)
        if config.get("secure")
        else smtplib.SMTP(host, port, timeout=30)
    )
    try:
        client.ehlo()
        if not config.get("secure") and client.has_extn("starttls"):
            client.starttls(context=ctx)
            client.ehlo()
        if config.get("user"):
            client.login(str(config["user"]), secret)
    finally:
        try:
            client.quit()
        except smtplib.SMTPException:
            client.close()


async def _gemini(http: httpx.AsyncClient, secret: str) -> dict[str, Any]:
    res = await gemini_key_check(http, secret)
    if res.is_success:
        return {"ok": True, "detail": "Key accepted by Google Gemini"}
    rejected = res.status_code in (400, 403)
    return {
        "ok": False,
        "detail": "The API key was rejected." if rejected else f"Gemini returned HTTP {res.status_code}",
    }


async def _webhook(http: httpx.AsyncClient, url: str, body: dict[str, Any], posted: str) -> dict[str, Any]:
    res = await http.post(url, json=body, timeout=10)
    if res.is_success:
        return {"ok": True, "detail": posted}
    return {"ok": False, "detail": res.text or f"HTTP {res.status_code}"}


async def _jira(http: httpx.AsyncClient, config: dict[str, Any], secret: str) -> dict[str, Any]:
    raw = str(config.get("host") or "")
    host = raw[:-1] if raw.endswith("/") else raw
    email = str(config.get("email") or "")
    auth = base64.b64encode(f"{email}:{secret}".encode()).decode()
    res = await http.get(
        f"{host}/rest/api/3/myself",
        headers={"authorization": f"Basic {auth}", "accept": "application/json"},
        timeout=10,
    )
    if res.is_success:
        try:
            data = res.json()
        except ValueError:
            data = {}
        return {"ok": True, "detail": f"Jira connected as {data.get('displayName') or email}"}
    return {"ok": False, "detail": f"Jira rejected credentials (HTTP {res.status_code})"}


async def _github(http: httpx.AsyncClient, config: dict[str, Any], secret: str) -> dict[str, Any]:
    repo = str(config.get("repo") or "").strip()
    url = f"https://api.github.com/repos/{repo}" if repo else "https://api.github.com/user"
    res = await http.get(
        url,
        headers={
            "authorization": f"Bearer {secret}",
            "user-agent": "Agent-Studio",
            "accept": "application/vnd.github.v3+json",
        },
        timeout=10,
    )
    try:
        data = res.json()
    except ValueError:
        data = {}
    if res.is_success:
        return {
            "ok": True,
            "detail": f"GitHub connected · {data.get('full_name') or data.get('login') or 'Token valid'}",
        }
    return {"ok": False, "detail": data.get("message") or f"GitHub returned HTTP {res.status_code}"}


async def test_connection(
    session: AsyncSession, http: httpx.AsyncClient, keys: Keys, org_id: str, conn: dict[str, Any], secret: str
) -> dict[str, Any]:
    """{ok, detail} for one connection. Never raises: a failure is a result."""
    kind, config = conn["kind"], conn["config"] or {}
    try:
        if kind == "postgres":
            return await _postgres(secret)
        if kind == "http":
            return await _http(http, config, secret)
        if kind == "slack":
            return await _webhook(http, secret, {"text": TEST_MESSAGE}, "Test message posted")
        if kind == "smtp":
            if sink.armed():  # a staging drill: no connection to a real mail server
                return {"ok": True, "detail": "Staging drill: the mail server was not contacted"}
            try:
                await asyncio.to_thread(_smtp_check, config, secret)
            except smtplib.SMTPResponseException as e:
                # In the mail server's words, as nodemailer puts them: "Invalid login: 535 …".
                said = e.smtp_error.decode("utf-8", "replace") if isinstance(e.smtp_error, bytes) else str(e.smtp_error)
                lead = "Invalid login: " if isinstance(e, smtplib.SMTPAuthenticationError) else ""
                return {"ok": False, "detail": f"{lead}{e.smtp_code} {said}"}
            return {"ok": True, "detail": f"{config.get('host')} accepted the credentials"}
        if kind == "gemini":
            return await _gemini(http, secret)
        if kind in MODEL_KINDS:
            # The same path an agent run takes, so a pass here means agents can use it.
            access = await engine_access(session, org_id, keys, kind, None, conn["id"])
            return await test_model_key(http, access)
        if kind == "msteams":
            card = {
                "@type": "MessageCard",
                "@context": "http://schema.org/extensions",
                "summary": "Agent Studio Connection Test",
                "text": TEST_MESSAGE,
            }
            return await _webhook(http, secret, card, "Test message posted to Teams")
        if kind == "s3":
            return await test_s3(http, config, secret)
        if kind == "jira":
            return await _jira(http, config, secret)
        if kind == "github":
            return await _github(http, config, secret)
        if kind == "redis":
            return await test_redis(config, secret)
        return {"ok": True, "detail": "Nothing to test for this type."}
    except AccessError as e:
        return {"ok": False, "detail": str(e)}
    except Exception as e:  # noqa: BLE001 - reported to the person testing, as in Next.js
        return {"ok": False, "detail": str(e) or type(e).__name__}
