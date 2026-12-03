"""Actions that reach a service outside the workspace: http_request, send_email,
post_message (Slack), post_teams_message, s3_upload_file, jira_create_issue,
jira_search_issues, github_create_issue, github_read_file, kv_get and kv_set, as
src/lib/tools.ts carries them out. Every one of them that changes something is
held for a person's approval by the engine before it gets here."""

import asyncio
import base64
import smtplib
import uuid
from email.message import EmailMessage
from email.utils import getaddresses
from typing import Any
from urllib.parse import parse_qsl, quote, quote_plus, urljoin, urlsplit, urlunsplit

import httpx

from app.engine.context import ToolContext
from app.export.js import stringify, text, truthy
from app.integrations import redis_store
from app.integrations.s3 import sign_request
from app.sandbox.js import JsonError, json_parse, rx
from app.security.ssrf import assert_safe_url
from app.tools.actions_basic import clip, fetch_error
from app.tools.actions_data import config_of, conn_of, secret_of
from app.tools.registry import action

SMTP_TIMEOUT = 30


async def safe_fetch(
    ctx: ToolContext,
    method: str,
    url: str,
    *,
    headers: dict[str, str],
    content: bytes | None = None,
    seconds: float = 30,
) -> httpx.Response:
    """fetch(), with every address checked like the first: a redirect cannot send the
    request on to an address inside the network. Redirects change a POST to a GET as
    fetch does (303 always; 301 and 302 for a POST)."""
    await assert_safe_url(url)
    try:
        for _hop in range(21):
            res = await ctx.deps.http.request(
                method, url, headers=headers, content=content, follow_redirects=False, timeout=seconds
            )
            location = res.headers.get("location")
            if res.status_code in (301, 302, 303, 307, 308) and location:
                url = urljoin(url, location)
                await assert_safe_url(url)
                if res.status_code == 303 and method != "HEAD" or res.status_code in (301, 302) and method == "POST":
                    method, content = "GET", None
                    headers = {k: v for k, v in headers.items() if k.lower() != "content-type"}
                continue
            return res
    except httpx.HTTPError as e:
        raise fetch_error(e) from None
    raise RuntimeError("fetch failed")


def _body_text(res: httpx.Response) -> str:
    return res.content.decode("utf-8", errors="replace")


def _json_or_empty(res: httpx.Response) -> Any:
    """res.json().catch(() => ({}))"""
    try:
        return json_parse(_body_text(res))
    except JsonError:
        return {}


def _search_params(url: str, query: dict[str, Any]) -> str:
    """url.searchParams.set(k, String(v)) for each entry, as the URL standard writes them."""
    if not query:
        return url
    parts = urlsplit(url)
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    for k, v in query.items():
        value = text(v)
        if any(p[0] == k for p in pairs):
            first = next(i for i, p in enumerate(pairs) if p[0] == k)
            pairs = [p for i, p in enumerate(pairs) if p[0] != k or i == first]
            pairs[first] = (k, value)
        else:
            pairs.append((k, value))

    def enc(s: str) -> str:
        return quote_plus(s, safe="*").replace("~", "%7E")

    return urlunsplit(parts._replace(query="&".join(f"{enc(k)}={enc(v)}" for k, v in pairs)))


@action("http_request")
async def http_request(input: dict[str, Any], ctx: ToolContext) -> Any:
    c = conn_of(ctx, "http", input.get("connection"))
    cfg = config_of(c)
    base = text(cfg.get("baseUrl") or "")
    base = base[:-1] if base.endswith("/") else base
    p = input.get("path")
    if not isinstance(p, str):
        raise TypeError("Cannot read properties of undefined (reading 'startsWith')")
    url = base + (p if p.startswith("/") else "/" + p)
    if not rx(r"^[a-z][a-z0-9+.\-]*:").search(url.lower()):
        raise TypeError("Invalid URL")
    query = input.get("query")
    url = _search_params(url, query if isinstance(query, dict) else {})
    headers: dict[str, str] = {"accept": "application/json"}
    extra = cfg.get("headers")
    if isinstance(extra, dict):
        headers.update({str(k): text(v) for k, v in extra.items()})
    token = secret_of(ctx, c)
    if token:
        scheme = text(cfg.get("authScheme") or "Bearer")
        if scheme == "header":
            headers[text(cfg.get("authHeader") or "x-api-key")] = token
        else:
            headers["authorization"] = f"{scheme} {token}"
    body = input.get("body")
    content = None
    if truthy(body):
        headers["content-type"] = "application/json"
        content = stringify(body).encode("utf-8")
    res = await safe_fetch(ctx, text(input.get("method")), url, headers=headers, content=content, seconds=30)
    raw = _body_text(res)
    try:
        parsed: Any = json_parse(raw)
    except JsonError:
        parsed = raw
    return {"status": res.status_code, "url": url, "body": clip(parsed) if isinstance(parsed, str) else parsed}


