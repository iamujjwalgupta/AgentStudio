"""The workspace AI key: the one model key the platform's own drafting runs on (an
agent from a brief, a skill from a sentence), chosen by a workspace admin. A port of
the workspace-key part of src/lib/models.ts.

Stored on orgs.ai_key: null until first read, {} when none is chosen, else
{"provider":"anthropic","connectionId":"…"} or {"provider":"gemini","source":"environment"}
for the server's own GEMINI_API_KEY.
"""

import json
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.providers import PROVIDER_LABEL, is_provider
from app.export.js import text as js_text

GEMINI_MODEL = "gemini-2.5-flash"
DEFAULT_MODEL = {"gemini": GEMINI_MODEL, "anthropic": "claude-sonnet-5-5", "openai": "gpt-4.1"}
_MODEL_KIND_ORDER = "array['gemini', 'anthropic', 'openai', 'azure_openai', 'openai_compatible']"


async def _one(session: AsyncSession, sql: str, **params: Any) -> dict[str, Any] | None:
    row = (await session.execute(text(sql), params)).mappings().first()
    return dict(row) if row else None


def as_workspace_key(v: Any) -> dict[str, str] | None:
    if not isinstance(v, dict) or not is_provider(v.get("provider")):
        return None
    if v.get("source") == "environment":
        return {"provider": v["provider"], "source": "environment"}
    if isinstance(v.get("connectionId"), str):
        return {"provider": v["provider"], "connectionId": v["connectionId"]}
    return None


async def _seed(session: AsyncSession, org_id: str, server_gemini_key: bool) -> dict[str, str] | None:
    """Before an admin has chosen, a workspace keeps drafting where it did before the
    setting existed: its Gemini key, the server's Gemini key, then its first other
    model key. Recorded once, so from then on only an admin changes it."""
    seed: dict[str, str] | None = None
    gemini = await _one(
        session,
        """select id::text from connections where org_id = cast(:o as uuid) and kind = 'gemini'
              and secret_enc is not null order by created_at limit 1""",
        o=org_id,
    )
    if gemini:
        seed = {"provider": "gemini", "connectionId": gemini["id"]}
    elif server_gemini_key:
        seed = {"provider": "gemini", "source": "environment"}
    else:
        other = await _one(
            session,
            """select id::text, kind from connections
                where org_id = cast(:o as uuid) and kind in ('anthropic', 'openai', 'azure_openai', 'openai_compatible')
                  and (secret_enc is not null or kind = 'openai_compatible')
                order by array_position(array['anthropic', 'openai', 'azure_openai', 'openai_compatible'], kind),
                         created_at
                limit 1""",
            o=org_id,
        )
        if other:
            seed = {"provider": other["kind"], "connectionId": other["id"]}
    # Only the first reader seeds; a concurrent one takes what was written.
    row = await _one(
        session,
        "update orgs set ai_key = cast(:k as jsonb) where id = cast(:o as uuid) and ai_key is null returning ai_key",
        o=org_id,
        k=json.dumps(seed or {}),
    )
    if row:
        return as_workspace_key(row["ai_key"])
    now = await _one(session, "select ai_key from orgs where id = cast(:o as uuid)", o=org_id)
    return as_workspace_key(now["ai_key"] if now else None)


async def workspace_key(session: AsyncSession, org_id: str, *, server_gemini_key: bool) -> dict[str, str] | None:
    """The key an admin chose (or the one it was seeded with), or None. The first read
    of a workspace that has never had one records the seed: callers commit."""
    row = await _one(session, "select ai_key from orgs where id = cast(:o as uuid)", o=org_id)
    if row and row["ai_key"] is None:
        return await _seed(session, org_id, server_gemini_key)
    return as_workspace_key(row["ai_key"] if row else None)


async def set_workspace_key(session: AsyncSession, org_id: str, key: dict[str, str]) -> None:
    await session.execute(
        text("update orgs set ai_key = cast(:k as jsonb) where id = cast(:o as uuid)"),
        {"o": org_id, "k": json.dumps(key)},
    )


async def workspace_key_options(session: AsyncSession, org_id: str, *, server_gemini_key: bool) -> list[dict[str, str]]:
    """The keys an admin can choose from: the server's Gemini key when set, and each
    usable model connection."""
    out: list[dict[str, str]] = []
    if server_gemini_key:
        label = "Server Gemini key (GEMINI_API_KEY)"
        out.append({"value": "env", "provider": "gemini", "label": label, "model": GEMINI_MODEL})
    rows = (
        (
            await session.execute(
                text(
                    f"""select id::text, name, kind, config from connections
                         where org_id = cast(:o as uuid)
                           and kind in ('gemini', 'anthropic', 'openai', 'azure_openai', 'openai_compatible')
                           and (secret_enc is not null or kind = 'openai_compatible')
                         order by array_position({_MODEL_KIND_ORDER}, kind), created_at"""
                ),
                {"o": org_id},
            )
        )
        .mappings()
        .all()
    )
    for r in rows:
        kind, c = r["kind"], r["config"] or {}
        model = (
            (c.get("deployment") or "") if kind == "azure_openai" else (c.get("model") or DEFAULT_MODEL.get(kind) or "")
        )
        label = f"{PROVIDER_LABEL[kind]} · {r['name']}"
        out.append({"value": r["id"], "provider": kind, "label": label, "model": js_text(model)})
    return out


async def workspace_key_for(
    session: AsyncSession, org_id: str, value: str, *, server_gemini_key: bool
) -> dict[str, str] | None:
    """The key an option value stands for, or None when it is not one of this
    workspace's model keys."""
    if value == "env":
        return {"provider": "gemini", "source": "environment"} if server_gemini_key else None
    row = await _one(
        session,
        """select id::text, kind from connections where id::text = :v and org_id = cast(:o as uuid)
              and kind in ('gemini', 'anthropic', 'openai', 'azure_openai', 'openai_compatible')""",
        v=value,
        o=org_id,
    )
    return {"provider": row["kind"], "connectionId": row["id"]} if row else None


def value_of(key: dict[str, str] | None) -> str:
    """The option value a key stands for: "env" or its connection id."""
    if not key:
        return ""
    return "env" if key.get("source") == "environment" else key.get("connectionId", "")
