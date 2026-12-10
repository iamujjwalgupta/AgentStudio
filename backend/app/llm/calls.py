"""One call to a model provider, and the key tests built on it: a port of
plainProviderError, postJson, anthropicOnce, openaiOnce, testModelKey and
testWorkspaceKey in src/lib/models.ts, with their messages.

`http` is the app's outbound client (app.state.http), so tests can stand in for the
providers."""

import json
import re
import uuid
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

import httpx

from app.domain.providers import PROVIDER_LABEL
from app.export.js import slice16, stringify, truthy
from app.export.js import text as js_text
from app.llm.access import Access
from app.sandbox.js import json_parse


@dataclass
class Usage:
    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0


@dataclass
class StepOut:
    """One model reply: text and tool_use blocks (the app's message shape), what it
    used, and for Gemini its own parts (kept beside the turn, sent back verbatim)."""

    content: list[dict[str, Any]]
    usage: Usage = field(default_factory=Usage)
    gemini: list[dict[str, Any]] | None = None
    # Set when a step ran on another model than the access names (Flash stepping up to Pro).
    model: str | None = None
    # Served from a recording (MODEL_MODE=replay; never in production): no provider was
    # called, so it is metered at zero cost and kept out of usage limits (ADR-004, amendment).
    replayed: bool = False


class ModelCallError(Exception):
    """A provider call that failed. `retry` marks a reply that came back unusable (an
    empty answer): the key, address and model were still accepted."""

    def __init__(self, message: str, *, status: int | None = None, transient: bool = False, retry: bool = False):
        super().__init__(message)
        self.status = status
        self.transient = transient
        self.retry = retry


def plain_provider_error(label: str, status: int, message: str) -> ModelCallError:
    m = message or ""
    if re.search(r"credit balance is too low|insufficient_quota|exceeded your current quota|billing", m, re.I):
        text = (
            f"The {label} account behind this workspace's key has run out of credit or quota. An admin can add "
            f"credit with {label}, or choose another provider for the agent."
        )
    elif status == 401 or re.search(r"invalid.*(api.?key|x-api-key)|incorrect api key|authentication", m, re.I):
        text = f"The workspace's {label} key was rejected. An admin can check or replace it under Connections."
    elif status == 403:
        text = f"The workspace's {label} key is not allowed to do this ({slice16(m, 160)})."
    elif status == 404:
        text = (
            f"{label} does not know that model or deployment ({slice16(m, 160)}). Check the model in the builder, "
            "or the deployment under Connections."
        )
    elif status == 429:
        text = f"{label} is rate-limiting this workspace's key. Wait a minute and try again."
    elif status >= 500:
        text = f"{label} is unavailable right now. Try again in a few minutes."
    else:
        text = f"The model call failed ({status}): {slice16(m, 300)}"
    return ModelCallError(text, status=status, transient=status == 429 or status >= 500)


async def _poststringify(http: httpx.AsyncClient, url: str, headers: dict[str, str], body: Any, label: str) -> Any:
    try:
        res = await http.post(
            url, headers={"content-type": "application/json", **headers}, content=json.dumps(body), timeout=180
        )
    except httpx.HTTPError as e:
        raise ModelCallError(f"Could not reach {label}: {e or type(e).__name__}", transient=True) from None
    try:
        data = res.json()
    except ValueError:
        data = {}
    if not res.is_success:
        err = data.get("error") if isinstance(data, dict) else None
        msg = (err.get("message") if isinstance(err, dict) else None) or (
            data.get("message") if isinstance(data, dict) else None
        )
        raise plain_provider_error(label, res.status_code, msg or f"HTTP {res.status_code}")
    return data


async def anthropic_once(
    http: httpx.AsyncClient,
    a: Access,
    system: str,
    messages: list[dict[str, Any]],
    max_tokens: int,
    tools: list[dict[str, Any]] | None = None,
) -> StepOut:
    """Anthropic's Messages API. The app's message shape is Anthropic's."""
    data = await _poststringify(
        http,
        "https://api.anthropic.com/v1/messages",
        {"x-api-key": a.api_key, "anthropic-version": "2023-06-01"},
        {
            "model": a.model,
            "max_tokens": max(4096, max_tokens),
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            # Gemini's saved parts are ours, not Anthropic's: never sent.
            "messages": [{k: v for k, v in m.items() if k != "gemini"} for m in messages],
            **({"tools": tools} if tools else {}),
        },
        "Anthropic",
    )
    content = [b for b in (data.get("content") or []) if b.get("type") in ("text", "tool_use")]
    if not content:
        raise ModelCallError("Anthropic returned an empty reply. Try the run again.", retry=True)
    u = data.get("usage") or {}
    return StepOut(
        content,
        Usage(
            u.get("input_tokens") or 0,
            u.get("output_tokens") or 0,
            u.get("cache_read_input_tokens") or 0,
            u.get("cache_creation_input_tokens") or 0,
        ),
    )


def _as_text(v: Any) -> str:
    """String(x ?? "") for the values a transcript holds."""
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