def _send_mail(config: dict[str, Any], password: str, to: str, subject: str, body: str) -> dict[str, Any]:
    """As nodemailer's sendMail: implicit TLS when `secure`, otherwise STARTTLS when the
    server offers it; HTML when the body looks like HTML."""
    host, port = str(config.get("host") or ""), int(float(config.get("port") or 587))
    user = config.get("user") or ""
    sender = config.get("from") or user
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = to
    msg["Subject"] = subject
    domain = (getaddresses([str(sender)])[0][1].rpartition("@")[2] or "localhost") if sender else "localhost"
    msg["Message-ID"] = f"<{uuid.uuid4()}@{domain}>"
    if rx(r"<[a-z][\s\S]*>", "i").search(body):
        msg.set_content(body, subtype="html")
    else:
        msg.set_content(body)
    smtp: smtplib.SMTP
    if config.get("secure"):
        smtp = smtplib.SMTP_SSL(host, port, timeout=SMTP_TIMEOUT)
    else:
        smtp = smtplib.SMTP(host, port, timeout=SMTP_TIMEOUT)
        smtp.ehlo()
        if smtp.has_extn("starttls"):
            smtp.starttls()
            smtp.ehlo()
    with smtp:
        if user:
            smtp.login(user, password)
        refused = smtp.send_message(msg)
    recipients = [addr for _, addr in getaddresses([to]) if addr]
    return {"messageId": msg["Message-ID"], "accepted": [r for r in recipients if r not in refused]}


@action("send_email")
async def send_email(input: dict[str, Any], ctx: ToolContext) -> Any:
    c = conn_of(ctx, "smtp")
    return await asyncio.to_thread(
        _send_mail,
        config_of(c),
        secret_of(ctx, c),
        text(input.get("to")),
        text(input.get("subject")),
        text(input.get("body")),
    )


async def _post_json(ctx: ToolContext, url: str, body: Any, seconds: float | None) -> httpx.Response:
    try:
        return await ctx.deps.http.post(
            url,
            headers={"content-type": "application/json"},
            content=stringify(body).encode("utf-8"),
            timeout=seconds,
        )
    except httpx.HTTPError as e:
        raise fetch_error(e) from None


@action("post_message")
async def post_message(input: dict[str, Any], ctx: ToolContext) -> Any:
    c = conn_of(ctx, "slack")
    res = await _post_json(ctx, secret_of(ctx, c), {"text": input.get("text")}, None)
    out = _body_text(res)
    if not res.is_success:
        raise RuntimeError(f"Slack rejected the message: {out}")
    return {"posted": True, "channel": config_of(c).get("channel") or c["name"]}


@action("post_teams_message")
async def post_teams_message(input: dict[str, Any], ctx: ToolContext) -> Any:
    c = conn_of(ctx, "msteams", input.get("connection"))
    title = input.get("title")
    payload = {
        "@type": "MessageCard",
        "@context": "http://schema.org/extensions",
        "themeColor": "464EB8",
        "summary": title or "Message from Agent Studio",
        **({"title": title} if truthy(title) else {}),
        "text": input.get("text"),
    }
    res = await _post_json(ctx, secret_of(ctx, c), payload, 15)
    if not res.is_success:
        raise RuntimeError(f"Teams webhook rejected the message: {_body_text(res) or f'HTTP {res.status_code}'}")
    return {"posted": True, "channel": c["name"]}


@action("s3_upload_file")
async def s3_upload_file(input: dict[str, Any], ctx: ToolContext) -> Any:
    c = conn_of(ctx, "s3", input.get("connection"))
    cfg = config_of(c)
    config = {
        "bucket": cfg.get("bucket") or "",
        "region": cfg.get("region") or "us-east-1",
        "accessKeyId": cfg.get("accessKeyId") or "",
        "endpoint": cfg.get("endpoint"),
    }
    if not config["bucket"]:
        raise RuntimeError(f'S3 connection "{c["name"]}" is missing a bucket name.')
    key = text(input.get("key"))
    payload = text(input.get("content")).encode("utf-8")
    url, headers = sign_request(
        method="PUT",
        path="/" + (key[1:] if key.startswith("/") else key),
        config=config,
        secret_access_key=secret_of(ctx, c),
        payload=payload,
        content_type=text(input.get("contentType") or "text/plain"),
    )
    try:
        res = await ctx.deps.http.put(
            url, headers={k: v for k, v in headers.items() if k != "host"}, content=payload, timeout=30
        )
    except httpx.HTTPError as e:
        raise fetch_error(e) from None
    if not res.is_success:
        raise RuntimeError(f"S3 upload failed: {_body_text(res) or f'HTTP {res.status_code}'}")
    return {"uploaded": True, "bucket": config["bucket"], "key": input.get("key"), "url": url}


