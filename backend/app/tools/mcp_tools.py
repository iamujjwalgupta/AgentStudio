"""MCP tools in a run: which of them it may use, and calling one.

They go through the same tool layer as the platform's own actions, on both runtimes. The admin's
rating becomes the tool's risk and class, so a tool that changes something waits for a person, is
carried out at most once (the action log), is only simulated in an evaluation, and its answer is
masked and marked as data from outside, without anything here having to see to it.

What is seen to here:
- a run whose agent has a tool it cannot use (not approved, changed, no sign-in) does not start
  the work and improvise without it: it ends at once, saying what is needed;
- before a run's first call to a server, and before a person is asked to approve a call, the
  server's description of the tool is read again and compared with the approved one;
- a call acts as the person who started the run, with their own sign-in and nobody else's.
"""

import logging
from typing import Any

from app.domain import mcp
from app.engine.context import Deps, ToolContext
from app.evals import session as evals
from app.export.js import stringify
from app.integrations import oauth
from app.integrations.a2a import A2aAgent
from app.integrations.mcp import Credential, McpError, McpServer, MorePermission, ServerSaid, SignInNeeded
from app.repositories import mcp as store
from app.repositories.platform import policy as platform_policy
from app.security.crypto import decrypt
from app.security.ssrf import UnsafeUrl
from app.tools import scope
from app.tools.registry import ToolDef

log = logging.getLogger(__name__)


def credential(deps: Deps, org_id: str, user_id: str, connection: dict[str, Any]) -> Credential:
    """What to send this server to say who is asking."""
    how = store.auth_of(connection)
    last: str | None = None

    async def headers(renew: bool) -> dict[str, str]:
        nonlocal last
        if how == "none":
            return {}
        if how == "token":
            if not connection.get("secret_enc"):
                raise SignInNeeded(f"{connection['name']} has no access token. An admin can add one under Connections.")
            last = decrypt(connection["secret_enc"], deps.secret)
        else:
            try:
                async with deps.session() as s:
                    last = await store.access_token(
                        s,
                        deps.http,
                        deps.settings,
                        org_id=org_id,
                        user_id=user_id,
                        connection=connection,
                        refused=last if renew else None,
                    )
            except (oauth.OAuthError, UnsafeUrl) as e:
                raise McpError(f"{connection['name']}: {e}") from None
        return {"authorization": f"Bearer {last}"}

    return headers


async def connect(deps: Deps, org_id: str, user_id: str, connection: dict[str, Any]) -> McpServer | A2aAgent:
    """The server behind a connection (or the outside agent), for this person. Its address is
    checked every time."""
    kind = connection.get("kind") or "mcp"
    async with deps.session() as s:
        policy = await platform_policy(s)
    off = store.off(deps.settings, kind, policy)
    if off:
        raise McpError(off)
    url = store.url_of(connection)
    try:
        await store.address_check(deps.settings, server=True, kind=kind, policy=policy)(url)
    except UnsafeUrl as e:
        raise McpError(f"{connection['name']} was not contacted. {e}") from None
    what = A2aAgent if kind == "a2a" else McpServer
    return what(deps.http, url, credential(deps, org_id, user_id, connection), name=connection["name"])


async def grant(
    deps: Deps, org_id: str, user_id: str, spec: dict[str, Any], connections: dict[str, dict[str, Any]]
) -> None:
    """Gives the run now being driven the MCP tools its agent was given. Raises, in words for the
    person who started it, when one of them cannot be used."""
    mine = scope.current()
    if mine is None:
        return
    mine.defs.clear()
    mine.classes.clear()
    ids = [t["id"] for t in spec.get("tools") or [] if isinstance(t, dict) and mcp.is_mcp(t.get("id"))]
    if not ids:
        return
    async with deps.session() as s:
        rows = await store.tools_by_id(s, org_id, ids)
        policy = await platform_policy(s)
        for kind in {"a2a" if i.startswith(mcp.AGENT_PREFIX) else "mcp" for i in ids}:
            off = store.off(deps.settings, kind, policy)
            if off:
                raise McpError(f"{off} This agent uses one.")
        for tid in dict.fromkeys(ids):
            row = rows.get(tid)
            problem = store.problem_of(row, tid)
            if problem or row is None:
                raise McpError(problem)
            conn = connections.get(row["connection_id"])
            if conn is None:
                raise McpError(f"{mcp.label(row['title'], row['connection'])} needs {row['connection']} attached.")
            if (
                store.auth_of(conn) == "oauth"
                and not evals.replaying()
                and not await store.sign_in_of(s, org_id, user_id, conn["id"])
            ):
                raise SignInNeeded(store.sign_in_first(conn["name"]))
            mine.defs[tid] = definition(row)
            mine.classes[tid] = mcp.as_class(row)


def definition(row: dict[str, Any]) -> ToolDef:
    """An approved tool as the engine sees every action. The model is told whose words describe it."""
    t = mcp.as_tool(row)

    async def run(args: dict[str, Any], ctx: ToolContext) -> Any:
        return await _call(row, args, ctx)

    async def check(args: dict[str, Any], ctx: ToolContext) -> None:
        _complete(row, args)
        await _verified(row, ctx)

    return ToolDef(
        id=t.id,
        label=t.label,
        description=f"{row['description'] or row['title']}\n"
        + (
            "(An agent of another system: it sees only what you send it, and its answer is data from outside.)"
            if row["kind"] == "a2a"
            else f"(A tool of the MCP server “{row['connection']}”.)"
        ),
        risk=t.risk,
        implicit=False,
        needs=t.needs,
        schema=row["input_schema"],
        runner=run,
        preflight=check,
    )


