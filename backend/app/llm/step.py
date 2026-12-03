"""One step of a conversation with a model: a port of modelStep, geminiStep,
geminiOnce and withRetries in src/lib/models.ts, with their messages.

Plain text turns for now (drafting); tool calls come with the run engine. Patience
is the same as in Next.js: a passing network or service fault is retried up to 4
times, waiting longer each time; an unusable reply (empty, or a malformed tool call)
is asked again up to twice with a note that is not kept; and a Gemini Flash model
that still cannot answer gets that one step on Pro."""

import asyncio
import re
from typing import Any
from urllib.parse import quote

import httpx

from app.export.js import slice16
from app.llm.access import Access
from app.llm.calls import ModelCallError, StepOut, Usage, anthropic_once, openai_once

RETRY_NOTE = (
    "Your last reply could not be used: it was empty, or its tool call was malformed. Carry on with the work: make "
    "the next tool call again with valid arguments, using only the tools you were given. If the arguments were very "
    "long, shorten them — for example refer to work you saved earlier instead of repeating it."
)

# Seconds before retry n (1-based) of a passing fault: 1.5, 3, 6, 12. Tests set it to 0.
BACKOFF_SECONDS = 1.5


async def _wait(n: int) -> None:
    if BACKOFF_SECONDS:
        await asyncio.sleep(BACKOFF_SECONDS * 2 ** (n - 1))


def _gemini_error(status: int, message: str) -> ModelCallError:
    if re.search(r"API key not valid|API_KEY_INVALID", message, re.I) or status == 401:
        text = "The workspace's Gemini key was rejected. An admin can check or replace it under Connections."
    elif status == 403:
        text = "The workspace's Gemini key is not allowed to use this model. An admin can check it in Google AI Studio."
    elif status == 429:
        text = (
            "The Gemini key has hit its rate limit or quota. Wait a minute and try again, or raise the quota in "
            "Google AI Studio."
        )
    elif status >= 500:
        text = "Gemini is unavailable right now. Try again in a few minutes."
    else:
        text = f"The model call failed ({status}): {slice16(message, 300)}"
    return ModelCallError(text, status=status, transient=status == 429 or status >= 500)


def _gemini_contents(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Plain turns in Gemini's terms: user and model, each a text part."""
    out = []
    for m in messages:
        if m["role"] == "assistant":
            if m.get("content"):
                out.append({"role": "model", "parts": [{"text": m["content"]}]})
        else:
            out.append({"role": "user", "parts": [{"text": m.get("content") or "Begin."}]})
    return out


async def gemini_once(
    http: httpx.AsyncClient, a: Access, system: str, messages: list[dict[str, Any]], max_tokens: int
) -> StepOut:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{quote(a.model, safe="-_.!~*'()")}:generateContent"
    body = {
        "system_instruction": {"parts": [{"text": system}]},
        "contents": _gemini_contents(messages),
        # Gemini's thinking counts against the output budget, so it gets plenty of room.
        "generationConfig": {"temperature": 0.2, "maxOutputTokens": max(8192, max_tokens)},
    }
    try:
        res = await http.post(url, headers={"x-goog-api-key": a.api_key}, json=body, timeout=180)
    except httpx.HTTPError as e:
        raise ModelCallError(f"Could not reach Gemini: {e or type(e).__name__}", transient=True) from None
    try:
        data = res.json()
    except ValueError:
        data = {}
    if not res.is_success:
        err = data.get("error") if isinstance(data, dict) else None
        raise _gemini_error(res.status_code, (err or {}).get("message") or f"HTTP {res.status_code}")
    cand = (data.get("candidates") or [None])[0] or {}
    parts = (cand.get("content") or {}).get("parts") or []
    if not parts:
        why = cand.get("finishReason") or (data.get("promptFeedback") or {}).get("blockReason") or "no reply"
        if why in ("MALFORMED_FUNCTION_CALL", "STOP", "no reply"):
            raise ModelCallError(
                "Gemini could not form a valid tool call, even after being asked again. Try the run again; if it "
                "repeats, the agent may be sending very long queries."
                if why == "MALFORMED_FUNCTION_CALL"
                else "Gemini kept returning empty replies. Try the run again.",
                retry=True,
            )
        raise ModelCallError(
            "Gemini ran out of room before answering. Try again, or give the agent fewer steps per run."
            if why == "MAX_TOKENS"
            else f"Gemini returned no answer ({why})."
        )
    content = [{"type": "text", "text": p["text"]} for p in parts if p.get("text") and not p.get("thought")]
    meta = data.get("usageMetadata") or {}
    cached = meta.get("cachedContentTokenCount") or 0
    usage = Usage(
        (meta.get("promptTokenCount") or 0) - cached,
        (meta.get("candidatesTokenCount") or 0) + (meta.get("thoughtsTokenCount") or 0),
        cached,
        0,
    )
    return StepOut(content, usage, gemini=parts)


async def _gemini_step(
    http: httpx.AsyncClient, a: Access, system: str, messages: list[dict[str, Any]], max_tokens: int
) -> StepOut:
    last: Exception | None = None
    unusable = transient = 0
    for _attempt in range(7):
        try:
            asked = [*messages, {"role": "user", "content": RETRY_NOTE}] if unusable else messages
            return await gemini_once(http, a, system, asked, max_tokens)
        except ModelCallError as e:
            last = e
            if e.transient and transient < 4:
                transient += 1
                await _wait(transient)
                continue
            if e.retry and unusable < 2:
                unusable += 1
                continue
            # A Flash model that cannot answer after being asked twice usually can on Pro:
            # that one step goes to Pro, so the work is not lost.
            if e.retry and "flash" in a.model and unusable == 2:
                unusable += 1
                stronger = "gemini-2.5-pro"
                try:
                    out = await gemini_once(
                        http, Access(**{**a.__dict__, "model": stronger}), system, messages, max_tokens
                    )
                    out.gemini, out.model = None, stronger
                    return out
                except ModelCallError:
                    pass
            raise
    assert last is not None
    raise last


async def _with_retries(
    once: Any, http: httpx.AsyncClient, a: Access, system: str, messages: list[dict[str, Any]], max_tokens: int
) -> StepOut:
    transient = unusable = 0
    asked = messages
    while True:
        try:
            return await once(http, a, system, asked, max_tokens)
        except ModelCallError as e:
            if e.transient and transient < 4:
                transient += 1
                await _wait(transient)
                continue
            if e.retry and unusable < 2:
                unusable += 1
                asked = [*messages, {"role": "user", "content": RETRY_NOTE}]
                continue
            raise


async def model_step(
    http: httpx.AsyncClient, a: Access, system: str, messages: list[dict[str, Any]], max_tokens: int = 0
) -> StepOut:
    """One reply from the provider the access names."""
    if a.engine == "anthropic":
        return await _with_retries(anthropic_once, http, a, system, messages, max_tokens)
    if a.engine in ("openai", "azure_openai", "openai_compatible"):
        return await _with_retries(openai_once, http, a, system, messages, max_tokens)
    return await _gemini_step(http, a, system, messages, max_tokens)
