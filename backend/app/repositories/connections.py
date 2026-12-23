"""Connections: a port of src/app/api/connections (listing, adding, editing,
removing, a connection's history, and recording a test result). The secret is
encrypted at rest (app.security.crypto, readable by both apps) and never selected
for the browser.

Deliberate differences from the Next.js app:
- Removing a connection that is not there (or another workspace's) is a 404 with
  nothing recorded; Next.js answered ok and wrote an audit entry about nothing.
- A name, secret or config of the wrong JSON type is refused or ignored instead of
  failing with a server error.
- An edit merges the settings it changes into the stored ones in the database, in one
  statement, so a test result recorded at the same moment is not overwritten; a setting sent
  as null is removed. The settings that say whether a call is safe to repeat (REPEAT_SETTINGS)
  are checked, and only owners and admins change them.
"""

import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain import mcp
from app.domain.connection_types import (
    REPEAT_SETTINGS,
    SINGLE_KINDS,
    USABLE_KINDS,
    bad_setting,
    kind_label,
    missing_for,
)
from app.domain.schedule import to_iso_string
from app.export.js import slice16, trim
from app.export.js import text as js_text
from app.repositories.identity import write_audit
from app.security.crypto import Secret, encrypt

IN_USE = "This connection is in use by the workspace. Ask a workspace admin to change or remove it."
IS_WORKSPACE_KEY = (
    "This is the workspace AI key. Choose another key under Workspace AI key first, then remove this one."
)
ADMINS_ONLY = "Only a workspace owner or admin can change whether calls on this connection are safe to repeat."
# Kept by the platform, never taken from a form.
SERVER_KEYS = frozenset({"health", "lastTest"})


def _settings(kind: str, given: dict[str, Any]) -> dict[str, Any]:
    """The settings as stored: the repeat settings trimmed (retries in lower case)."""
    out = dict(given)
    if kind in mcp.KINDS:
        out = {k: v.strip() if isinstance(v, str) else v for k, v in out.items()}
    for k in ("retries", "idempotencyHeader"):
        if isinstance(out.get(k), str):
            out[k] = out[k].strip().lower() if k == "retries" else out[k].strip()
    return out


def _states_repeat(cfg: dict[str, Any]) -> bool:
    """Whether a new connection's settings say any call on it is safe to repeat."""
    return (
        cfg.get("markChanges") is True
        or (isinstance(cfg.get("retries"), str) and cfg["retries"] not in ("", "none"))
        or bool(cfg.get("idempotencyHeader"))
    )


