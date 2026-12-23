"""What is kept about MCP servers: the tools each offers and what an admin decided about them, and
each person's own sign-in.

A server is a connection (kind "mcp"; "a2a" for an agent that runs somewhere else, whose one
tool is asking it). Its tools are found when an admin looks for them, and none
can be used before an admin approves it (app/domain/mcp.py). Tokens belong to one person: a run
uses the sign-in of whoever started it and nobody else's, and never one obtained for another
address than the connection has now. Tokens, client secrets and the sign-in in progress are
sealed as every other credential is; nothing here returns one to a browser.
"""

import hashlib
import json
import secrets
from collections.abc import Awaitable, Callable, Iterable
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.domain import mcp
from app.domain.platform_policy import Outside, Policy, matches_host
from app.domain.schedule import to_iso_string
from app.integrations import oauth
from app.integrations.mcp import SignInNeeded
from app.security.crypto import Secret, decrypt, encrypt
from app.security.ssrf import UnsafeUrl, assert_safe_url
from app.tools.catalog import TOOLS, Tool

OFF = "MCP servers are switched off on this installation."
AGENTS_OFF = "Outside agents (A2A) are switched off on this installation."
NOT_ALLOWED = "Your platform administrator has switched off MCP servers."
AGENTS_NOT_ALLOWED = "Your platform administrator has switched off outside agents."
STATE_MINUTES = 10


async def _rows(session: AsyncSession, sql: str, **p: Any) -> list[dict[str, Any]]:
    r = await session.execute(text(sql), p)
    return [dict(m) for m in r.mappings().all()] if getattr(r, "returns_rows", False) else []


async def _one(session: AsyncSession, sql: str, **p: Any) -> dict[str, Any] | None:
    rows = await _rows(session, sql, **p)
    return rows[0] if rows else None


# ── addresses ──────────────────────────────────────────────────────────────────


def _rule(policy: Policy | None, kind: str) -> Outside | None:
    return None if policy is None else policy.a2a if kind == "a2a" else policy.mcp


def off(settings: Settings, kind: str, policy: Policy | None = None) -> str:
    """Why nothing of this kind of connection may be used here at all, or "": the installation's
    settings, then the platform administrators' policy."""
    rule = _rule(policy, kind)
    if kind == "a2a":
        return AGENTS_OFF if not settings.a2a_enabled else AGENTS_NOT_ALLOWED if rule and rule.allow == "off" else ""
    return OFF if not settings.mcp_enabled else NOT_ALLOWED if rule and rule.allow == "off" else ""


def address_check(
    settings: Settings, *, server: bool = False, kind: str = "mcp", policy: Policy | None = None
) -> Callable[[str], Awaitable[None]]:
    """What every address used for an MCP server (or an outside agent, `kind` "a2a") must pass,
    each time it is used: https, on the public internet, and for the server itself on the
    installation's own list when it has one, and allowed by the platform's policy."""
    rule = _rule(policy, kind)
    agent = kind == "a2a"
    private = settings.a2a_allow_private_urls if agent else settings.mcp_allow_private_urls
    allowed = settings.a2a_hosts if agent else settings.mcp_hosts

    async def check(url: str) -> None:
        try:
            parts = urlsplit(url)
            host = (parts.hostname or "").lower().rstrip(".")
        except ValueError:
            raise UnsafeUrl("That is not a web address.") from None
        if not host or parts.scheme not in ("http", "https"):
            raise UnsafeUrl(f"Enter the {'agent' if agent else 'server'}'s web address, starting with https://.")
        if parts.username is not None or parts.password is not None:
            raise UnsafeUrl("Leave the user name and password out of the address.")
        if not private:
            if parts.scheme != "https":
                raise UnsafeUrl("The address must start with https://.")
            await assert_safe_url(url)
        if server and allowed and not any(matches_host(host, h) for h in allowed):
            raise UnsafeUrl(
                f"{host} is not one of the {'agents' if agent else 'MCP servers'} this installation allows."
            )
        if server and rule is not None and not rule.permits(host):
            raise UnsafeUrl(
                f"{host} is not one of the {'outside agents' if agent else 'MCP servers'} your platform administrator "
                "allows."
            )

    return check


