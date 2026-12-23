"""A client for remote MCP servers (Model Context Protocol, Streamable HTTP): what tools a server
has, and calling one. Used the same way by both runtimes, through the platform's own tool layer
(app/tools/mcp_tools.py), so every guard on an action holds for an MCP tool too.

Two generations of the protocol are in use, and both are spoken here:

    modern   2026-07-28: every request stands alone and says its version, method and tool in
             headers. No handshake, no session.
    legacy   2025-11-25, 2025-06-18 and 2025-03-26: an `initialize` handshake first, and a session
             the server may name in a header.

Which one a server speaks is found out by asking for its tools, which changes nothing; a tool is
only ever called once that is known, so no call is sent twice to find out.

What is not done: programs started on this machine (stdio), the older HTTP+SSE transport, and
anything a server asks back of the client (input, sampling, elicitation). No redirect is followed:
a credential goes to the address an admin entered and nowhere else.
"""

import asyncio
import base64
import json
import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import httpx

from app.engine.actions import GATEWAY_UNKNOWN, OutcomeUnknown, may_have_landed

MODERN = "2026-07-28"
LEGACY = ("2025-11-25", "2025-06-18", "2025-03-26")
CLIENT = {"name": "agent-studio", "version": "2"}

MAX_BYTES = 4 * 1024 * 1024
MAX_PAGES = 20
MAX_TOOLS = 200
LIST_SECONDS = 20.0
CALL_SECONDS = 120.0

_META = "io.modelcontextprotocol/"
_HEADER_MISMATCH, _NO_CAPABILITY, _BAD_VERSION = -32020, -32021, -32022
_MODERN_ERRORS = frozenset({_HEADER_MISMATCH, _NO_CAPABILITY, _BAD_VERSION})
_TOKEN = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_PLAIN = re.compile(r"[\x21-\x7e](?:[\x20-\x7e]*[\x21-\x7e])?")

# Says what to send as Authorization. Called again with True after a 401, to renew it.
Credential = Callable[[bool], Awaitable[dict[str, str]]]


class McpError(RuntimeError):
    """The server refused, failed or answered with something that is not MCP. Definite: the
    message says what happened, and never holds a credential."""


class SignInNeeded(McpError):
    """401: nobody is signed in, or the sign-in is no longer accepted."""

    def __init__(self, message: str, challenge: str = "") -> None:
        super().__init__(message)
        self.challenge = challenge


class MorePermission(McpError):
    """403: signed in, but without the permission (scope) this needs."""

    def __init__(self, message: str, challenge: str = "") -> None:
        super().__init__(message)
        self.challenge = challenge


