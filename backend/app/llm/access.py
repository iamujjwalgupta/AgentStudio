"""Where a provider's key and model come from: a port of geminiAccess, engineAccess,
assertModelUrl and the workspace-key access in src/lib/models.ts, with their
messages. The keys are the workspace's AI model connections (and, for Gemini, the
server's GEMINI_API_KEY as a fallback)."""

from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.providers import PROVIDER_LABEL
from app.export.js import text as js_text
from app.export.js import trim
from app.repositories.platform import policy
from app.repositories.workspace_key import DEFAULT_MODEL, GEMINI_MODEL
from app.security.crypto import Secret, decrypt
from app.security.ssrf import UnsafeUrl, assert_safe_url

NO_GEMINI_KEY = "No Gemini key is available to this workspace. An admin can add one under Connections."
GEMINI_MODELS = ("gemini-2.5-pro", "gemini-2.5-flash", "gemini-2.5-flash-lite")


class AccessError(Exception):
    """A key that cannot be used, in words for whoever is running the agent."""


@dataclass
class Access:
    engine: str
    api_key: str
    model: str
    source: str  # "connection" | "environment"
    base_url: str | None = None  # OpenAI family: where requests go; Azure: the deployment URL
    api_version: str | None = None  # Azure OpenAI
    connection_id: str | None = None


@dataclass
class Keys:
    """What access needs from the app: the secret that unlocks stored keys, the
    server's own Gemini key, and whether private model addresses are allowed."""

    secret: Secret
    server_gemini_key: str = ""
    allow_private_model_urls: bool = False


def _no_key(engine: str) -> str:
    label = PROVIDER_LABEL[engine]
    return (
        f"This agent runs on {label}, and the workspace has no {label} key. An admin can add one under Connections, "
        "or choose another provider in the builder."
    )


def _trim_slash(u: Any) -> str:
    return trim(js_text(u or "")).rstrip("/")


def _encode_component(s: str) -> str:
    """encodeURIComponent."""
    return quote(s, safe="-_.!~*'()")


async def assert_model_url(url: str, keys: Keys) -> None:
    """An address an admin typed for a model service may not point inside the network
    the app runs in, unless ALLOW_PRIVATE_MODEL_URLS is set (a self-hosted model)."""
    if keys.allow_private_model_urls:
        return
    try:
        await assert_safe_url(url)
    except UnsafeUrl as e:
        raise AccessError(
            f"The model service address is not allowed: {e}. For a self-hosted model on a private address, "
            "the platform admin can set ALLOW_PRIVATE_MODEL_URLS=true."
        ) from None


async def _row(session: AsyncSession, sql: str, **params: Any) -> dict[str, Any] | None:
    r = (await session.execute(text(sql), params)).mappings().first()
    return dict(r) if r else None


async def _allowed(session: AsyncSession, a: Access) -> Access:
    """The access, unless the platform's policy rules its provider or model out."""
    why = (await policy(session)).refuses_model(a.engine, a.model)
    if why:
        raise AccessError(why)
    return a


async def gemini_access(session: AsyncSession, org_id: str, keys: Keys) -> Access:
    """The workspace's Gemini connection, then GEMINI_API_KEY on the server."""
    return await _allowed(session, await _gemini(session, org_id, keys))


async def _gemini(session: AsyncSession, org_id: str, keys: Keys) -> Access:
    row = await _row(
        session,
        "select id::text, config, secret_enc from connections"
        " where org_id = cast(:o as uuid) and kind = 'gemini' limit 1",
        o=org_id,
    )
    from_conn = decrypt(row["secret_enc"], keys.secret) if row and row["secret_enc"] else ""
    if from_conn and row is not None:
        model = trim(js_text((row["config"] or {}).get("model") or "")) or GEMINI_MODEL
        return Access("gemini", from_conn, model, "connection", connection_id=row["id"])
    if keys.server_gemini_key:
        return Access("gemini", keys.server_gemini_key, GEMINI_MODEL, "environment")
    raise AccessError(NO_GEMINI_KEY)


async def engine_access(
    session: AsyncSession,
    org_id: str,
    keys: Keys,
    engine: str = "gemini",
    model: str | None = None,
    connection_id: str | None = None,
) -> Access:
    """The key, and the model to run, for a provider: the agent's own model when this
    provider can take it, else the default set on the key. `connection_id` picks one
    connection among several (OpenAI-compatible)."""
    return await _allowed(session, await _engine(session, org_id, keys, engine, model, connection_id))