# ── tools ──────────────────────────────────────────────────────────────────────

_TOOL = """t.id::text as id, t.connection_id::text as connection_id, t.name, t.tool_id, t.title, t.description,
           t.input_schema, t.annotations, t.digest, t.status, t.effect, t.repeatable, t.offered, t.previous,
           t.rated_at, c.name as connection, c.kind as kind"""


async def tools_by_id(session: AsyncSession, org_id: str, ids: Iterable[str]) -> dict[str, dict[str, Any]]:
    wanted = [i for i in ids if mcp.is_mcp(i)]
    if not wanted:
        return {}
    rows = await _rows(
        session,
        f"""select {_TOOL} from mcp_tools t join connections c on c.id = t.connection_id
             where t.org_id = cast(:o as uuid) and t.tool_id = any(:ids)""",
        o=org_id,
        ids=wanted,
    )
    return {r["tool_id"]: r for r in rows}


async def tools_named(session: AsyncSession, org_id: str, ids: Iterable[Any]) -> dict[str, Tool]:
    """The platform's own tools, and those of `ids` that are this workspace's MCP tools: for
    showing what a tool is called and how risky it is. Asks nothing when there are none."""
    own = await tools_by_id(session, org_id, {i for i in ids if isinstance(i, str)})
    return {**TOOLS, **{k: mcp.as_tool(r) for k, r in own.items()}} if own else TOOLS


async def workspace_tools(session: AsyncSession, org_id: str, connection_id: str | None = None) -> list[dict[str, Any]]:
    return await _rows(
        session,
        f"""select {_TOOL}, u.name as rated_by from mcp_tools t join connections c on c.id = t.connection_id
              left join users u on u.id = t.rated_by
             where t.org_id = cast(:o as uuid)
               and (cast(:c as uuid) is null or t.connection_id = cast(:c as uuid))
             order by c.name, t.title, t.name""",
        o=org_id,
        c=connection_id,
    )


def problem_of(row: dict[str, Any] | None, tool_id: str) -> str:
    """Why an agent cannot use this tool as things stand, or ""."""
    if row is None:
        return f"The tool {tool_id} is not one this workspace has. Take it off the agent."
    name = mcp.label(row["title"], row["connection"])
    if row["status"] == "blocked":
        return f"{name} is blocked: an admin decided that agents may not use it."
    if row["status"] == "changed":
        return f"{name} has changed since it was approved. An admin has to look at it again under Connections."
    if row["status"] != "approved":
        return f"{name} has not been approved yet. An admin can do that under Connections."
    if not row["offered"]:
        return f"{name} is no longer offered by its server."
    return ""


async def store_offered(
    session: AsyncSession, org_id: str, connection: dict[str, Any], found: list[mcp.Offered]
) -> dict[str, int]:
    """Keeps what the server offers now. A tool that is as it was keeps what was decided about it;
    one an admin approved and that has changed waits for the admin again."""
    await session.execute(
        text("select pg_advisory_xact_lock(hashtext('mcp:' || :o))"), {"o": org_id}
    )  # two people looking at once must not give two tools one name
    before = {r["name"]: r for r in await workspace_tools(session, org_id, connection["id"])}
    taken = {
        r["tool_id"]
        for r in await _rows(session, "select tool_id from mcp_tools where org_id = cast(:o as uuid)", o=org_id)
    }
    counts = {"new": 0, "changed": 0, "gone": 0}
    for t in found:
        old = before.get(t.name)
        if old is None:
            tid = mcp.tool_id(connection["name"], connection["id"], t.name, taken, connection.get("kind") or "mcp")
            taken.add(tid)
            await session.execute(
                text(
                    """insert into mcp_tools (org_id, connection_id, name, tool_id, title, description, input_schema,
                                              annotations, digest)
                       values (cast(:o as uuid), cast(:c as uuid), :n, :i, :t, :d, cast(:s as jsonb),
                               cast(:a as jsonb), :g)"""
                ),
                {"o": org_id, "c": connection["id"], "n": t.name, "i": tid, **_described(t)},
            )
            counts["new"] += 1
        elif old["digest"] != t.digest:
            counts["changed"] += await changed(session, org_id, old, t)
        elif not old["offered"]:
            await session.execute(
                text("update mcp_tools set offered = true, seen_at = now() where id = cast(:i as uuid)"),
                {"i": old["id"]},
            )
    names = {t.name for t in found}
    for name, old in before.items():
        if name not in names and old["offered"]:
            await session.execute(
                text("update mcp_tools set offered = false where id = cast(:i as uuid)"), {"i": old["id"]}
            )
            counts["gone"] += 1
    return counts