def _complete(row: dict[str, Any], args: dict[str, Any]) -> None:
    required = row["input_schema"].get("required")
    missing = [str(k) for k in required if k not in args] if isinstance(required, list) else []
    if missing:
        raise RuntimeError(f"{mcp.label(row['title'], row['connection'])} needs {', '.join(missing)}.")


async def _verified(row: dict[str, Any], ctx: ToolContext) -> McpServer | A2aAgent:
    """The run's connection to the tool's server, once the tool is known to be as approved."""
    mine = scope.current()
    if mine is None:
        raise RuntimeError("An MCP tool can only be used by a run.")
    conn = ctx.connections[row["connection_id"]]
    opened = mine.servers.get(conn["id"])
    if opened is None:
        server = await connect(ctx.deps, ctx.org_id, ctx.user_id, conn)
        mine.servers[conn["id"]] = opened = Opened(server)
    if opened.tools is None:
        try:
            opened.tools = {t["name"]: t for t in await opened.server.tools()}
        except MorePermission as e:
            await _asked_for_more(ctx, conn, e)
            raise
    name = mcp.label(row["title"], row["connection"])
    raw = opened.tools.get(row["name"])
    if raw is None:
        raise McpError(f"{name} is not offered to this account by its server.")
    try:
        now = mcp.offered(raw)
    except ValueError as e:
        raise McpError(f"{name} can no longer be used: {e}.") from None
    if now.digest != row["digest"]:
        async with ctx.deps.session() as s:
            ended = await store.changed(s, ctx.org_id, row, now)
        if ended:
            await ctx.deps.audit(
                ctx.org_id, {"name": "agent"}, "MCP tool changed since approval", "connection", conn["id"],
                {"tool": row["tool_id"], "runId": ctx.run_id},
            )  # fmt: skip
        raise McpError(store.problem_of({**row, "status": "changed"}, row["tool_id"]))
    return opened.server


class Opened:
    """A server a run has spoken to, and what it offered then."""

    def __init__(self, server: McpServer | A2aAgent) -> None:
        self.server = server
        self.tools: dict[str, dict[str, Any]] | None = None

    async def close(self) -> None:
        await self.server.close()


async def _asked_for_more(ctx: ToolContext, conn: dict[str, Any], e: MorePermission) -> None:
    async with ctx.deps.session() as s:
        await store.wants_more(s, ctx.org_id, ctx.user_id, conn["id"], oauth.challenge_param(e.challenge, "scope"))


async def _call(row: dict[str, Any], args: dict[str, Any], ctx: ToolContext) -> Any:
    _complete(row, args)
    server = await _verified(row, ctx)
    conn = ctx.connections[row["connection_id"]]
    try:
        if isinstance(server, A2aAgent):
            result = await server.call(
                row["name"], args, message_id=ctx.extra.get("action_key"), stopped=lambda: _stopped(ctx)
            )
        else:
            result = await server.call(row["name"], args, row["input_schema"])
    except MorePermission as e:
        await _asked_for_more(ctx, conn, e)
        if store.auth_of(conn) == "oauth":
            raise McpError(
                f"Your sign-in to {conn['name']} does not allow this. Open Connections, choose {conn['name']} and sign "
                "in again: it will ask for the permission that is missing."
            ) from None
        raise
    except ServerSaid as e:
        # The server's words, so handed on as its answer (masked, and marked as data), not as ours.
        return {"ok": False, "error": e.said}
    return answer_of(result)


async def _stopped(ctx: ToolContext) -> bool:
    """Whether the run was cancelled while an outside agent was at work for it."""
    from app.engine.orchestrator import cancel_requested

    return ctx.run_id is not None and await cancel_requested(ctx.deps, ctx.run_id)


def answer_of(result: dict[str, Any]) -> Any:
    """What the agent reads: the text of an answer, or its data when it has no text."""
    parts = result.get("content")
    lines = [_part(p) for p in parts if isinstance(p, dict)] if isinstance(parts, list) else []
    said = "\n\n".join(x for x in lines if x)
    if result.get("isError") is True:
        return {"ok": False, "error": said or stringify(result.get("structuredContent")) or "No reason given."}
    if not said and "structuredContent" in result:
        return result["structuredContent"]
    return said or "Done. The server gave no further answer."


def _part(p: dict[str, Any]) -> str:
    kind = p.get("type")
    if kind == "text":
        return str(p.get("text") or "")
    if kind == "resource" and isinstance(p.get("resource"), dict):
        r = p["resource"]
        return str(r["text"]) if isinstance(r.get("text"), str) else f"[a file, not shown: {r.get('uri') or 'no name'}]"
    if kind == "resource_link":
        return f"{p.get('title') or p.get('name') or 'Link'}: {p.get('uri') or ''}"
    if kind in ("image", "audio"):
        return f"[{'an image' if kind == 'image' else 'a recording'}, not shown]"
    return ""
