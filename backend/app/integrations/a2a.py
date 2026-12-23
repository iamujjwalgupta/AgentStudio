"""A client for agents that run somewhere else (the Agent2Agent protocol, A2A): what an agent says
about itself (its Agent Card), and giving it a task.

An outside agent is offered to the platform as a server with one tool, "ask this agent"
(tools/call/close, as app/integrations/mcp.py's McpServer has them). So everything that holds for
an MCP tool holds for it, on both runtimes and in a team: an admin approves it as its card stands,
a changed card waits for the admin again, and its calls go through gates, the action log, masking
and marking like any other action's (app/tools/mcp_tools.py).

Both generations of the protocol are spoken, over JSON-RPC, chosen by the card:

    1.0   SendMessage, GetTask, CancelTask; the version in the A2A-Version header
    0.3   message/send, tasks/get, tasks/cancel

An agent may answer at once or start a task: a task is asked about until it ends, and asked to
stop when it takes too long or our run is cancelled. A task that waits for more information is
handed back with the name of its conversation, so it can be answered.

Where a card says its agent is must be the site an admin entered: what the card says is the other
side's word, and a credential goes to nobody else. No redirect is followed. What is not done:
gRPC and the HTTP+JSON binding, streaming and push notifications, files, and agents that ask for
a sign-in of their own (OAuth); offering our own agents to others over A2A.
"""

import asyncio
import json
import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.engine.actions import GATEWAY_UNKNOWN, OutcomeUnknown, may_have_landed
from app.integrations.mcp import (
    Credential,
    McpError,
    MorePermission,
    ServerSaid,
    SignInNeeded,
    _read,
    _without,
)

CARD_PATHS = ("/.well-known/agent-card.json", "/.well-known/agent.json")
#: The name of the one thing an outside agent is asked to do.
ASK = "ask"

CARD_SECONDS = 20.0
#: One request. An agent may do its work before it answers.
REQUEST_SECONDS = 120.0
#: The whole of one task, asked about until it ends.
TASK_SECONDS = 600.0
#: How long to wait before asking about a task again: soon at first, then less often.
POLL = (0.5, 1.0, 2.0, 3.0, 5.0)

_HEADER = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]{1,64}")
_NOT_OURS = frozenset(
    {"host", "content-length", "content-type", "transfer-encoding", "connection", "accept", "cookie",
     "proxy-authorization", "a2a-version"}
)  # fmt: skip
_ENDED = frozenset({"completed", "failed", "canceled", "rejected"})
_UNDER_WAY = frozenset({"submitted", "working", "unspecified", "unknown", ""})


class A2aError(McpError):
    """The agent refused, failed or answered with something that is not A2A. Definite."""


@dataclass(frozen=True)
class Card:
    """What is used of an Agent Card."""

    name: str
    description: str
    skills: list[str]
    url: str
    #: "1.0" or "0.3".
    version: str
    tenant: str
    #: The header a credential goes in, when the card asks for an API key in one.
    key_header: str | None


def origin(url: str) -> tuple[str, str, int]:
    p = urlsplit(url)
    return p.scheme.lower(), (p.hostname or "").lower().rstrip("."), p.port or (443 if p.scheme == "https" else 80)


def card_addresses(url: str) -> list[str]:
    """Where the card may be: the address itself when it names a file, else the usual places
    under it, then at the site's root."""
    p = urlsplit(url)
    if p.path.endswith(".json"):
        return [url]
    base = f"{p.scheme}://{p.netloc}"
    under = p.path.rstrip("/")
    return list(dict.fromkeys(f"{base}{at}{path}" for at in (under, "") for path in CARD_PATHS))


def _text(v: Any, most: int) -> str:
    return v.strip()[:most] if isinstance(v, str) else ""


def _dicts(v: Any) -> list[dict[str, Any]]:
    return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []


def read_card(raw: Any, asked: str, who: str) -> Card:
    """A card as the platform uses it. Raises A2aError saying why its agent cannot be used."""
    if not isinstance(raw, dict) or not _text(raw.get("name"), 200):
        raise A2aError(f"{who} has no Agent Card at this address. Enter the address of the card, or the site it is on.")
    offered: list[tuple[str, str, str, str]] = [
        (str(i.get("url") or ""), str(i.get("protocolBinding") or ""), str(i.get("protocolVersion") or ""),
         _text(i.get("tenant"), 200))
        for i in _dicts(raw.get("supportedInterfaces"))
    ]  # fmt: skip
    if not offered:  # a 0.3 card says where it is in its own words
        v = str(raw.get("protocolVersion") or "0.3.0")
        offered = [(str(raw.get("url") or ""), str(raw.get("preferredTransport") or "JSONRPC"), v, "")]
        offered += [
            (str(i.get("url") or ""), str(i.get("transport") or ""), v, "")
            for i in _dicts(raw.get("additionalInterfaces"))
        ]
    usable = [
        (url, "1.0" if v.startswith("1.") else "0.3", tenant)
        for url, how, v, tenant in offered
        if url and how.upper() == "JSONRPC" and (v.startswith("1.") or v.startswith("0.3") or v.startswith("0.2"))
    ]
    if not usable:
        raise A2aError(f"{who} cannot be reached in a way Agent Studio speaks (JSON-RPC, A2A 0.3 or 1.0).")
    here = [u for u in usable if origin(u[0]) == origin(asked)]
    if not here:
        raise A2aError(
            f"{who}'s card sends its work to another site ({urlsplit(usable[0][0]).netloc or 'no address'}) than the "
            "one entered, so nothing was sent. Enter the address of the site the agent itself is on."
        )
    url, version, tenant = max(here, key=lambda u: u[1])
    can = raw.get("capabilities")
    needed = [_text(e.get("uri"), 200) for e in _dicts(can.get("extensions") if isinstance(can, dict) else None)
              if e.get("required") is True]  # fmt: skip
    if needed:
        raise A2aError(f"{who} asks for an extension of A2A that Agent Studio does not have ({needed[0]}).")
    skills = []
    for s in _dicts(raw.get("skills"))[:40]:
        name, what = _text(s.get("name"), 120), _text(s.get("description"), 600)
        if name or what:
            skills.append(": ".join(x for x in (name, what) if x))
    return Card(
        name=_text(raw.get("name"), 200),
        description=_text(raw.get("description"), 2000),
        skills=skills,
        url=url,
        version=version,
        tenant=tenant,
        key_header=_key_header(raw.get("securitySchemes"), who),
    )


def _key_header(schemes: Any, who: str) -> str | None:
    """The header a card wants an API key in. None: the usual one (a bearer token)."""
    keys = []
    for s in schemes.values() if isinstance(schemes, dict) else []:
        if not isinstance(s, dict):
            continue
        key = s.get("apiKeySecurityScheme") if isinstance(s.get("apiKeySecurityScheme"), dict) else None
        if key is None and s.get("type") == "apiKey":
            key = s
        if key is None:
            return None  # another way is offered as well
        keys.append(key)
    if not keys:
        return None
    for key in keys:
        if str(key.get("location") or key.get("in") or "").lower() == "header":
            name = str(key.get("name") or "")
            if not _HEADER.fullmatch(name) or name.lower() in _NOT_OURS:
                raise A2aError(f"{who} asks for its key in a header that cannot be used.")
            return name.lower()
    raise A2aError(f"{who} asks for its key in the address or a cookie, which is not sent.")


SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "message": {
            "type": "string",
            "description": "The task, complete in itself: this agent sees nothing else of your work.",
        },
        "conversation": {
            "type": "string",
            "description": "Only when answering a question this agent asked: the conversation it gave with it.",
        },
    },
    "required": ["message"],
}


def as_tool(card: Card) -> dict[str, Any]:
    """The card as one tool, in the words an MCP server would use for it."""
    can = "\n".join(f"- {s}" for s in card.skills)
    said = "\n\n".join(
        x for x in (card.description or f"Gives a task to {card.name}.", f"What it can do:\n{can}" if can else "") if x
    )
    return {"name": ASK, "title": card.name, "description": said[:5900], "inputSchema": SCHEMA}


def _state(task: dict[str, Any]) -> str:
    status = task.get("status")
    s = str(status.get("state") or "") if isinstance(status, dict) else ""
    return s.removeprefix("TASK_STATE_").replace("_", "-").lower()