def _described(t: mcp.Offered) -> dict[str, Any]:
    return {"t": t.title, "d": t.description, "s": json.dumps(t.schema), "a": json.dumps(t.annotations), "g": t.digest}


async def changed(session: AsyncSession, org_id: str, old: dict[str, Any], t: mcp.Offered) -> int:
    """Keeps a tool's new description. What was approved is kept beside it, for the admin to
    compare. 1 when an approval ended with it."""
    r = await _one(
        session,
        """update mcp_tools set title = :t, description = :d, input_schema = cast(:s as jsonb),
                  annotations = cast(:a as jsonb), digest = :g, offered = true, seen_at = now(),
                  previous = case when status = 'approved' then jsonb_build_object('title', title, 'description',
                                       description, 'input_schema', input_schema, 'annotations', annotations)
                                  else previous end,
                  status = case when status = 'approved' then 'changed' else status end
            where id = cast(:i as uuid) and org_id = cast(:o as uuid) and digest = :was
           returning status""",
        i=old["id"],
        o=org_id,
        was=old["digest"],
        **_described(t),
    )
    return 1 if r and r["status"] == "changed" and old["status"] == "approved" else 0


async def rate(
    session: AsyncSession,
    org_id: str,
    row_id: str,
    *,
    user_id: str,
    status: str,
    effect: str | None,
    repeatable: bool,
    digest: str,
) -> dict[str, Any] | None:
    """An admin's decision about a tool as they saw it (`digest`). None: it has changed since."""
    return await _one(
        session,
        """update mcp_tools set status = :s, effect = coalesce(:e, effect), repeatable = :r, previous = null,
                  rated_by = cast(:u as uuid), rated_at = now()
            where id = cast(:i as uuid) and org_id = cast(:o as uuid) and digest = :g
           returning id::text as id, tool_id, title, status, effect, repeatable""",
        i=row_id,
        o=org_id,
        u=user_id,
        s=status,
        e=effect,
        r=repeatable,
        g=digest,
    )


async def ask_again(session: AsyncSession, org_id: str, connection_id: str, *, tools: bool) -> None:
    """The connection is signed in to another way now, so every sign-in to it ends; with `tools`,
    it points somewhere else, and nothing approved about the old server holds for this one."""
    p = {"c": connection_id, "o": org_id}
    if tools:
        await session.execute(
            text(
                """update mcp_tools set status = 'new', previous = null, offered = false, effect = null,
                          repeatable = false
                    where connection_id = cast(:c as uuid) and org_id = cast(:o as uuid) and status <> 'blocked'"""
            ),
            p,
        )
    await session.execute(
        text("delete from oauth_clients where connection_id = cast(:c as uuid) and org_id = cast(:o as uuid)"), p
    )


# ── signing in ─────────────────────────────────────────────────────────────────


def auth_of(connection: dict[str, Any]) -> str:
    """How agents prove who they are to this server: none, token or oauth."""
    how = (connection.get("config") or {}).get("auth")
    return how if how in ("token", "oauth") else "none"


