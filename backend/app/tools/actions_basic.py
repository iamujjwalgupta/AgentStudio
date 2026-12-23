"""Actions that read from the web or from the agent's own setup: web_search,
fetch_url and load_skill, as src/lib/tools.ts carries them out."""

import asyncio
from typing import Any
from urllib.parse import quote, urljoin

import httpx

from app.domain.skills import skill_name
from app.engine.actions import OutcomeUnknown, may_have_landed
from app.engine.context import ToolContext
from app.evals import session as evals
from app.export.js import slice16, text, trim, truthy
from app.llm.access import engine_access
from app.llm.calls import Usage
from app.llm.metering import Meter, assert_within_limits, record_usage
from app.repositories.skill_versions import content
from app.sandbox.js import len16, rx
from app.security import untrusted
from app.security.ssrf import UnsafeUrl, assert_safe_url
from app.tools.registry import action

SEARCH_PROMPT = "Search the web and answer factually, citing your sources. Question: "
# The providers with a web search of their own, in the order they are tried after the agent's.
SEARCHES = ("gemini", "anthropic", "openai")


def clip(s: str, n: int = 12000) -> str:
    return slice16(s, n) + f"\n…[truncated, {len16(s)} chars total]" if len16(s) > n else s


def strip_html(html: str) -> str:
    s = rx(r"<script[\s\S]*?<\/script>", "i").sub(" ", html)
    s = rx(r"<style[\s\S]*?<\/style>", "i").sub(" ", s)
    s = rx(r"<[^>]+>").sub(" ", s)
    s = s.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
    return trim(rx(r"\s+").sub(" ", s))


def fetch_error(e: Exception) -> Exception:
    """What fetch() says when a request does not get an answer. When the request may have
    reached its target before the answer was lost (a read timeout, a dropped connection), the
    same words as OutcomeUnknown: under the action log that call is not a plain failure."""
    kind = OutcomeUnknown if may_have_landed(e) else RuntimeError
    if isinstance(e, httpx.TimeoutException):
        return kind("The operation was aborted due to timeout")
    return kind("fetch failed")


async def _meter(ctx: ToolContext, provider: str, model: str, u: Usage) -> None:
    async with ctx.deps.session() as s:
        meter = Meter(ctx.org_id, "web_search", ctx.agent_id, ctx.run_id, ctx.user_id)
        await record_usage(s, ctx.deps.secret, meter, provider, model, u)


async def _within_limits(ctx: ToolContext, provider: str) -> None:
    async with ctx.deps.session() as s:
        await assert_within_limits(s, ctx.deps.secret, ctx.org_id, provider, ctx.agent_id)


def _json(res: httpx.Response) -> Any:
    try:
        data = res.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _error_message(data: Any) -> Any:
    err = data.get("error") if isinstance(data, dict) else None
    return err.get("message") if isinstance(err, dict) else None


async def _anthropic_search(query: str, ctx: ToolContext, api_key: str, model: str) -> dict[str, Any]:
    await _within_limits(ctx, "anthropic")
    try:
        res = await ctx.deps.http.post(
            "https://api.anthropic.com/v1/messages",
            headers={"content-type": "application/json", "x-api-key": api_key, "anthropic-version": "2023-06-01"},
            json={
                "model": model,
                "max_tokens": 1500,
                "tools": [{"type": "web_search_20250305", "name": "web_search", "max_uses": 4}],
                "messages": [{"role": "user", "content": SEARCH_PROMPT + query}],
            },
            timeout=90,
        )
    except httpx.HTTPError as e:
        raise fetch_error(e) from None
    data = _json(res)
    u = data.get("usage") or {}
    await _meter(
        ctx,
        "anthropic",
        model,
        Usage(u.get("input_tokens") or 0, u.get("output_tokens") or 0, u.get("cache_read_input_tokens") or 0, 0),
    )
    if not res.is_success:
        raise RuntimeError(f"The web search on Anthropic failed: {_error_message(data) or f'HTTP {res.status_code}'}")
    blocks = data.get("content") or []
    answer = trim("\n".join(text(b.get("text")) for b in blocks if b.get("type") == "text"))
    sources: dict[str, dict[str, str]] = {}
    for b in blocks:
        for c in b.get("citations") or []:
            if c.get("url"):
                sources[c["url"]] = {"title": c.get("title") or c["url"], "url": c["url"]}
        if b.get("type") == "web_search_tool_result" and isinstance(b.get("content"), list):
            for r in b["content"]:
                if r.get("url"):
                    sources[r["url"]] = {"title": r.get("title") or r["url"], "url": r["url"]}
    return {"answer": clip(answer, 8000), "sources": list(sources.values())[:12]}