def to_openai_messages(system: str, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The conversation as OpenAI chat messages: tool calls on the assistant turn, one
    tool message per result."""
    out: list[dict[str, Any]] = [{"role": "system", "content": system}]
    for m in messages:
        content = m.get("content")
        if m.get("role") == "assistant":
            blocks = content if isinstance(content, list) else [{"type": "text", "text": _as_text(content)}]
            text = "\n".join(_as_text(b.get("text")) for b in blocks if b.get("type") == "text")
            calls = [
                {
                    "id": b.get("id"),
                    "type": "function",
                    "function": {
                        "name": b.get("name"),
                        "arguments": stringify(b.get("input") if b.get("input") is not None else {}),
                    },
                }
                for b in blocks
                if b.get("type") == "tool_use"
            ]
            out.append({"role": "assistant", "content": text or None, **({"tool_calls": calls} if calls else {})})
        elif isinstance(content, str):
            out.append({"role": "user", "content": content or "Begin."})
        else:
            for b in content or []:
                if b.get("type") == "tool_result":
                    body = b["content"] if isinstance(b.get("content"), str) else stringify(b.get("content"))
                    error = truthy(b.get("is_error"))
                    out.append(
                        {
                            "role": "tool",
                            "tool_call_id": b.get("tool_use_id"),
                            "content": f"Error: {body}" if error else body,
                        }
                    )
                elif b.get("type") == "text" and truthy(b.get("text")):
                    out.append({"role": "user", "content": b["text"]})
    return out


def new_call_id(prefix: str) -> str:
    """prefix + 20 hex characters, as the TypeScript makes them from a UUID."""
    return prefix + uuid.uuid4().hex[:20]


async def openai_once(
    http: httpx.AsyncClient,
    a: Access,
    system: str,
    messages: list[dict[str, Any]],
    max_tokens: int,
    tools: list[dict[str, Any]] | None = None,
) -> StepOut:
    """OpenAI's Chat Completions, and the services that speak it (Azure OpenAI,
    Mistral, Groq, Ollama …)."""
    label = "Azure OpenAI" if a.engine == "azure_openai" else "OpenAI" if a.engine == "openai" else "The model service"
    body: dict[str, Any] = {
        "messages": to_openai_messages(system, messages),
        **(
            {
                "tools": [
                    {
                        "type": "function",
                        "function": {
                            "name": t["name"],
                            "description": t["description"],
                            "parameters": t["input_schema"],
                        },
                    }
                    for t in tools
                ]
            }
            if tools
            else {}
        ),
    }
    headers: dict[str, str] = {}
    if a.engine == "azure_openai":
        url = f"{a.base_url}/chat/completions?api-version={quote(a.api_version or '2024-10-21', safe="-_.!~*'()")}"
        headers["api-key"] = a.api_key
        # Newer models take only max_completion_tokens, and only the default temperature.
        body["max_completion_tokens"] = max(8192, max_tokens)
    else:
        url = f"{a.base_url}/chat/completions"
        if a.api_key:
            headers["authorization"] = f"Bearer {a.api_key}"
        body["model"] = a.model
        if a.engine == "openai":
            body["max_completion_tokens"] = max(8192, max_tokens)
        else:
            body["max_tokens"] = max(4096, max_tokens)
            body["temperature"] = 0.2
    data = await _poststringify(http, url, headers, body, label)
    choice = (data.get("choices") or [{}])[0] or {}
    msg = choice.get("message") or {}
    content: list[dict[str, Any]] = []
    if isinstance(msg.get("content"), str) and msg["content"].strip():
        content.append({"type": "text", "text": msg["content"]})
    for call in msg.get("tool_calls") or []:
        fn = call.get("function") or {}
        try:
            raw = fn.get("arguments")
            args = json_parse(raw if isinstance(raw, str) else js_text(raw)) if truthy(raw) else {}
        except SyntaxError:
            raise ModelCallError(f"{label} sent a tool call whose arguments were not valid JSON.", retry=True) from None
        content.append(
            {"type": "tool_use", "id": call.get("id") or new_call_id("call_"), "name": fn.get("name"), "input": args}
        )
    if not content:
        why = choice.get("finish_reason")
        reason = f" ({why})" if why and why != "stop" else ""
        raise ModelCallError(f"{label} returned an empty reply{reason}. Try the run again.", retry=True)
    u = data.get("usage") or {}
    cached = (u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
    return StepOut(
        content, Usage(max(0, (u.get("prompt_tokens") or 0) - cached), u.get("completion_tokens") or 0, cached, 0)
    )


async def test_model_key(http: httpx.AsyncClient, a: Access) -> dict[str, Any]:
    """Proves a model key works the way an agent run will use it: one tiny request on
    the model (or deployment) agents get by default. A reply that comes back empty
    still proves the key, address and model were accepted."""
    label = "The service" if a.engine == "openai_compatible" else PROVIDER_LABEL[a.engine]
    system, messages = "Reply with the single word OK.", [{"role": "user", "content": "Connection test."}]
    try:
        if a.engine == "anthropic":
            await anthropic_once(http, a, system, messages, 256)
        else:
            await openai_once(http, a, system, messages, 256)
        return {"ok": True, "detail": f"{label} answered on {a.model}"}
    except ModelCallError as e:
        if e.retry:
            return {"ok": True, "detail": f"{label} accepted the key on {a.model}"}
        return {"ok": False, "detail": slice16(str(e), 300)}


async def gemini_key_check(http: httpx.AsyncClient, api_key: str) -> httpx.Response:
    """Listing models proves a Gemini key without spending anything."""
    return await http.get(
        "https://generativelanguage.googleapis.com/v1beta/models", headers={"x-goog-api-key": api_key}, timeout=15
    )


async def test_workspace_key(http: httpx.AsyncClient, a: Access) -> dict[str, Any]:
    """Proves a workspace key before an admin saves it."""
    if a.engine != "gemini":
        return await test_model_key(http, a)
    try:
        res = await gemini_key_check(http, a.api_key)
    except httpx.HTTPError as e:
        return {"ok": False, "detail": slice16(str(e) or type(e).__name__, 300)}
    if res.is_success:
        return {"ok": True, "detail": f"Google Gemini accepted the key on {a.model}"}
    rejected = res.status_code in (400, 403)
    return {
        "ok": False,
        "detail": "The API key was rejected." if rejected else f"Gemini returned HTTP {res.status_code}",
    }