def url_of(connection: dict[str, Any]) -> str:
    return str((connection.get("config") or {}).get("url") or "")


def _seal_client(client: oauth.Client, secret: Secret) -> str | None:
    return encrypt(client.secret, secret) if client.secret else None


async def client_for(
    session: AsyncSession, secret: Secret, org_id: str, connection_id: str, *, url: str, issuer: str, redirect: str
) -> oauth.Client | None:
    """The client kept for this server, when it is still the right one."""
    r = await _one(
        session,
        """select client_id, client_secret_enc, auth_method from oauth_clients
            where connection_id = cast(:c as uuid) and org_id = cast(:o as uuid)
              and url = :u and service ->> 'issuer' = :i and redirect_uri = :r""",
        c=connection_id,
        o=org_id,
        u=url,
        i=issuer,
        r=redirect,
    )
    if r is None:
        return None
    return oauth.Client(
        r["client_id"], decrypt(r["client_secret_enc"], secret) if r["client_secret_enc"] else None, r["auth_method"]
    )


async def keep_client(
    session: AsyncSession,
    secret: Secret,
    org_id: str,
    connection_id: str,
    client: oauth.Client,
    service: oauth.Service,
    *,
    url: str,
    redirect: str,
) -> None:
    """One client for each server. A different one replaces it, and every sign-in made with it."""
    p = {"c": connection_id, "o": org_id, "i": client.client_id}
    await session.execute(
        text(
            """delete from oauth_clients where connection_id = cast(:c as uuid) and org_id = cast(:o as uuid)
                and (client_id <> :i or url <> :u or service ->> 'issuer' <> :s)"""
        ),
        {**p, "u": url, "s": service.issuer},
    )
    await session.execute(
        text(
            """insert into oauth_clients (connection_id, org_id, url, redirect_uri, service, client_id,
                                          client_secret_enc, auth_method)
               values (cast(:c as uuid), cast(:o as uuid), :u, :r, cast(:s as jsonb), :i, :x, :m)
               on conflict (connection_id) do update set service = excluded.service,
                      redirect_uri = excluded.redirect_uri, client_secret_enc = excluded.client_secret_enc,
                      auth_method = excluded.auth_method"""
        ),
        {
            **p,
            "u": url,
            "r": redirect,
            "s": json.dumps(service.stored()),
            "x": _seal_client(client, secret),
            "m": client.method,
        },
    )


def _digest(state: str) -> str:
    return hashlib.sha256(state.encode()).hexdigest()


async def begin(
    session: AsyncSession, secret: Secret, org_id: str, user_id: str, connection_id: str, scope: str | None
) -> tuple[str, str]:
    """A sign-in in progress: its `state` and its PKCE verifier. Only a digest of the state is
    kept; it is good once, for this person, for ten minutes."""
    state, verifier = secrets.token_urlsafe(32), oauth.new_verifier()
    await session.execute(
        text("delete from oauth_states where expires_at < now() and org_id = cast(:o as uuid)"), {"o": org_id}
    )
    await session.execute(
        text(
            f"""insert into oauth_states (state_digest, org_id, user_id, connection_id, verifier_enc, scope, expires_at)
                values (:s, cast(:o as uuid), cast(:u as uuid), cast(:c as uuid), :v, :p,
                        now() + interval '{STATE_MINUTES} minutes')"""
        ),
        {
            "s": _digest(state),
            "o": org_id,
            "u": user_id,
            "c": connection_id,
            "v": encrypt(verifier, secret),
            "p": scope,
        },
    )
    return state, verifier