def _basic(email: str, secret: str) -> str:
    return base64.b64encode(f"{email}:{secret}".encode()).decode("ascii")


def _jira_host(cfg: dict[str, Any]) -> str:
    host = text(cfg.get("host") or "")
    return host[:-1] if host.endswith("/") else host


async def _request(
    ctx: ToolContext, method: str, url: str, headers: dict[str, str], body: Any = None
) -> httpx.Response:
    try:
        return await ctx.deps.http.request(
            method,
            url,
            headers=headers,
            content=stringify(body).encode("utf-8") if body is not None else None,
            timeout=20,
        )
    except httpx.HTTPError as e:
        raise fetch_error(e) from None


@action("jira_create_issue")
async def jira_create_issue(input: dict[str, Any], ctx: ToolContext) -> Any:
    c = conn_of(ctx, "jira", input.get("connection"))
    cfg = config_of(c)
    host = _jira_host(cfg)
    project = input.get("project") or cfg.get("project")
    if not truthy(project):
        raise RuntimeError(
            f'Specify a project key or configure a default project on the Jira connection "{c["name"]}".'
        )
    payload = {
        "fields": {
            "project": {"key": project},
            "summary": input.get("summary"),
            "issuetype": {"name": input.get("issueType") or "Task"},
            "description": {
                "type": "doc",
                "version": 1,
                "content": [{"type": "paragraph", "content": [{"type": "text", "text": input.get("description")}]}],
            },
        }
    }
    res = await _request(
        ctx,
        "POST",
        f"{host}/rest/api/3/issue",
        {
            "authorization": f"Basic {_basic(text(cfg.get('email') or ''), secret_of(ctx, c))}",
            "content-type": "application/json",
            "accept": "application/json",
        },
        payload,
    )
    data = _json_or_empty(res)
    if not res.is_success:
        messages = data.get("errorMessages") if isinstance(data, dict) else None
        joined = ", ".join(text(m) for m in messages) if isinstance(messages, list) else ""
        errs = joined or stringify(
            data.get("errors") if isinstance(data, dict) and data.get("errors") else f"HTTP {res.status_code}"
        )  # noqa: E501
        raise RuntimeError(f"Jira issue creation failed: {errs}")
    return {"id": data.get("id"), "key": data.get("key"), "url": f"{host}/browse/{text(data.get('key'))}"}


@action("jira_search_issues")
async def jira_search_issues(input: dict[str, Any], ctx: ToolContext) -> Any:
    c = conn_of(ctx, "jira", input.get("connection"))
    cfg = config_of(c)
    host = _jira_host(cfg)
    limit = input.get("limit")
    most = min(limit if truthy(limit) and isinstance(limit, (int, float)) else 20, 50)
    jql = quote(text(input.get("jql")), safe="-_.!~*'()")
    url = (
        f"{host}/rest/api/3/search?jql={jql}&maxResults={most}"
        "&fields=summary,status,assignee,created,priority,issuetype"
    )
    res = await _request(
        ctx,
        "GET",
        url,
        {
            "authorization": f"Basic {_basic(text(cfg.get('email') or ''), secret_of(ctx, c))}",
            "accept": "application/json",
        },
    )
    data = _json_or_empty(res)
    if not res.is_success:
        messages = data.get("errorMessages") if isinstance(data, dict) else None
        joined = ", ".join(text(m) for m in messages) if isinstance(messages, list) else ""
        raise RuntimeError(f"Jira search failed: {joined or f'HTTP {res.status_code}'}")

    def field(i: dict[str, Any], *path: str) -> Any:
        v: Any = i.get("fields")
        for p in path:
            v = v.get(p) if isinstance(v, dict) else None
        return v

    issues = [
        {
            "key": i.get("key"),
            "summary": field(i, "summary"),
            "status": field(i, "status", "name"),
            "priority": field(i, "priority", "name"),
            "type": field(i, "issuetype", "name"),
            "assignee": field(i, "assignee", "displayName") or "Unassigned",
            "created": field(i, "created"),
            "url": f"{host}/browse/{text(i.get('key'))}",
        }
        for i in data.get("issues") or []
    ]
    return {"total": data.get("total"), "count": len(issues), "issues": issues}