async def _openai_search(query: str, ctx: ToolContext, api_key: str, model: str) -> dict[str, Any]:
    await _within_limits(ctx, "openai")
    try:
        res = await ctx.deps.http.post(
            "https://api.openai.com/v1/responses",
            headers={"content-type": "application/json", "authorization": f"Bearer {api_key}"},
            json={"model": model, "tools": [{"type": "web_search"}], "input": SEARCH_PROMPT + query},
            timeout=90,
        )
    except httpx.HTTPError as e:
        raise fetch_error(e) from None
    data = _json(res)
    u = data.get("usage") or {}
    cached = (u.get("input_tokens_details") or {}).get("cached_tokens") or 0
    await _meter(ctx, "openai", model, Usage(u.get("input_tokens") or 0, u.get("output_tokens") or 0, cached, 0))
    if not res.is_success:
        raise RuntimeError(f"The web search on OpenAI failed: {_error_message(data) or f'HTTP {res.status_code}'}")
    answer = ""
    sources: dict[str, dict[str, str]] = {}
    for item in data.get("output") or []:
        if item.get("type") != "message":
            continue
        for c in item.get("content") or []:
            if c.get("type") != "output_text":
                continue
            answer += c.get("text") or ""
            for a in c.get("annotations") or []:
                if a.get("type") == "url_citation" and a.get("url"):
                    sources[a["url"]] = {"title": a.get("title") or a["url"], "url": a["url"]}
    return {"answer": clip(trim(answer), 8000), "sources": list(sources.values())[:12]}


async def _gemini_search(query: str, ctx: ToolContext, api_key: str, model: str) -> dict[str, Any]:
    """Gemini with Google Search grounding: a cited answer and the pages it drew on."""
    if not api_key:
        raise RuntimeError("The workspace has no Gemini key for the web search. Add one under Connections.")
    await _within_limits(ctx, "gemini")
    try:
        res = await ctx.deps.http.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{quote(model, safe="-_.!~*'()")}:generateContent",
            headers={"content-type": "application/json", "x-goog-api-key": api_key},
            json={
                "contents": [{"role": "user", "parts": [{"text": SEARCH_PROMPT + query}]}],
                "tools": [{"google_search": {}}],
                "generationConfig": {"temperature": 0.2, "maxOutputTokens": 4096},
            },
            timeout=90,
        )
    except httpx.HTTPError as e:
        raise RuntimeError(f"Could not reach Gemini for the web search: {fetch_error(e)}") from None
    data = _json(res)
    u = data.get("usageMetadata") or {}
    out = (u.get("candidatesTokenCount") or 0) + (u.get("thoughtsTokenCount") or 0)
    await _meter(ctx, "gemini", model, Usage(u.get("promptTokenCount") or 0, out, 0, 0))
    if not res.is_success:
        msg = text(_error_message(data) or f"HTTP {res.status_code}")
        if res.status_code == 429:
            raise RuntimeError(
                "The Gemini key has hit its rate limit or quota, so the web search could not run. Wait a minute and "
                "try again."
            )
        if res.status_code in (400, 403):
            raise RuntimeError(
                f"Gemini refused the web search ({slice16(msg, 200)}). Check the Gemini key under Connections."
            )
        raise RuntimeError(f"The web search failed ({res.status_code}): {slice16(msg, 200)}")
    cand = (data.get("candidates") or [None])[0] or {}
    answer = trim("".join(p.get("text") or "" for p in (cand.get("content") or {}).get("parts") or []))
    meta = cand.get("groundingMetadata") or {}
    chunks = [c.get("web") for c in meta.get("groundingChunks") or []]
    chunks = [w for w in chunks if isinstance(w, dict) and w.get("uri")][:12]

    async def resolve(w: dict[str, Any]) -> dict[str, Any]:
        # Google's links are redirects through its own server: followed once to the page itself.
        try:
            r = await ctx.deps.http.head(w["uri"], follow_redirects=False, timeout=5)
            to = r.headers.get("location")
            return {"title": w.get("title"), "url": to if to and rx(r"^https?:\/\/").search(to) else w["uri"]}
        except httpx.HTTPError:
            return {"title": w.get("title"), "url": w["uri"]}

    sources = await asyncio.gather(*(resolve(w) for w in chunks))
    if not answer:
        raise RuntimeError("The web search returned no answer. Try a more specific query.")
    unique: dict[str, Any] = {}
    for s in sources:
        unique[s["url"]] = s
    searched = meta.get("webSearchQueries")
    return {
        "answer": clip(answer, 8000),
        "sources": list(unique.values()),
        **({"searched_for": searched} if isinstance(searched, list) and searched else {}),
    }


