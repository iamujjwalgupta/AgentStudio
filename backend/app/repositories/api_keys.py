"""Workspace API keys: a port of src/app/api/api-keys and the key-making part of
src/lib/api-keys.ts. Listing a workspace's keys (never the keys themselves),
creating one, and revoking one. Same rules, words and audit entries as the
Next.js app.

Using a key to start an agent (`Authorization: Bearer as_live_…`) belongs to the
run engine, which is still in the Next.js app; it reads the same table, so keys
made here work there."""

import hashlib
import re
import secrets
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.schedule import to_iso_string
from app.export.js import slice16, trim
from app.export.js import text as js_text
from app.repositories.identity import write_audit

PREFIX = "as_live_"
ADMINS_ONLY = "Only workspace admins can manage API keys."
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)


class KeyRefused(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def generate_key() -> dict[str, str]:
    """`as_live_` and 32 random characters. Only the SHA-256 is stored, so a key is
    shown once and never recovered; its first characters stay readable so people
    can tell their keys apart."""
    key = PREFIX + secrets.token_urlsafe(24)
    return {"key": key, "prefix": key[: len(PREFIX) + 4], "hash": hash_key(key)}


def _iso(row: dict[str, Any], *keys: str) -> dict[str, Any]:
    for k in keys:
        if row.get(k) is not None:
            row[k] = to_iso_string(row[k])
    return row


async def list_keys(session: AsyncSession, org_id: str) -> dict[str, Any]:
    """The workspace's keys, live ones first, and its agents (not retired) for
    choosing what a key may run."""
    keys = (
        (
            await session.execute(
                text(
                    """select k.id::text, k.name, k.prefix, k.agent_ids::text[] as agent_ids, k.created_by_name,
                              k.created_at, k.last_used_at, k.revoked_at,
                              (select count(*)::int from runs r where r.api_key_id = k.id) as runs
                         from api_keys k where k.org_id = cast(:o as uuid)
                        order by k.revoked_at is not null, k.created_at desc"""
                ),
                {"o": org_id},
            )
        )
        .mappings()
        .all()
    )
    agents = (
        (
            await session.execute(
                text(
                    """select id::text, name, status, published_ver from agents
                        where org_id = cast(:o as uuid) and status <> 'retired' order by name"""
                ),
                {"o": org_id},
            )
        )
        .mappings()
        .all()
    )
    return {
        "keys": [_iso(dict(k), "created_at", "last_used_at", "revoked_at") for k in keys],
        "agents": [dict(a) for a in agents],
    }


async def create_key(
    session: AsyncSession, *, org_id: str, user_id: str, user_name: str, name: Any, agent_ids: Any
) -> dict[str, Any]:
    """`agent_ids` None (or anything but a list) means every agent in the workspace;
    a list means only those, and only this workspace's. The key is in the answer and
    nowhere else, ever."""
    label = slice16(trim(js_text(name if name is not None else "")), 80)
    if not label:
        raise KeyRefused(400, "Give the key a name, such as the application that will use it.")

    allowed: list[str] | None = None
    if isinstance(agent_ids, list):
        # Next.js passed anything id-shaped to the database, where a malformed one
        # failed; only well-formed ids can match an agent, so only those are asked.
        wanted = [x for x in agent_ids if isinstance(x, str) and _UUID.fullmatch(x)]
        rows = (
            (
                await session.execute(
                    text(
                        "select id::text from agents where org_id = cast(:o as uuid) and id = any(cast(:ids as uuid[]))"
                    ),
                    {"o": org_id, "ids": wanted},
                )
            )
            .scalars()
            .all()
            if wanted
            else []
        )
        if not rows:
            raise KeyRefused(400, "Choose at least one agent, or allow all agents.")
        allowed = list(rows)

    made = generate_key()
    row = (
        (
            await session.execute(
                text(
                    """insert into api_keys (org_id, name, prefix, key_hash, agent_ids, created_by, created_by_name)
                       values (cast(:o as uuid), :n, :p, :h, cast(:a as uuid[]), cast(:u as uuid), :un)
                       returning id::text"""
                ),
                {
                    "o": org_id,
                    "n": label,
                    "p": made["prefix"],
                    "h": made["hash"],
                    "a": allowed,
                    "u": user_id,
                    "un": user_name,
                },
            )
        )
        .mappings()
        .one()
    )
    await write_audit(
        session, org_id, user_id, user_name, "Created API key", "api_key", row["id"],
        {"name": label, "prefix": made["prefix"], "agents": len(allowed) if allowed is not None else "all"},
    )  # fmt: skip
    return {"id": row["id"], "name": label, "prefix": made["prefix"], "key": made["key"], "agentIds": allowed}


async def revoke_key(session: AsyncSession, *, org_id: str, user_id: str, user_name: str, key_id: str | None) -> None:
    """Calls with it fail from now on; runs it started stay in the record."""
    key = (
        (
            await session.execute(
                text(
                    """update api_keys set revoked_at = now()
                        where id = cast(:i as uuid) and org_id = cast(:o as uuid) and revoked_at is null
                        returning id::text, name, prefix"""
                ),
                {"i": key_id, "o": org_id},
            )
        )
        .mappings()
        .first()
        if key_id
        else None
    )
    if not key:
        raise KeyRefused(404, "That key was not found, or is already revoked.")
    await write_audit(
        session, org_id, user_id, user_name, "Revoked API key", "api_key", key["id"],
        {"name": key["name"], "prefix": key["prefix"]},
    )  # fmt: skip