def _said(parts: Any) -> str:
    out = []
    for p in _dicts(parts):
        if isinstance(p.get("text"), str):
            out.append(p["text"])
        elif p.get("data") is not None:
            out.append(json.dumps(p["data"], ensure_ascii=False))
        elif any(k in p for k in ("file", "url", "raw")):
            f = p["file"] if isinstance(p.get("file"), dict) else p
            out.append(f"[a file, not shown: {f.get('name') or f.get('filename') or 'no name'}]")
    return "\n\n".join(x for x in out if x.strip())


def _status_text(task: dict[str, Any]) -> str:
    status = task.get("status")
    message = status.get("message") if isinstance(status, dict) else None
    return _said(message.get("parts")) if isinstance(message, dict) else ""


def _answer_of(task: dict[str, Any]) -> str:
    """What a finished task made: its artifacts, else its last words."""
    made = "\n\n".join(x for a in _dicts(task.get("artifacts")) if (x := _said(a.get("parts"))))
    if made or (last := _status_text(task)):
        return made or last
    for m in reversed(_dicts(task.get("history"))):
        if str(m.get("role") or "").lower() in ("agent", "role_agent") and (words := _said(m.get("parts"))):
            return words
    return ""


def _conversation(task_id: Any, context_id: Any) -> str:
    return json.dumps([str(task_id or ""), str(context_id or "")])


def _resumed(conversation: Any) -> tuple[str, str]:
    if not conversation:
        return "", ""
    try:
        task, context = json.loads(conversation)
        if isinstance(task, str) and isinstance(context, str) and len(conversation) <= 1000:
            return task, context
    except (TypeError, ValueError):
        pass
    raise A2aError("That conversation is not one this agent gave. Leave it out to start a new one.")


async def _go_on() -> bool:
    return False