def _github_headers(token: str) -> dict[str, str]:
    return {
        "authorization": f"Bearer {token}",
        "user-agent": "Agent-Studio",
        "accept": "application/vnd.github.v3+json",
    }


def _repo(input: dict[str, Any], cfg: dict[str, Any], name: str) -> str:
    repo = input.get("repo") or cfg.get("repo")
    if not truthy(repo):
        raise RuntimeError(
            f'Specify a target repo (owner/repo) or configure a default repo on GitHub connection "{name}".'
        )
    return text(repo)


@action("github_create_issue")
async def github_create_issue(input: dict[str, Any], ctx: ToolContext) -> Any:
    c = conn_of(ctx, "github", input.get("connection"))
    repo = _repo(input, config_of(c), c["name"])
    res = await _request(
        ctx,
        "POST",
        f"https://api.github.com/repos/{repo}/issues",
        {**_github_headers(secret_of(ctx, c)), "content-type": "application/json"},
        {"title": input.get("title"), "body": input.get("body"), "labels": input.get("labels") or []},
    )
    data = _json_or_empty(res)
    if not res.is_success:
        raise RuntimeError(f"GitHub issue creation failed: {data.get('message') or f'HTTP {res.status_code}'}")
    return {
        "number": data.get("number"),
        "title": data.get("title"),
        "url": data.get("html_url"),
        "state": data.get("state"),
    }  # noqa: E501


@action("github_read_file")
async def github_read_file(input: dict[str, Any], ctx: ToolContext) -> Any:
    c = conn_of(ctx, "github", input.get("connection"))
    repo = _repo(input, config_of(c), c["name"])
    p = input.get("path")
    if not isinstance(p, str):
        raise TypeError("Cannot read properties of undefined (reading 'replace')")
    clean = p[1:] if p.startswith("/") else p
    url = f"https://api.github.com/repos/{repo}/contents/{quote(clean, safe="/:@!$&'()*+,;=-._~%")}"
    if truthy(input.get("ref")):
        url += "?" + "ref=" + quote_plus(text(input["ref"]), safe="*").replace("~", "%7E")
    res = await _request(ctx, "GET", url, _github_headers(secret_of(ctx, c)))
    data = _json_or_empty(res)
    if not res.is_success:
        message = data.get("message") if isinstance(data, dict) else None
        raise RuntimeError(f"GitHub file read failed: {message or f'HTTP {res.status_code}'}")
    if isinstance(data, list):
        return {
            "type": "directory",
            "entries": [
                {"name": i.get("name"), "path": i.get("path"), "type": i.get("type"), "size": i.get("size")}
                for i in data
            ],
        }
    raw = data.get("content")
    if raw and data.get("encoding") == "base64":
        content = base64.b64decode(rx(r"[^A-Za-z0-9+/=]").sub("", raw)).decode("utf-8", errors="replace")
    else:
        content = raw or ""
    return {
        "name": data.get("name"),
        "path": data.get("path"),
        "size": data.get("size"),
        "content": clip(content, 20_000),
    }  # noqa: E501


def _full_key(cfg: dict[str, Any], key: Any) -> Any:
    prefix = cfg.get("keyPrefix")
    return f"{text(prefix)}:{text(key)}" if truthy(prefix) else key


def _redis_config(cfg: dict[str, Any]) -> dict[str, Any]:
    return {"host": cfg.get("host"), "port": cfg.get("port"), "tls": bool(cfg.get("tls"))}


@action("kv_get")
async def kv_get(input: dict[str, Any], ctx: ToolContext) -> Any:
    c = conn_of(ctx, "redis", input.get("connection"))
    cfg = config_of(c)
    key = input.get("key")
    value = await redis_store.execute(_redis_config(cfg), secret_of(ctx, c), ["GET", text(_full_key(cfg, key))])
    return {"key": key, "found": value is not None, "value": value}


@action("kv_set")
async def kv_set(input: dict[str, Any], ctx: ToolContext) -> Any:
    c = conn_of(ctx, "redis", input.get("connection"))
    cfg = config_of(c)
    key, value, ttl = input.get("key"), input.get("value"), input.get("ttlSeconds")
    args = ["SET", text(_full_key(cfg, key)), text(value)]
    if isinstance(ttl, (int, float)) and ttl > 0:
        args += ["EX", str(int(ttl // 1))]
    await redis_store.execute(_redis_config(cfg), secret_of(ctx, c), args)
    return {"key": key, "set": True, "ttlSeconds": ttl or None}
