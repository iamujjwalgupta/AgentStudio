"""Actions that reach a service outside the workspace: http_request, send_email,
post_message (Slack), post_teams_message, s3_upload_file, jira_create_issue,
jira_search_issues, github_create_issue, github_read_file, kv_get and kv_set, as
src/lib/tools.ts carries them out. Every one of them that changes something is
held for a person's approval by the engine before it gets here.

Under the action log (Phase 1b stage 7) a call carries its action key (ctx.extra["action_key"]):
jira_create_issue and github_create_issue put it on the issue as a marker and, when repeated
after a run stopped (actions.retry_since()), look for their own issue before making one;
http_request sends it as an Idempotency-Key where the connection says the API honours one;
send_email uses it as the Message-ID."""

import asyncio
import base64
import math
import smtplib
import uuid
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import getaddresses
from typing import Any
from urllib.parse import parse_qsl, quote, quote_plus, urljoin, urlsplit, urlunsplit

import httpx

from app.engine.actions import GATEWAY_UNKNOWN, CannotTell, OutcomeUnknown, retry_since
from app.engine.context import ToolContext
from app.export.js import stringify, text, truthy
from app.integrations import redis_store
from app.integrations.s3 import sign_request
from app.sandbox.js import JsonError, json_parse, rx
from app.security.ssrf import assert_safe_url
from app.staging import sink
from app.tools.actions_basic import clip, fetch_error
from app.tools.actions_data import config_of, conn_of, secret_of
from app.tools.call_class import READS, http_retries
from app.tools.registry import action

SMTP_TIMEOUT = 30
# What encodeURIComponent leaves as it is.
JS_URI_SAFE = "-_.!~*'()"
# How far either clock may be off when telling whether a list reaches back to an attempt.
SKEW = timedelta(minutes=5)
# How many of the newest issues a repeated create looks through for its own.
LOOK_BACK = 100
# Jira's search (/rest/api/3/search/jql) is eventually consistent: an issue made moments ago may
# not be listed yet, and asking for it by id (reconcileIssues) needs the id a lost answer never
# gave. Not finding an attempt younger than this is no proof it made nothing.
JIRA_INDEX_LAG = timedelta(minutes=2)
# Pages a repeated Jira create follows (the search may give fewer issues a page than asked).
JIRA_PAGES = 10


def marker(key: str) -> str:
    """What an issue made under the action log carries, so a repeat can find it."""
    return f"agent-studio-action:{key}"