class A2aAgent:
    """One outside agent, for as long as one run (or one request) needs it."""

    def __init__(
        self,
        http: httpx.AsyncClient,
        url: str,
        credential: Credential,
        *,
        name: str = "The agent",
        task_seconds: float = TASK_SECONDS,
        request_seconds: float = REQUEST_SECONDS,
    ) -> None:
        self._http = http
        self._url = url
        self._credential = credential
        self._name = name
        self._task_seconds = task_seconds
        self._request_seconds = request_seconds
        self._card: Card | None = None

    @property
    def version(self) -> str | None:
        return f"A2A {self._card.version}" if self._card else None

    # ── what the platform asks ──

    async def tools(self) -> list[dict[str, Any]]:
        """The one tool this agent is, from its card as it is now."""
        self._card = await self._find_card()
        return [as_tool(self._card)]

    async def call(
        self,
        tool: str,
        args: dict[str, Any],
        schema: Any = None,
        *,
        message_id: str | None = None,
        stopped: Callable[[], Awaitable[bool]] = _go_on,
    ) -> dict[str, Any]:
        """Gives the agent a task and waits for its end. `message_id`: the same for a repeat of
        the same call, so an agent that keeps to the protocol does it once. `stopped`: asked while
        waiting; True asks the agent to stop. The answer is in the shape of an MCP tool's result."""
        card = self._card or await self._find_card()
        self._card = card
        task_id, context_id = _resumed(args.get("conversation"))
        new = card.version == "1.0"
        text = str(args.get("message") or "")
        message: dict[str, Any] = {
            "messageId": message_id or uuid.uuid4().hex,
            "role": "ROLE_USER" if new else "user",
            "parts": [{"text": text} if new else {"kind": "text", "text": text}],
            **({} if new else {"kind": "message"}),
            **({"taskId": task_id} if task_id else {}),
            **({"contextId": context_id} if context_id else {}),
        }
        how = {
            "acceptedOutputModes": ["text/plain", "application/json"],
            # Its name is wanted at once: work of many minutes can then be asked about, and stopped.
            **({"returnImmediately": True} if new else {"blocking": False}),
        }
        began = asyncio.get_running_loop().time()
        result = await self._send(card, "send", {"message": message, "configuration": how}, changes=True)
        answer = result.get("task") or result.get("message") if new else result
        if not isinstance(answer, dict):
            raise OutcomeUnknown(f"{self._name} gave an answer that is not A2A.")
        if "status" not in answer:  # it answered with a message and started no task
            return _result(_said(answer.get("parts")) or "Done. The agent gave no further answer.")
        return await self._to_its_end(card, answer, began, stopped)

    async def close(self) -> None:
        """Nothing is kept open."""

    # ── a task ──

    async def _to_its_end(
        self, card: Card, task: dict[str, Any], began: float, stopped: Callable[[], Awaitable[bool]]
    ) -> dict[str, Any]:
        asked = 0
        clock = asyncio.get_running_loop().time
        while (state := _state(task)) in _UNDER_WAY:
            task_id = str(task.get("id") or "")
            if not task_id:
                raise OutcomeUnknown(f"{self._name} started a task and did not say which.")
            late = clock() - began > self._task_seconds
            if late or await stopped():
                await self._stop(card, task_id, late)
            await asyncio.sleep(POLL[min(asked, len(POLL) - 1)])
            asked += 1
            try:
                task = await self._send(card, "get", {"id": task_id})
            except (SignInNeeded, MorePermission):
                raise
            except McpError as e:
                # The task goes on without us: what became of it is not known.
                raise OutcomeUnknown(f"{e} The task it had started ({task_id}) may still finish.") from None
        said = _status_text(task)
        if state == "completed":
            return _result(_answer_of(task) or "Done. The agent gave no further answer.")
        if state == "input-required":
            return {
                "structuredContent": {
                    "status": "input-required",
                    "question": said or "The agent needs more information.",
                    "conversation": _conversation(task.get("id"), task.get("contextId")),
                }
            }
        if state == "auth-required":
            raise A2aError(f"{self._name} asks for a sign-in of its own, which Agent Studio cannot give.")
        words = {"failed": "could not do it", "rejected": "turned the task down", "canceled": "stopped the task"}
        if state in _ENDED:
            return _result(f"The agent {words[state]}. {said or _answer_of(task)}".strip(), error=True)
        raise OutcomeUnknown(f"{self._name} left the task in a state that is not A2A.")

    async def _stop(self, card: Card, task_id: str, late: bool) -> None:
        """Asks for a task to be stopped, and says what is known of it. Always raises."""
        why = f"had not finished within {self._task_seconds / 60:g} minutes" if late else "was no longer needed"
        try:
            ended = _state(await self._send(card, "cancel", {"id": task_id})) == "canceled"
        except (McpError, OutcomeUnknown):
            ended = False
        if ended:
            raise A2aError(f"{self._name} {why}, so it was asked to stop, and did.")
        raise OutcomeUnknown(f"{self._name} {why} and could not be stopped: its task ({task_id}) may still finish.")

    # ── one request ──

    async def _find_card(self) -> Card:
        refused: SignInNeeded | None = None
        for at in card_addresses(self._url):
            # A card is meant to be public: the credential is sent only where it is asked for.
            for signed in (False, True):
                headers = await self._credential(False) if signed else {}
                if signed and not headers:
                    break
                r = await self._get(at, headers)
                if r is None:
                    break
                status, body = r
                if status in (401, 403):
                    refused = SignInNeeded(f"{self._name} asks for a sign-in before it shows its Agent Card.")
                    continue
                if status != 200:
                    break
                try:
                    raw = json.loads(body)
                except ValueError:
                    break
                ours = [v.removeprefix("Bearer ") for v in headers.values() if v]
                return read_card(_without(raw, ours), self._url, self._name)
        raise refused or A2aError(
            f"{self._name} has no Agent Card at this address. Enter the address of the card, or the site it is on."
        )

    async def _get(self, url: str, headers: dict[str, str]) -> tuple[int, bytes] | None:
        """The answer, or None when this address sends the asker elsewhere."""
        try:
            async with (
                asyncio.timeout(CARD_SECONDS),
                self._http.stream(
                    "GET", url, headers={"accept": "application/json", **headers}, follow_redirects=False, timeout=10
                ) as r,
            ):
                if 300 <= r.status_code < 400:
                    return None
                return r.status_code, await _read(r, self._name) if r.status_code == 200 else b""
        except TimeoutError:
            raise A2aError(f"{self._name} did not answer within {CARD_SECONDS:g} seconds.") from None
        except httpx.HTTPError as e:
            raise A2aError(f"{self._name} could not be reached ({type(e).__name__}).") from None

    def _headers(self, card: Card, auth: dict[str, str]) -> dict[str, str]:
        out = {"content-type": "application/json", "accept": "application/json"}
        if card.version == "1.0":
            out["a2a-version"] = "1.0"
        given = auth.get("authorization")
        if given and card.key_header:
            return {**out, card.key_header: given.removeprefix("Bearer ")}
        return {**out, **auth}

    async def _send(self, card: Card, what: str, params: dict[str, Any], *, changes: bool = False) -> dict[str, Any]:
        """One request and its answer. Sent again only after a 401, which says it was not acted
        on, with a renewed credential."""
        method = {
            "1.0": {"send": "SendMessage", "get": "GetTask", "cancel": "CancelTask"},
            "0.3": {"send": "message/send", "get": "tasks/get", "cancel": "tasks/cancel"},
        }[card.version][what]
        if card.tenant:
            params = {"tenant": card.tenant, **params}
        renewed = False
        while True:
            auth = await self._credential(renewed)
            ours = [v.removeprefix("Bearer ") for v in auth.values() if v]
            try:
                return _without(await self._once(card, method, params, auth, changes), ours)
            except ServerSaid as e:
                raise ServerSaid(str(e), e.code, _without(e.said, ours), None) from None
            except SignInNeeded:
                if renewed or not auth:
                    raise
                renewed = True

    async def _once(
        self, card: Card, method: str, params: dict[str, Any], auth: dict[str, str], changes: bool
    ) -> dict[str, Any]:
        rid = uuid.uuid4().hex
        body = {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}
        # A task that got through may be under way, whatever is wrong with the answer.
        unclear: type[RuntimeError] = OutcomeUnknown if changes else A2aError
        landed = False
        try:
            async with (
                asyncio.timeout(self._request_seconds),
                self._http.stream(
                    "POST",
                    card.url,
                    json=body,
                    headers=self._headers(card, auth),
                    follow_redirects=False,
                    timeout=httpx.Timeout(self._request_seconds, connect=10),
                ) as r,
            ):
                landed = True
                if r.status_code == 401:
                    raise SignInNeeded(f"{self._name} asks for a sign-in, or no longer accepts the one given.")
                if r.status_code == 403:
                    raise MorePermission(f"{self._name} refused this: the account has no permission for it.")
                if 300 <= r.status_code < 400:
                    raise A2aError(f"{self._name} sent this on to another address, which is not followed.")
                if r.status_code in GATEWAY_UNKNOWN and changes:
                    raise OutcomeUnknown(
                        f"{self._name} could not be reached behind its gateway (HTTP {r.status_code})."
                    )
                try:
                    answer = json.loads(await _read(r, self._name))
                except (ValueError, McpError):
                    answer = None
                if not isinstance(answer, dict) or answer.get("id") not in (rid, None):
                    if r.status_code != 200:
                        raise A2aError(f"{self._name} answered with an error (HTTP {r.status_code}).")
                    raise unclear(f"{self._name} gave an answer that is not A2A.")
        except TimeoutError:
            raise unclear(f"{self._name} did not answer within {self._request_seconds:g} seconds.") from None
        except httpx.HTTPError as e:
            if landed or may_have_landed(e):
                raise unclear(f"{self._name} stopped answering ({type(e).__name__}).") from None
            raise A2aError(f"{self._name} could not be reached ({type(e).__name__}).") from None
        error = answer.get("error")
        if isinstance(error, dict):
            given = error.get("code")
            code = given if isinstance(given, int) else 0
            said = str(error.get("message") or "No reason given.")[:2000]
            raise ServerSaid(f"{self._name} answered with an error (code {code}).", code, said, None)
        result = answer.get("result")
        if not isinstance(result, dict):
            raise unclear(f"{self._name} gave an answer that is not A2A.")
        return result


def _result(text: str, error: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], **({"isError": True} if error else {})}