class ConnectionRefused(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


async def _one(session: AsyncSession, sql: str, **params: Any) -> dict[str, Any] | None:
    row = (await session.execute(text(sql), params)).mappings().first()
    return dict(row) if row else None


def _row_out(row: dict[str, Any]) -> dict[str, Any]:
    return {**row, "created_at": to_iso_string(row["created_at"])}


async def list_connections(session: AsyncSession, org_id: str) -> list[dict[str, Any]]:
    """The workspace's connections, newest first, each with the agents it is attached
    to, so nobody removes one without seeing who depends on it."""
    rows = (
        (
            await session.execute(
                text(
                    """select c.id::text, c.name, c.kind, c.config - 'health' as config, c.created_at,
                              (c.secret_enc is not null) as has_secret,
                              (select us.name from users us where us.id = c.created_by) as created_by_name,
                              coalesce((
                                select json_agg(json_build_object('id', a.id, 'name', a.name, 'status', a.status)
                                                order by a.name)
                                  from agents a
                                 where a.org_id = c.org_id
                                   and (a.draft_spec->'sources'
                                       @> jsonb_build_array(jsonb_build_object('connectionId', c.id::text))
                                     -- An outside agent (A2A) in its team.
                                     or exists (select 1 from mcp_tools t where t.connection_id = c.id
                                         and a.draft_spec->'swarm'->'workers'
                                             @> jsonb_build_array(jsonb_build_object('toolId', t.tool_id))))
                              ), '[]'::json) as used_by
                         from connections c
                        where c.org_id = cast(:o as uuid)
                        order by c.created_at desc"""
                ),
                {"o": org_id},
            )
        )
        .mappings()
        .all()
    )
    return [_row_out(dict(r)) for r in rows]


async def add_connection(
    session: AsyncSession,
    *,
    org_id: str,
    user_id: str,
    user_name: str,
    secret_key: Secret,
    name: Any,
    kind: Any,
    config: Any,
    secret: Any,
    can_manage: bool = False,
) -> dict[str, Any]:
    label = trim(name) if isinstance(name, str) else ""
    if not label or not kind:
        raise ConnectionRefused(400, "Give the connection a name and a type.")
    if not isinstance(kind, str) or kind not in USABLE_KINDS:
        raise ConnectionRefused(400, f"“{js_text(kind)}” is not a kind of connection agents can use.")
    given = config if isinstance(config, dict) else {}
    cfg = _settings(kind, {k: v for k, v in given.items() if v is not None and k not in SERVER_KEYS})
    plain = trim(secret) if isinstance(secret, str) else ""
    missing = missing_for(kind, cfg, bool(plain)) or bad_setting(kind, cfg)
    if missing:
        raise ConnectionRefused(400, missing)
    if _states_repeat(cfg) and not can_manage:
        raise ConnectionRefused(403, ADMINS_ONLY)
    if kind in SINGLE_KINDS:
        existing = await _one(
            session,
            "select name from connections where org_id = cast(:o as uuid) and kind = :k",
            o=org_id,
            k=kind,
        )
        if existing:
            raise ConnectionRefused(
                409,
                f"This workspace already has a {kind_label(kind)} key (“{existing['name']}”). Edit that one instead.",
            )
    row = await _one(
        session,
        """insert into connections (org_id, name, kind, config, secret_enc, created_by)
           values (cast(:o as uuid), :n, :k, cast(:c as jsonb), :s, cast(:u as uuid))
           returning id::text, name, kind, config, created_at""",
        o=org_id,
        n=label,
        k=kind,
        c=json.dumps(cfg),
        s=encrypt(plain, secret_key) if plain else None,
        u=user_id,
    )
    assert row is not None
    await write_audit(
        session, org_id, user_id, user_name, "Added connection", "connection", row["id"],
        {"name": label, "kind": kind, **({"repeat": {k: cfg[k] for k in sorted(REPEAT_SETTINGS & cfg.keys())}}
                                         if REPEAT_SETTINGS & cfg.keys() else {})},
    )  # fmt: skip
    return _row_out(row)


async def get_owned(session: AsyncSession, org_id: str, connection_id: str | None) -> dict[str, Any] | None:
    """The connection (with its encrypted secret) if this workspace has it."""
    if connection_id is None:
        return None
    return await _one(
        session,
        """select id::text, name, kind, config, secret_enc from connections
            where id = cast(:i as uuid) and org_id = cast(:o as uuid)""",
        i=connection_id,
        o=org_id,
    )


async def edit_connection(
    session: AsyncSession,
    *,
    conn: dict[str, Any],
    org_id: str,
    user_id: str,
    user_name: str,
    secret_key: Secret,
    name: Any,
    config: Any,
    secret: Any,
    can_manage: bool = False,
) -> dict[str, Any]:
    """In place, so a wrong URL or an expired token is fixed without breaking the
    agents attached. Settings not sent are kept, a setting sent as null is removed, and
    only the old health cache goes. The change is merged into what is stored in one
    statement, so nothing written meanwhile (a test result) is lost. An empty secret keeps
    the stored one, except for an MCP server or outside agent that is now somewhere else or signed in to
    another way: a secret given for one server is never sent to another."""
    given = config if isinstance(config, dict) else {}
    kind = conn["kind"]
    put = _settings(kind, {k: v for k, v in given.items() if v is not None and k not in SERVER_KEYS})
    drop = sorted(k for k, v in given.items() if v is None and k not in SERVER_KEYS)
    before = conn["config"] or {}
    merged = {k: v for k, v in {**before, **put}.items() if k not in drop and k != "health"}
    new_secret = trim(secret) if isinstance(secret, str) and trim(secret) else None
    changed = sorted(k for k in {*put, *drop} if before.get(k) != merged.get(k))
    forget = kind in mcp.KINDS and not new_secret and bool({"url", "auth", "clientId"}.intersection(changed))
    has_secret = bool(new_secret) or (bool(conn["secret_enc"]) and not forget)
    if forget and conn["secret_enc"] and merged.get("auth") == "token":
        raise ConnectionRefused(400, "Paste the access token again: it was given for how this was set up before.")
    # Only what changes is checked: a value stored before these checks, sent back as it was,
    # is kept rather than refused.
    missing = missing_for(kind, merged, has_secret) or bad_setting(kind, {k: put[k] for k in changed if k in put})
    if missing:
        raise ConnectionRefused(400, missing)
    if REPEAT_SETTINGS.intersection(changed) and not can_manage:
        raise ConnectionRefused(403, ADMINS_ONLY)
    row = await _one(
        session,
        """update connections set name = coalesce(nullif(:n, ''), name),
                  config = (coalesce(config, '{}'::jsonb) || cast(:c as jsonb)) - cast(:d as text[]) - 'health',
                  secret_enc = case when :f then null else coalesce(:s, secret_enc) end
            where id = cast(:i as uuid) and org_id = cast(:o as uuid)
            returning id::text, name, kind, config, created_at""",
        i=conn["id"],
        o=org_id,
        n=trim(js_text(name if name is not None else "")),
        c=json.dumps(put),
        d=drop,
        s=encrypt(new_secret, secret_key) if new_secret else None,
        f=forget,
    )
    assert row is not None
    repeat = {k: merged.get(k) for k in changed if k in REPEAT_SETTINGS}
    await write_audit(
        session, org_id, user_id, user_name, "Edited connection", "connection", conn["id"],
        {"name": row["name"], "kind": row["kind"], "secretReplaced": bool(new_secret), "changed": changed,
         **({"repeat": repeat} if repeat else {})},
    )  # fmt: skip
    return _row_out(row)


async def remove_connection(
    session: AsyncSession, *, org_id: str, user_id: str, user_name: str, connection_id: str | None
) -> None:
    gone = (
        await _one(
            session,
            "delete from connections where id = cast(:i as uuid) and org_id = cast(:o as uuid) returning name, kind",
            i=connection_id,
            o=org_id,
        )
        if connection_id
        else None
    )
    if not gone:
        raise ConnectionRefused(404, "Not found")
    await write_audit(
        session, org_id, user_id, user_name, "Removed connection", "connection", connection_id,
        {"name": gone["name"], "kind": gone["kind"]},
    )  # fmt: skip


async def history(session: AsyncSession, org_id: str, connection_id: str) -> list[dict[str, Any]]:
    """Who added, edited and tested it, and when: the last 25 entries."""
    rows = (
        (
            await session.execute(
                text(
                    """select action, actor_name, detail, at from audit_events
                        where org_id = cast(:o as uuid) and entity = 'connection' and entity_id = :i
                        order by at desc limit 25"""
                ),
                {"o": org_id, "i": connection_id},
            )
        )
        .mappings()
        .all()
    )
    return [{**dict(r), "at": to_iso_string(r["at"])} for r in rows]


async def record_test(
    session: AsyncSession, *, org_id: str, user_id: str, user_name: str, connection_id: str, ok: bool, detail: Any
) -> None:
    """Keeps the result on the connection (config.lastTest) and in the audit trail, so
    "last tested" survives a reload and shows who tested it."""
    last = {
        "ok": ok,
        "detail": slice16(js_text(detail if detail is not None else ""), 300),
        "at": to_iso_string(datetime.now(UTC)),
        "by": user_name,
    }
    await session.execute(
        text(
            """update connections
                  set config = coalesce(config, '{}'::jsonb) || jsonb_build_object('lastTest', cast(:t as jsonb))
                where id = cast(:i as uuid) and org_id = cast(:o as uuid)"""
        ),
        {"i": connection_id, "o": org_id, "t": json.dumps(last)},
    )
    await write_audit(
        session, org_id, user_id, user_name,
        "Tested connection: working" if ok else "Tested connection: failed", "connection", connection_id,
        {"detail": last["detail"]},
    )  # fmt: skip