def _when(value: Any) -> datetime | None:
    try:
        t = datetime.fromisoformat(text(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


# Headers that say nothing secret, sent on to another address after a redirect.
_FOR_ANYONE = frozenset({"accept", "accept-language", "content-type", "user-agent"})


def _origin(url: str) -> tuple[str, str, int | None]:
    p = urlsplit(url)
    return p.scheme, (p.hostname or "").lower(), p.port or {"http": 80, "https": 443}.get(p.scheme)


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
                before, url = url, urljoin(url, location)
                if _origin(before) != _origin(url):
                    # The connection's credentials are for its own address, not for wherever
                    # that sends the call on to (fetch drops Authorization the same way).
                    headers = {k: v for k, v in headers.items() if k.lower() in _FOR_ANYONE}
                await assert_safe_url(url)
                if res.status_code == 303 and method != "HEAD" or res.status_code in (301, 302) and method == "POST":
                    method, content = "GET", None
                    headers = {k: v for k, v in headers.items() if k.lower() != "content-type"}
                continue
            return res
    except httpx.HTTPError as e:
        raise fetch_error(e) from None
    raise RuntimeError("fetch failed")


def _refused(res: httpx.Response, message: str) -> Exception:
    """A write's error answer. A gateway answering for a target that did not (502, 504) does not
    say the change was not made: the same words, as an unknown outcome."""
    return OutcomeUnknown(message) if res.status_code in GATEWAY_UNKNOWN else RuntimeError(message)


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
    method = text(input.get("method"))
    key = ctx.extra.get("action_key")
    if key and method.upper() not in READS and http_retries(cfg) == "idempotency-key":
        # The API deduplicates on it (call_class.py): a repeat after a run stopped is one call.
        headers[text(cfg.get("idempotencyHeader") or "Idempotency-Key")] = text(key)
    res = await safe_fetch(ctx, method, url, headers=headers, content=content, seconds=30)
    if key and method.upper() not in READS and res.status_code in GATEWAY_UNKNOWN:
        # A gateway answered for a target that did not: the change may have been made. Under the
        # action log that is an unknown outcome, not an answer the model may act on by retrying.
        raise OutcomeUnknown(f"{method.upper()} {url} got HTTP {res.status_code} from a gateway, not from the API")
    raw = _body_text(res)
    try:
        parsed: Any = json_parse(raw)
    except JsonError:
        parsed = raw
    return {"status": res.status_code, "url": url, "body": clip(parsed) if isinstance(parsed, str) else parsed}


def _send_mail(
    config: dict[str, Any], password: str, to: str, subject: str, body: str, key: str | None = None
) -> dict[str, Any]:
    """As nodemailer's sendMail: implicit TLS when `secure`, otherwise STARTTLS when the
    server offers it; HTML when the body looks like HTML. In a staging drill it is kept as a
    file and never sent (app/staging/sink.py)."""
    if sink.armed():
        sink.keep("email", to=to, subject=subject, body=body)
        accepted = [addr for _, addr in getaddresses([to]) if addr]
        return {"messageId": f"<drill-{uuid.uuid4().hex}@agent-studio>", "accepted": accepted}
    host, port = str(config.get("host") or ""), int(float(config.get("port") or 587))
    user = config.get("user") or ""
    sender = config.get("from") or user
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = to
    msg["Subject"] = subject
    domain = (getaddresses([str(sender)])[0][1].rpartition("@")[2] or "localhost") if sender else "localhost"
    # Under the action log, the call's key: a message sent again after a person said it had not
    # been sent carries the same id, which mail systems that drop duplicates recognise.
    msg["Message-ID"] = f"<{key or uuid.uuid4()}@{domain}>"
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
        try:
            refused = smtp.send_message(msg)
        except smtplib.SMTPServerDisconnected as e:
            # Lost while the message was being handed over: the server may have taken it.
            raise OutcomeUnknown(str(e) or type(e).__name__) from e
        except smtplib.SMTPException:
            raise  # refused by the server, or not sendable as asked: a definite failure
        except OSError as e:  # the socket dropped or timed out mid-message: the same
            raise OutcomeUnknown(str(e) or type(e).__name__) from e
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
        ctx.extra.get("action_key"),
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
        raise _refused(res, f"Slack rejected the message: {out}")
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
        raise _refused(res, f"Teams webhook rejected the message: {_body_text(res) or f'HTTP {res.status_code}'}")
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
        raise _refused(res, f"S3 upload failed: {_body_text(res) or f'HTTP {res.status_code}'}")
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
    key = ctx.extra.get("action_key")
    auth = f"Basic {_basic(text(cfg.get('email') or ''), secret_of(ctx, c))}"
    since = retry_since()
    if key and since:
        found = await _jira_find(ctx, host, auth, text(project), text(key), since)
        if found:
            return {**found, "alreadyCreated": True}
    paragraphs = [{"type": "paragraph", "content": [{"type": "text", "text": input.get("description")}]}]
    if key:
        paragraphs.append({"type": "paragraph", "content": [{"type": "text", "text": f"({marker(text(key))})"}]})
    payload = {
        "fields": {
            "project": {"key": project},
            "summary": input.get("summary"),
            "issuetype": {"name": input.get("issueType") or "Task"},
            "description": {"type": "doc", "version": 1, "content": paragraphs},
        }
    }
    res = await _request(
        ctx,
        "POST",
        f"{host}/rest/api/3/issue",
        {"authorization": auth, "content-type": "application/json", "accept": "application/json"},
        payload,
    )
    data = _json_or_empty(res)
    if not res.is_success:
        messages = data.get("errorMessages") if isinstance(data, dict) else None
        joined = ", ".join(text(m) for m in messages) if isinstance(messages, list) else ""
        errs = joined or stringify(
            data.get("errors") if isinstance(data, dict) and data.get("errors") else f"HTTP {res.status_code}"
        )  # noqa: E501
        raise _refused(res, f"Jira issue creation failed: {errs}")
    return {"id": data.get("id"), "key": data.get("key"), "url": f"{host}/browse/{text(data.get('key'))}"}


async def _jira_find(
    ctx: ToolContext, host: str, auth: str, project: str, key: str, since: str
) -> dict[str, Any] | None:
    """The issue an earlier attempt of this call made, if it made one: the project's issues
    created since the attempt (and a margin), their descriptions searched for the marker.
    CannotTell when they cannot all be looked through, when the search cannot be read, or when
    the attempt is too recent for the search to be sure to list what it made."""
    started = _when(since)
    if started is None:
        raise CannotTell("the earlier attempt's time is not known")
    age = datetime.now(UTC) - started
    minutes = math.ceil((age + SKEW).total_seconds() / 60)
    jql = f'project = "{project}" AND created >= "-{max(minutes, 1)}m" ORDER BY created DESC'
    mark = marker(key)
    seen = 0
    token: str | None = None
    tokens: set[str] = set()
    for _page in range(JIRA_PAGES):
        url = (
            f"{host}/rest/api/3/search/jql?jql={quote(jql, safe='')}"
            f"&maxResults={LOOK_BACK - seen}&fields=summary,description"
            + (f"&nextPageToken={quote(token, safe='')}" if token else "")
        )
        try:
            res = await _request(ctx, "GET", url, {"authorization": auth, "accept": "application/json"})
        except RuntimeError as e:  # the search itself was lost: no answer either way
            raise CannotTell(f"Jira's search could not be read ({e})") from None
        data = _json_or_empty(res)
        if not res.is_success or not isinstance(data, dict):
            raise CannotTell(f"Jira's search answered HTTP {res.status_code}")
        issues = data.get("issues") or []
        for i in issues:
            if mark in stringify((i.get("fields") or {}).get("description")):
                k = text(i.get("key"))
                return {"id": i.get("id"), "key": k, "url": f"{host}/browse/{k}"}
        seen += len(issues)
        if data.get("isLast") is True:
            break
        token = data.get("nextPageToken") if isinstance(data.get("nextPageToken"), str) else None
        if not token or token in tokens or not issues:
            raise CannotTell("Jira's search did not say whether it listed every issue")
        tokens.add(token)
        if seen >= LOOK_BACK:
            raise CannotTell(f"more than {LOOK_BACK} issues were created in {project} since, too many to look through")
    else:
        raise CannotTell(f"Jira's search gave more pages than {JIRA_PAGES}")
    if age < JIRA_INDEX_LAG:
        raise CannotTell(
            f"the earlier attempt was {max(int(age.total_seconds()), 0)} seconds ago, too recent for "
            "Jira's search to be sure to list an issue it made"
        )
    return None


@action("jira_search_issues")
async def jira_search_issues(input: dict[str, Any], ctx: ToolContext) -> Any:
    c = conn_of(ctx, "jira", input.get("connection"))
    cfg = config_of(c)
    host = _jira_host(cfg)
    limit = input.get("limit")
    most = min(limit if truthy(limit) and isinstance(limit, (int, float)) else 20, 50)
    jql = text(input.get("jql"))
    url = (
        f"{host}/rest/api/3/search/jql?jql={quote(jql, safe=JS_URI_SAFE)}&maxResults={most}"
        "&fields=summary,status,assignee,created,priority,issuetype"
    )
    auth = f"Basic {_basic(text(cfg.get('email') or ''), secret_of(ctx, c))}"
    res = await _request(ctx, "GET", url, {"authorization": auth, "accept": "application/json"})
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
    # The search no longer counts what matched: every match when this was the last page,
    # else Jira's approximate count (none if that cannot be had).
    total = len(issues) if data.get("isLast") is True else await _jira_count(ctx, host, auth, jql)
    return {"total": total, "count": len(issues), "issues": issues}


async def _jira_count(ctx: ToolContext, host: str, auth: str, jql: str) -> int | None:
    try:
        res = await _request(
            ctx,
            "POST",
            f"{host}/rest/api/3/search/approximate-count",
            {"authorization": auth, "content-type": "application/json", "accept": "application/json"},
            {"jql": jql},
        )
    except RuntimeError:
        return None
    data = _json_or_empty(res)
    count = data.get("count") if res.is_success and isinstance(data, dict) else None
    return int(count) if isinstance(count, int | float) and not isinstance(count, bool) else None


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
    token = secret_of(ctx, c)
    key = ctx.extra.get("action_key")
    since = retry_since()
    if key and since:
        found = await _github_find(ctx, repo, token, text(key), since)
        if found:
            return {**found, "alreadyCreated": True}
    body = input.get("body")
    if key:
        # Invisible on the issue page; found again by _github_find.
        body = f"{text(body) if body is not None else ''}\n\n<!-- {marker(text(key))} -->"
    res = await _request(
        ctx,
        "POST",
        f"https://api.github.com/repos/{repo}/issues",
        {**_github_headers(token), "content-type": "application/json"},
        {"title": input.get("title"), "body": body, "labels": input.get("labels") or []},
    )
    data = _json_or_empty(res)
    if not res.is_success:
        raise _refused(res, f"GitHub issue creation failed: {data.get('message') or f'HTTP {res.status_code}'}")
    return {
        "number": data.get("number"),
        "title": data.get("title"),
        "url": data.get("html_url"),
        "state": data.get("state"),
    }  # noqa: E501


async def _github_find(ctx: ToolContext, repo: str, token: str, key: str, since: str) -> dict[str, Any] | None:
    """The issue an earlier attempt of this call made, if it made one: the repository's newest
    issues, listed (a list is up to date at once; GitHub's search index lags), their bodies
    searched for the marker. CannotTell when the list does not reach back to the attempt."""
    started = _when(since)
    if started is None:
        raise CannotTell("the earlier attempt's time is not known")
    res = await _request(
        ctx,
        "GET",
        f"https://api.github.com/repos/{repo}/issues?state=all&sort=created&direction=desc&per_page={LOOK_BACK}",
        _github_headers(token),
    )
    data = _json_or_empty(res)
    if not res.is_success or not isinstance(data, list):
        raise CannotTell(f"GitHub's issue list answered HTTP {res.status_code}")
    mark = marker(key)
    for i in data:
        if isinstance(i, dict) and mark in text(i.get("body") or ""):
            return {
                "number": i.get("number"),
                "title": i.get("title"),
                "url": i.get("html_url"),
                "state": i.get("state"),
            }
    if len(data) >= LOOK_BACK:
        oldest = _when(data[-1].get("created_at")) if isinstance(data[-1], dict) else None
        if oldest is None or oldest > started - SKEW:
            raise CannotTell(f"more than {LOOK_BACK} issues were opened in {repo} since, too many to look through")
    return None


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