async def _engine(
    session: AsyncSession, org_id: str, keys: Keys, engine: str, model: str | None, connection_id: str | None
) -> Access:
    own = trim(model) if model else ""
    if engine == "gemini":
        a = await _gemini(session, org_id, keys)
        if own and own in GEMINI_MODELS:
            a.model = own
        return a
    row = await _row(
        session,
        f"""select id::text, config, secret_enc from connections
             where org_id = cast(:o as uuid) and kind = :k {"and id = cast(:i as uuid)" if connection_id else ""}
             order by created_at limit 1""",
        o=org_id,
        k=engine,
        **({"i": connection_id} if connection_id else {}),
    )
    key = decrypt(row["secret_enc"], keys.secret) if row and row["secret_enc"] else ""
    # A self-hosted OpenAI-compatible service (Ollama) may need no key.
    if not row or (not key and engine != "openai_compatible"):
        raise AccessError(_no_key(engine))
    c = row["config"] or {}
    # A model saved for another provider is not sent here; an OpenAI-compatible
    # service (a proxy) may serve any name.
    own_for_this = (
        own
        if own
        and (
            engine == "openai_compatible"
            or (not own.startswith("gemini") and not (engine != "anthropic" and own.startswith("claude")))
        )
        else ""
    )
    if engine == "azure_openai":
        endpoint = _trim_slash(c.get("endpoint"))
        if not endpoint or not c.get("deployment"):
            raise AccessError(
                "The Azure OpenAI connection needs its endpoint and deployment. "
                "An admin can complete it under Connections."
            )
        await assert_model_url(endpoint, keys)
        deployment = js_text(c["deployment"])
        return Access(
            engine,
            key,
            deployment,
            "connection",
            base_url=f"{endpoint}/openai/deployments/{_encode_component(deployment)}",
            api_version=js_text(c.get("apiVersion") or "2024-10-21"),
            connection_id=row["id"],
        )
    if engine == "openai_compatible":
        base = _trim_slash(c.get("baseUrl"))
        if not base:
            raise AccessError(
                "The OpenAI-compatible connection needs its address. An admin can complete it under Connections."
            )
        await assert_model_url(base, keys)
        m = own_for_this or trim(js_text(c.get("model") or ""))
        if not m:
            raise AccessError("Choose a model for this agent: the OpenAI-compatible connection has no default model.")
        return Access(engine, key, m, "connection", base_url=base, connection_id=row["id"])
    return Access(
        engine,
        key,
        own_for_this or trim(js_text(c.get("model") or "")) or DEFAULT_MODEL[engine],
        "connection",
        base_url="https://api.openai.com/v1" if engine == "openai" else None,
        connection_id=row["id"],
    )


async def workspace_key_access(session: AsyncSession, org_id: str, key: dict[str, str], keys: Keys) -> Access:
    """Credentials for exactly this workspace key: that connection, or the server's
    Gemini key. Never another."""
    return await _allowed(session, await _workspace_key(session, org_id, key, keys))


async def _workspace_key(session: AsyncSession, org_id: str, key: dict[str, str], keys: Keys) -> Access:
    if key.get("source") == "environment":
        if not keys.server_gemini_key:
            raise AccessError("the server's Gemini key (GEMINI_API_KEY) is no longer set")
        return Access("gemini", keys.server_gemini_key, GEMINI_MODEL, "environment")
    row = await _row(
        session,
        "select id::text, kind, config, secret_enc from connections where id::text = :i and org_id = cast(:o as uuid)",
        i=key.get("connectionId"),
        o=org_id,
    )
    if not row or row["kind"] != key.get("provider"):
        raise AccessError("the chosen connection no longer exists")
    if row["kind"] == "gemini":
        # engine_access would fall back to the server key; the workspace key must not.
        api_key = decrypt(row["secret_enc"], keys.secret) if row["secret_enc"] else ""
        if not api_key:
            raise AccessError("the chosen Gemini connection has no key")
        model = trim(js_text((row["config"] or {}).get("model") or "")) or GEMINI_MODEL
        return Access("gemini", api_key, model, "connection", connection_id=row["id"])
    return await _engine(session, org_id, keys, row["kind"], None, row["id"])