class ServerSaid(McpError):
    """A JSON-RPC error answer. The server's own words are kept apart, in `said`: they are data from
    outside, and whoever passes them on has to treat them so."""

    def __init__(self, message: str, code: int, said: str, data: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.said = said
        self.data = data


class _NotModern(Exception):
    """The answer of a server that does not know the modern protocol."""


class _SessionGone(Exception):
    """404 to a request in a session: the server ended it, and did not act on the request."""


def param_headers(schema: Any) -> dict[tuple[str, ...], str]:
    """The arguments a tool wants repeated as headers (`x-mcp-header`): path -> header name.
    Raises ValueError where the protocol says the whole tool must be refused."""
    found: dict[tuple[str, ...], str] = {}

    def walk(node: Any, path: tuple[str, ...], reachable: bool) -> None:
        if isinstance(node, list):
            for x in node:
                walk(x, path, False)
            return
        if not isinstance(node, dict):
            return
        if "x-mcp-header" in node:
            name = node["x-mcp-header"]
            if not reachable or not path:
                raise ValueError("a header is asked for where no argument can be found")
            if not isinstance(name, str) or not _TOKEN.fullmatch(name):
                raise ValueError("a header it asks for has no usable name")
            if node.get("type") not in ("string", "integer", "boolean"):
                raise ValueError(f"the header {name} is not text, a whole number or yes/no")
            if name.lower() in {n.lower() for n in found.values()}:
                raise ValueError(f"the header {name} is asked for twice")
            found[path] = name
        for key, value in node.items():
            if key == "properties" and isinstance(value, dict):
                for prop, sub in value.items():
                    walk(sub, (*path, str(prop)), reachable)
            elif key not in ("default", "const", "enum", "examples"):
                walk(value, path, False)

    walk(schema, (), True)
    return found


def _header_value(v: Any) -> str:
    s = ("true" if v else "false") if isinstance(v, bool) else str(v)
    if _PLAIN.fullmatch(s) and not (s.startswith("=?base64?") and s.endswith("?=")):
        return s
    return f"=?base64?{base64.b64encode(s.encode()).decode()}?="


def _at(args: Any, path: tuple[str, ...]) -> Any:
    for key in path:
        args = args.get(key) if isinstance(args, dict) else None
    return args


def _without(v: Any, ours: list[str]) -> Any:
    """What a server said, without the credential we sent it: some repeat a request back, and
    what they say is read by an agent and kept with its run."""
    if isinstance(v, str):
        for secret in ours:
            v = v.replace(secret, "[access token]")
        return v
    if isinstance(v, list):
        return [_without(x, ours) for x in v]
    return {_without(k, ours): _without(x, ours) for k, x in v.items()} if isinstance(v, dict) else v


class McpServer:
    """One server, for one person, for as long as one run (or one request) needs it."""

    def __init__(
        self,
        http: httpx.AsyncClient,
        url: str,
        credential: Credential,
        *,
        name: str = "The MCP server",
        list_seconds: float = LIST_SECONDS,
        call_seconds: float = CALL_SECONDS,
    ) -> None:
        self._http = http
        self._url = url
        self._credential = credential
        self._name = name
        self._list_seconds = list_seconds
        self._call_seconds = call_seconds
        # None until the server has answered once.
        self._version: str | None = None
        self._session: str | None = None

    @property
    def version(self) -> str | None:
        return self._version

    # ── what the platform asks ──

    async def tools(self) -> list[dict[str, Any]]:
        """Every tool the server offers this person, as the server describes it."""
        out: list[dict[str, Any]] = []
        cursor: Any = None
        for _ in range(MAX_PAGES):
            params = {"cursor": cursor} if cursor else {}
            page = await self._bounded(self._list(params), self._list_seconds)
            found = page.get("tools")
            if not isinstance(found, list):
                raise McpError(f"{self._name} did not answer with a list of tools.")
            out += [t for t in found if isinstance(t, dict) and isinstance(t.get("name"), str) and t["name"]]
            if len(out) > MAX_TOOLS:
                raise McpError(f"{self._name} offers more than {MAX_TOOLS} tools, which is more than can be used.")
            cursor = page.get("nextCursor")
            if not cursor:
                return out
        raise McpError(f"{self._name} kept adding pages to its list of tools.")

    async def call(self, tool: str, args: dict[str, Any], schema: Any = None) -> dict[str, Any]:
        """The tool's result, as the server gave it. Raises McpError when the server refused the
        call, and OutcomeUnknown when it may have been carried out and no answer came back."""
        if self._version is None:
            await self.tools()
        params = {"name": tool, "arguments": args}
        try:
            result = await self._bounded(self._send("tools/call", params, schema), self._call_seconds, OutcomeUnknown)
        except _SessionGone:
            # Not acted on: a new session, and the call once more.
            self._session = None
            await self._bounded(self._handshake(), self._list_seconds)
            try:
                result = await self._bounded(
                    self._send("tools/call", params, schema), self._call_seconds, OutcomeUnknown
                )
            except _SessionGone:
                raise McpError(f"{self._name} keeps ending the session.") from None
        if result.get("resultType") not in (None, "complete"):
            raise McpError(
                f"{self._name} asked for more information before carrying this out, which Agent Studio cannot give."
            )
        return result

    async def close(self) -> None:
        """Ends a legacy session. Best effort: the server may not support it."""
        if self._session is None:
            return
        try:
            headers = {**self._version_headers(), **await self._credential(False)}
            await self._http.delete(self._url, headers=headers, timeout=5, follow_redirects=False)
        except Exception:  # noqa: BLE001 - it ends by itself
            pass
        self._session = None

    # ── the two generations ──

    async def _list(self, params: dict[str, Any]) -> dict[str, Any]:
        if self._version is not None:
            try:
                return await self._send("tools/list", params)
            except _SessionGone:
                self._session = None
                await self._handshake()
                return await self._send("tools/list", params)
        self._version = MODERN
        try:
            return await self._send("tools/list", params)
        except _NotModern:
            pass
        except ServerSaid as e:
            if e.code in _MODERN_ERRORS:
                supported = e.data.get("supported") if isinstance(e.data, dict) else None
                if e.code != _BAD_VERSION or not any(v in LEGACY for v in supported or []):
                    self._version = None
                    raise
            # Anything else: an older server that wants its handshake first.
        except BaseException:
            self._version = None
            raise
        try:
            await self._handshake()
            return await self._send("tools/list", params)
        except BaseException:
            self._version = None
            raise

    async def _handshake(self) -> None:
        self._version = LEGACY[0]
        params = {"protocolVersion": LEGACY[0], "capabilities": {}, "clientInfo": CLIENT}
        try:
            result = await self._send("initialize", params)
        except _NotModern:
            raise McpError(
                f"{self._name} does not answer as an MCP server at this address. Check the address: it is usually the "
                "one ending in /mcp."
            ) from None
        version = result.get("protocolVersion")
        if version not in LEGACY:
            raise McpError(f"{self._name} speaks a version of MCP that Agent Studio does not.")
        self._version = version
        await self._notify("notifications/initialized")

    def _version_headers(self) -> dict[str, str]:
        out = {"mcp-protocol-version": self._version or MODERN}
        if self._session:
            out["mcp-session-id"] = self._session
        return out

    def _headers(self, method: str, params: dict[str, Any], schema: Any) -> dict[str, str]:
        out = {"content-type": "application/json", "accept": "application/json, text/event-stream"}
        if method != "initialize":
            out |= self._version_headers()
        if self._version == MODERN:
            out["mcp-method"] = method
            if method == "tools/call":
                out["mcp-name"] = _header_value(params["name"])
                for path, name in param_headers(schema).items():
                    value = _at(params["arguments"], path)
                    if value is not None:
                        out[f"mcp-param-{name}"] = _header_value(value)
        return out

    # ── one request ──

    async def _bounded(self, work: Awaitable[Any], seconds: float, late: type[RuntimeError] = McpError) -> Any:
        """The whole exchange within the time allowed: a server may send a stream for ever."""
        try:
            async with asyncio.timeout(seconds):
                return await work
        except TimeoutError:
            raise late(f"{self._name} did not answer within {seconds:g} seconds.") from None

    async def _notify(self, method: str) -> None:
        body = {"jsonrpc": "2.0", "method": method}
        headers = {**self._headers(method, {}, None), **await self._credential(False)}
        try:
            r = await self._http.post(self._url, json=body, headers=headers, follow_redirects=False)
        except httpx.HTTPError as e:
            raise McpError(f"{self._name} could not be reached ({type(e).__name__}).") from None
        if r.status_code >= 400:
            raise McpError(f"{self._name} refused the start of the session (HTTP {r.status_code}).")

    async def _send(self, method: str, params: dict[str, Any], schema: Any = None) -> dict[str, Any]:
        """One request and its answer. Sent again only after a 401, which says it was not acted
        on, with a renewed credential."""
        renewed = False
        while True:
            auth = await self._credential(renewed)
            ours = [v.removeprefix("Bearer ") for v in auth.values() if v]
            try:
                return _without(await self._once(method, params, schema, auth), ours)
            except ServerSaid as e:
                raise ServerSaid(str(e), e.code, _without(e.said, ours), _without(e.data, ours)) from None
            except SignInNeeded:
                if renewed:
                    raise
                renewed = True

    async def _once(self, method: str, params: dict[str, Any], schema: Any, auth: dict[str, str]) -> dict[str, Any]:
        rid = uuid.uuid4().hex
        sent = dict(params)
        if self._version == MODERN:
            sent["_meta"] = {
                f"{_META}protocolVersion": MODERN,
                f"{_META}clientInfo": CLIENT,
                f"{_META}clientCapabilities": {},
            }
        body = {"jsonrpc": "2.0", "id": rid, "method": method, "params": sent}
        headers = {**self._headers(method, params, schema), **auth}
        landed = False
        # A call that got through may have been carried out, whatever is wrong with the answer.
        unclear: type[RuntimeError] = OutcomeUnknown if method == "tools/call" else McpError
        try:
            async with self._http.stream(
                "POST",
                self._url,
                json=body,
                headers=headers,
                follow_redirects=False,
                timeout=httpx.Timeout(self._call_seconds, connect=10),
            ) as r:
                landed = True
                if method == "initialize" and r.status_code == 200:
                    self._session = _session_id(r)
                if r.status_code != 200:
                    raise await self._refusal(r, method)
                try:
                    answer = await self._answer(r, rid)
                except McpError as e:
                    raise unclear(str(e)) from None
        except httpx.HTTPError as e:
            if landed or may_have_landed(e):
                raise unclear(f"{self._name} stopped answering ({type(e).__name__}).") from None
            raise McpError(f"{self._name} could not be reached ({type(e).__name__}).") from None
        if answer is None:
            raise unclear(f"{self._name} ended its answer before giving a result.")
        error = answer.get("error")
        if isinstance(error, dict):
            raise _rpc(self._name, error)
        result = answer.get("result")
        if not isinstance(result, dict):
            raise unclear(f"{self._name} gave an answer that is not MCP.")
        return result

    async def _refusal(self, r: httpx.Response, method: str) -> Exception:
        """What an answer other than 200 means."""
        challenge = "\n".join(r.headers.get_list("www-authenticate"))
        if r.status_code == 401:
            return SignInNeeded(f"{self._name} asks for a sign-in, or no longer accepts the one given.", challenge)
        if r.status_code == 403:
            return MorePermission(f"{self._name} refused this: the account has no permission for it.", challenge)
        if 300 <= r.status_code < 400:
            return McpError(
                f"{self._name} sent this on to another address, which is not followed. Enter its final address."
            )
        if r.status_code == 404 and self._session is not None and method != "initialize":
            return _SessionGone()
        if r.status_code in GATEWAY_UNKNOWN and method == "tools/call":
            return OutcomeUnknown(f"{self._name} could not be reached behind its gateway (HTTP {r.status_code}).")
        try:
            body = json.loads(await _read(r, self._name))
            error = body.get("error") if isinstance(body, dict) else None
        except (ValueError, McpError, httpx.HTTPError):
            error = None
        if isinstance(error, dict) and isinstance(error.get("code"), int):
            return _rpc(self._name, error)
        if r.status_code in (400, 404, 405, 406, 415, 422) and method in ("tools/list", "initialize"):
            return _NotModern()
        return McpError(f"{self._name} answered with an error (HTTP {r.status_code}).")

    async def _answer(self, r: httpx.Response, rid: str) -> dict[str, Any] | None:
        """The JSON-RPC answer to request `rid`; None when a stream ends without it."""
        kind = r.headers.get("content-type", "").split(";")[0].strip().lower()
        if kind == "text/event-stream":
            async for data in _events(r, self._name):
                try:
                    message = json.loads(data)
                except ValueError:
                    continue
                # Anything else on the stream (progress, a log line) is not the answer.
                if isinstance(message, dict) and message.get("id") == rid and "method" not in message:
                    return message
            return None
        if kind != "application/json":
            raise McpError(f"{self._name} gave an answer that is not MCP.")
        try:
            message = json.loads(await _read(r, self._name))
        except ValueError:
            raise McpError(f"{self._name} gave an answer that is not JSON.") from None
        if not isinstance(message, dict) or message.get("id") not in (rid, None):
            raise McpError(f"{self._name} answered something that was not asked.")
        return message


def _rpc(name: str, error: dict[str, Any]) -> ServerSaid:
    given = error.get("code")
    code = given if isinstance(given, int) else 0
    said = str(error.get("message") or "No reason given.")[:2000]
    return ServerSaid(f"{name} answered with an error (code {code}).", code, said, error.get("data"))


def _session_id(r: httpx.Response) -> str | None:
    sid = r.headers.get("mcp-session-id")
    return sid if sid and len(sid) <= 512 and re.fullmatch(r"[\x21-\x7e]+", sid) else None


async def _read(r: httpx.Response, name: str) -> bytes:
    out = bytearray()
    async for chunk in r.aiter_bytes():
        out += chunk
        if len(out) > MAX_BYTES:
            raise McpError(f"{name} sent more than {MAX_BYTES // 1024 // 1024} MB, which is more than can be read.")
    return bytes(out)


async def _events(r: httpx.Response, name: str) -> AsyncIterator[str]:
    """The data of each server-sent event."""
    size, buffer = 0, b""
    data: list[str] = []
    async for chunk in r.aiter_bytes():
        size += len(chunk)
        if size > MAX_BYTES:
            raise McpError(f"{name} sent more than {MAX_BYTES // 1024 // 1024} MB, which is more than can be read.")
        # A line may end in CR LF split across two chunks: a lone CR at the end waits for the next.
        buffer += chunk
        held = b"\r" if buffer.endswith(b"\r") else b""
        *lines, buffer = (buffer[: len(buffer) - len(held)]).replace(b"\r\n", b"\n").replace(b"\r", b"\n").split(b"\n")
        buffer += held
        for raw in lines:
            line = raw.decode("utf-8", "replace")
            if not line:
                if data:
                    yield "\n".join(data)
                data = []
            elif line.startswith("data:"):
                data.append(line[5:].removeprefix(" "))
    if data:
        yield "\n".join(data)