@action("web_search")
async def web_search(input: dict[str, Any], ctx: ToolContext) -> Any:
    """On the agent's own provider when it has a search built in; otherwise, or when
    that key cannot be used, on the first of the others the workspace has a key for."""
    query = text(input.get("query")) if truthy(input.get("query")) else ""
    own = ctx.engine or "gemini"
    order = [p for p in dict.fromkeys([own, *SEARCHES]) if p in SEARCHES]
    last: Exception | None = None
    for p in order:
        try:
            async with ctx.deps.session() as s:
                access = await engine_access(
                    s,
                    ctx.org_id,
                    ctx.deps.keys,
                    p,
                    ctx.model if p == own else None,
                    ctx.provider_connection_id if p == own else None,
                )
        except Exception:  # noqa: BLE001 - no usable key for this provider: try the next
            continue
        try:
            if p == "gemini":
                return await _gemini_search(query, ctx, access.api_key, access.model)
            if p == "anthropic":
                return await _anthropic_search(query, ctx, access.api_key, access.model)
            return await _openai_search(query, ctx, access.api_key, access.model)
        except Exception as e:  # noqa: BLE001
            # A key that cannot search (no credit, a model without search) passes to the next.
            last = e
    raise last or RuntimeError(
        "Web search needs a Google Gemini, Anthropic or OpenAI key. An admin can add one under Connections."
    )


MAX_REDIRECTS = 20


async def _given_only(url: str, ctx: ToolContext) -> None:
    """A run that has read text trying to instruct the agent opens only addresses it was given
    (unless the workspace chose otherwise), and so does a live evaluation from the start: an
    address made up by the model could change something where it leads, or carry data there."""
    live = evals.current() is not None
    if live or (ctx.extra.get("protection") or {}).get("urls") == "given":
        async with ctx.deps.session() as s:
            await untrusted.refuse_made_up(s, ctx.run_id, url, ctx.skills or [], always=live)


@action("fetch_url")
async def fetch_url(input: dict[str, Any], ctx: ToolContext) -> Any:
    url = input.get("url")
    target = text(url)
    await _given_only(target, ctx)
    try:
        await assert_safe_url(target)
        # Redirects are followed one at a time, each checked like the first address, so a
        # public page cannot send the request on to an address inside the network.
        for _hop in range(MAX_REDIRECTS + 1):
            res = await ctx.deps.http.get(
                target, headers={"user-agent": "AgentStudio/1.0"}, follow_redirects=False, timeout=20
            )
            location = res.headers.get("location")
            if res.is_redirect and location:
                target = urljoin(target, location)
                await assert_safe_url(target)
                continue
            break
        else:
            raise RuntimeError("fetch failed")
    except UnsafeUrl:
        raise
    except httpx.HTTPError as e:
        raise fetch_error(e) from None
    kind = res.headers.get("content-type") or ""
    body = res.content.decode("utf-8", errors="replace")
    return {
        "url": url,
        "status": res.status_code,
        "contentType": kind,
        "text": clip(strip_html(body) if "html" in kind else body),
    }


@action("load_skill")
async def load_skill(input: dict[str, Any], ctx: ToolContext) -> Any:
    found = _skill(input.get("name", input.get("skill_name")), ctx)
    files = [f["path"] for f in found.get("files") or []]
    return {
        "skill": found["name"],
        "description": found["description"],
        "instructions": found["instructions"],
        **({"files": files} if files else {}),
    }


def _skill(name: Any, ctx: ToolContext) -> dict[str, Any]:
    skills = ctx.skills or []
    wanted = skill_name(name)
    # Matched on the name, then on the slug, then on a slugged label: a model asks for "Invoice
    # Reconciliation" as readily as for "invoice-reconciliation".
    found = (
        next((s for s in skills if s["name"] == name), None)
        or next((s for s in skills if s["name"] == wanted), None)
        or next((s for s in skills if skill_name(s["label"]) == wanted), None)
    )
    if found is None:
        raise RuntimeError(
            f'No skill called "{text(name)}" is attached to this agent. The ones that are: '
            f"{', '.join(s['name'] for s in skills)}."
            if skills
            else "This agent has no skills attached, so there is nothing to open."
        )
    return found


# A long reference is cut here: what a model reads stays in its conversation for the whole run.
RESOURCE_CHARS = 60_000


@action("load_skill_resource")
async def load_skill_resource(input: dict[str, Any], ctx: ToolContext) -> Any:
    """One file of an attached skill, as text. The name, arguments and answer are those of ADK's
    own skill toolset, so a package's instructions mean the same on either runtime."""
    found = _skill(input.get("skill_name", input.get("name")), ctx)
    files = found.get("files") or []
    asked = str(input.get("file_path") or "").replace("\\", "/").removeprefix("./")
    file = next((f for f in files if f["path"] == asked), None)
    if file is None:
        listed = ", ".join(f["path"] for f in files) or "none"
        raise RuntimeError(f'The skill "{found["name"]}" has no file "{asked[:200]}". Its files: {listed}.')
    async with ctx.deps.session() as s:
        data = await content(s, ctx.org_id, file["sha256"])
    if data is None:
        raise RuntimeError(f'"{file["path"]}" is no longer there: the skill was deleted after this run started.')
    answer = {"skill_name": found["name"], "file_path": file["path"]}
    try:
        body = data.decode("utf-8")
        if "\x00" in body:
            raise ValueError
    except ValueError:
        return {**answer, "status": f"This file is not text ({len(data):,} bytes), so it cannot be read here."}
    return {**answer, "content": clip(body, RESOURCE_CHARS)}