async def finish(session: AsyncSession, secret: Secret, org_id: str, user_id: str, state: str) -> dict[str, Any] | None:
    """Takes a sign-in in progress: it can be taken once, by the person who began it."""
    r = await _one(
        session,
        """delete from oauth_states where state_digest = :s and org_id = cast(:o as uuid)
              and user_id = cast(:u as uuid) and expires_at > now()
           returning connection_id::text as connection_id, verifier_enc, scope""",
        s=_digest(state),
        o=org_id,
        u=user_id,
    )
    if r is None:
        return None
    client = await _one(
        session,
        """select o.client_id, o.client_secret_enc, o.auth_method, o.service, o.url, o.redirect_uri, c.name
             from oauth_clients o join connections c on c.id = o.connection_id
            where o.connection_id = cast(:c as uuid) and o.org_id = cast(:o as uuid)""",
        c=r["connection_id"],
        o=org_id,
    )
    if client is None:
        return None
    return {
        "connection_id": r["connection_id"],
        "name": client["name"],
        "url": client["url"],
        "redirect": client["redirect_uri"],
        "verifier": decrypt(r["verifier_enc"], secret),
        "scope": r["scope"],
        "service": oauth.Service.of(client["service"]),
        "client": _client(client, secret),
    }


def _client(r: dict[str, Any], secret: Secret) -> oauth.Client:
    return oauth.Client(
        r["client_id"], decrypt(r["client_secret_enc"], secret) if r["client_secret_enc"] else None, r["auth_method"]
    )


async def keep_tokens(
    session: AsyncSession,
    secret: Secret,
    org_id: str,
    user_id: str,
    connection_id: str,
    t: oauth.Tokens,
    asked: str | None,
) -> None:
    await session.execute(
        text(
            """insert into oauth_tokens (org_id, connection_id, user_id, access_enc, refresh_enc, expires_at, scope)
               values (cast(:o as uuid), cast(:c as uuid), cast(:u as uuid), :a, :r,
                       now() + make_interval(secs => cast(:e as double precision)), :s)
               on conflict (connection_id, user_id) do update set access_enc = excluded.access_enc,
                      refresh_enc = excluded.refresh_enc, expires_at = excluded.expires_at, scope = excluded.scope,
                      wanted_scope = null, updated_at = now()"""
        ),
        {
            "o": org_id,
            "c": connection_id,
            "u": user_id,
            "a": encrypt(t.access, secret),
            "r": encrypt(t.refresh, secret) if t.refresh else None,
            "e": t.expires_in,
            "s": t.scope or asked,
        },
    )


# A person's sign-in, only while they belong to the workspace and the server is where it was.
_MINE = """from oauth_tokens t join oauth_clients o on o.connection_id = t.connection_id
              join connections c on c.id = t.connection_id
             where t.connection_id = cast(:c as uuid) and t.user_id = cast(:u as uuid)
               and t.org_id = cast(:o as uuid) and o.url = c.config ->> 'url'
               and exists (select 1 from memberships m where m.org_id = t.org_id and m.user_id = t.user_id)"""


async def sign_in_of(session: AsyncSession, org_id: str, user_id: str, connection_id: str) -> dict[str, Any] | None:
    """Whether this person is signed in, and until when. Never the tokens."""
    r = await _one(
        session,
        f"""select t.scope, t.wanted_scope, t.expires_at, t.created_at, (t.refresh_enc is not null) as renews,
                   (t.refresh_enc is null and t.expires_at < now()) as ended {_MINE}""",
        c=connection_id,
        u=user_id,
        o=org_id,
    )
    if r is None:
        return None
    return {**r, "expires_at": to_iso_string(r["expires_at"]) if r["expires_at"] else None,
            "created_at": to_iso_string(r["created_at"])}  # fmt: skip


async def access_token(
    session: AsyncSession,
    http: Any,
    settings: Settings,
    *,
    org_id: str,
    user_id: str,
    connection: dict[str, Any],
    refused: str | None = None,
) -> str:
    """This person's token for the server, renewed when it is about to run out or when the server
    has just refused it (`refused`). The row is locked meanwhile: a renewal can be used once, so
    two runs of one person must not both make it."""
    secret = settings.secrets
    who = {"c": connection["id"], "u": user_id, "o": org_id}
    r = await _one(
        session,
        f"""select t.access_enc, t.refresh_enc, t.scope, (t.expires_at < now() + interval '60 seconds') as ending,
                   (t.expires_at < now()) as ended, o.service, o.client_id, o.client_secret_enc, o.auth_method
            {_MINE} for update of t""",
        **who,
    )
    if r is None:
        raise SignInNeeded(sign_in_first(connection["name"]))
    access = decrypt(r["access_enc"], secret)
    if refused is None and not r["ending"]:
        return access
    if refused is not None and refused != access:
        return access  # renewed by another run since
    if not r["refresh_enc"]:
        if refused is None and not r["ended"]:
            return access
        raise SignInNeeded(sign_in_again(connection["name"]))
    try:
        t = await oauth.refresh(
            http,
            oauth.Service.of(r["service"]),
            _client(r, secret),
            address_check(settings),
            decrypt(r["refresh_enc"], secret),
        )
    except oauth.SignInLost:
        await forget(session, org_id, user_id, connection["id"])
        raise SignInNeeded(sign_in_again(connection["name"])) from None
    await session.execute(
        text(
            """update oauth_tokens set access_enc = :a, refresh_enc = coalesce(:r, refresh_enc),
                      expires_at = now() + make_interval(secs => cast(:e as double precision)),
                      scope = coalesce(:s, scope), updated_at = now()
                where connection_id = cast(:c as uuid) and user_id = cast(:u as uuid) and org_id = cast(:o as uuid)"""
        ),
        {
            **who,
            "a": encrypt(t.access, secret),
            "r": encrypt(t.refresh, secret) if t.refresh else None,
            "e": t.expires_in,
            "s": t.scope,
        },
    )
    return t.access


def sign_in_first(name: str) -> str:
    return (
        f"Sign in to {name} first: open Connections, choose {name} and sign in. An agent uses the sign-in of the "
        "person who started it, or of its owner when it runs on a schedule."
    )


def sign_in_again(name: str) -> str:
    return f"Your sign-in to {name} has ended. Open Connections, choose {name} and sign in again."


async def wants_more(session: AsyncSession, org_id: str, user_id: str, connection_id: str, scope: str | None) -> None:
    """The server asked for more permission: the next sign-in asks for it."""
    if scope:
        await session.execute(
            text(
                """update oauth_tokens set wanted_scope = :s where connection_id = cast(:c as uuid)
                    and user_id = cast(:u as uuid) and org_id = cast(:o as uuid)"""
            ),
            {"s": scope[:2000], "c": connection_id, "u": user_id, "o": org_id},
        )


async def forget(session: AsyncSession, org_id: str, user_id: str, connection_id: str) -> None:
    await session.execute(
        text(
            """delete from oauth_tokens where connection_id = cast(:c as uuid) and user_id = cast(:u as uuid)
                and org_id = cast(:o as uuid)"""
        ),
        {"c": connection_id, "u": user_id, "o": org_id},
    )


async def sign_out(
    session: AsyncSession, http: Any, settings: Settings, org_id: str, user_id: str, connection_id: str
) -> bool:
    """Forgets this person's sign-in, and tells the sign-in service. True when there was one."""
    r = await _one(
        session,
        """delete from oauth_tokens t using oauth_clients o
            where o.connection_id = t.connection_id and t.connection_id = cast(:c as uuid)
              and t.user_id = cast(:u as uuid) and t.org_id = cast(:o as uuid)
           returning t.access_enc, t.refresh_enc, o.service, o.client_id, o.client_secret_enc, o.auth_method""",
        c=connection_id,
        u=user_id,
        o=org_id,
    )
    if r is None:
        return False
    await session.commit()
    secret = settings.secrets
    token = decrypt(r["refresh_enc"] or r["access_enc"], secret)
    await oauth.revoke(http, oauth.Service.of(r["service"]), _client(r, secret), address_check(settings), token)
    return True
