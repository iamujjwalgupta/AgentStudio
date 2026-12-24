"""Loading an app "via Agent Studio": this server fetches the app's pages and serves them
under /api/apps/{id}/proxy, so an app that refuses to be framed by another site, or
whose sign-in cookies a browser blocks inside a frame, still works inside Agent Studio.
A port of src/app/api/apps/[id]/proxy, with the two fallbacks the proxied pages lean on:
/api/v1/... (an app's own API, called by root-relative path) and /assets/... (its
bundles, when a script asks for them by root-relative path).

Closed here, open in the Next.js code:
- Signing in is required, and only this workspace's apps can be loaded. Next.js loaded
  any app of any workspace by its id, for anyone, signed in or not (the /assets
  fallback also picked any workspace's most recent proxied app).
- Agent Studio's own sign-in cookie is never sent to the app, and an app cannot set a
  cookie of that name. Next.js forwarded every cookie the browser sent, so the app's
  owner received a working Agent Studio session for each visitor.
- Private, loopback and cloud-internal addresses are always refused. Next.js refused
  them only in production, and the /assets fallback never did.
- Cloud metadata headers are dropped on every path, not only the main one.

Still open: a proxied page runs as this site, so its scripts can call Agent Studio's
API as the person viewing it. Closing that needs the proxied apps served from a web
address of their own (a hosting change), which is for the security discussion."""

import re
from typing import Any
from urllib.parse import SplitResult, urljoin, urlsplit

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import text

from app.api.deps import CurrentUser, Session
from app.api.sso import COOKIE as SSO_COOKIE
from app.core.headers import mark_proxied
from app.repositories.apps import get_app
from app.security.sessions import COOKIE as SESSION_COOKIE
from app.security.ssrf import UnsafeUrl, assert_safe_url

router = APIRouter(tags=["apps"])
assets_router = APIRouter(tags=["apps"])

APP_COOKIE = "agent_studio_proxy_app_id"
_METHODS = ["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS", "HEAD"]
# Never forwarded upstream: hop-by-hop headers, the browser's list of compressions (this
# server asks for those it can decode), and those that would let a request through to
# a cloud metadata server.
_DROP_REQUEST = {"host", "connection", "content-length", "transfer-encoding", "accept-encoding"}
_METADATA = {"metadata-flavor", "x-google-metadata-request", "metadata"}
# Never passed back: framing and script rules would stop the app loading here, and the
# body is sent decoded and whole. Cookies are passed back cleaned (see _cookies). Nor what
# speaks for a whole site, because here that is Agent Studio: a script that may stand in front
# of all of it (service-worker-allowed), clearing its data, or rules for its later visits.
_DROP_RESPONSE = {"x-frame-options", "content-security-policy", "content-security-policy-report-only",
                  "transfer-encoding", "content-encoding", "content-length", "set-cookie",
                  "service-worker-allowed", "clear-site-data", "strict-transport-security",
                  "cross-origin-opener-policy", "cross-origin-embedder-policy", "cross-origin-resource-policy",
                  "permissions-policy", "report-to", "reporting-endpoints", "nel", "alt-svc", "set-login"}  # fmt: skip
# Our own cookies: kept from the app in both directions.
_OURS = {SESSION_COOKIE, APP_COOKIE, SSO_COOKIE}
# The Next.js routes that win over its /api/v1 catch-all; they move with the public API.
_PUBLIC_API = re.compile(r"^(agents/[^/]+/invoke|runs/[^/]+)$")


def _error(status: int, body: dict[str, Any]) -> JSONResponse:
    return JSONResponse(body, status_code=status)


def _host(base: SplitResult) -> str:
    """host[:port], as URL.host in JavaScript (no user name or password)."""
    return base.netloc.rsplit("@", 1)[-1]


def _origin(base: SplitResult) -> str:
    return f"{base.scheme}://{_host(base)}"


def _at(origin: str, path: str) -> str:
    """`path` on the app's own site. Leading slashes are collapsed, so a path such as
    //elsewhere.example cannot move the request to another site."""
    return origin + "/" + path.lstrip("/")


def _upstream_headers(request: Request, base: SplitResult, *, origin: str) -> dict[str, str]:
    headers: dict[str, str] = {}
    for key, value in request.headers.items():
        k = key.lower()
        if k in _DROP_REQUEST or k in _METADATA:
            continue
        if k == "cookie":
            value = _without_ours(value)
            if not value:
                continue
        headers[k] = value
    headers["host"] = _host(base)
    headers["origin"] = origin
    headers["referer"] = origin + "/"
    return headers


def _without_ours(cookie_header: str) -> str:
    kept = []
    for part in cookie_header.split(";"):
        name = part.split("=", 1)[0].strip()
        if name and name not in _OURS:
            kept.append(part.strip())
    return "; ".join(kept)


def _clean_cookie(raw: str) -> str | None:
    """An app's cookie, made to work on this site: no Domain, no Secure (so it also
    works over http on a developer's machine), SameSite=Lax, a Path. None for a cookie
    named like one of ours."""
    if raw.split("=", 1)[0].strip() in _OURS:
        return None
    s = re.sub(r"Domain=[^;]+;?\s*", "", raw, flags=re.I)
    s = re.sub(r"Secure;?\s*", "", s, flags=re.I)
    if re.search(r"SameSite=", s, re.I):
        s = re.sub(r"SameSite=[^;]+", "SameSite=Lax", s, flags=re.I)
    else:
        s += "; SameSite=Lax"
    if not re.search(r"Path=", s, re.I):
        s += "; Path=/"
    return s


def _cookies(upstream: httpx.Response, response: Response, app_id: str | None) -> None:
    for raw in upstream.headers.get_list("set-cookie"):
        cleaned = _clean_cookie(raw) if raw else None
        if cleaned:
            response.headers.append("set-cookie", cleaned)
    if app_id is not None:
        # Which app the fallbacks below serve, for requests a page makes outside its proxy path.
        response.headers.append("set-cookie", f"{APP_COOKIE}={app_id}; Path=/; SameSite=Lax; Max-Age=86400")


def _bridge(app_id: str, base: str) -> str:
    """Sends a page's root-relative requests and navigation through the proxy."""
    return f"""
<script data-agent-studio-proxy="true">
  window.__AGENT_STUDIO_APP_ID__ = "{app_id}";
  window.__AGENT_STUDIO_PROXY_BASE__ = "{base}";
  (function() {{
    const base = "{base}";

    // Intercept fetch() calls to route root-relative paths via proxy
    const originalFetch = window.fetch;
    window.fetch = function(input, init) {{
      if (typeof input === "string") {{
        if (input.startsWith("/") && !input.startsWith(base)) {{
          input = base + input;
        }}
      }} else if (input && input.url) {{
        try {{
          const parsed = new URL(input.url, window.location.origin);
          if (parsed.origin === window.location.origin && !parsed.pathname.startsWith(base)) {{
            input = new Request(base + parsed.pathname + parsed.search, init || input);
          }}
        }} catch(e) {{}}
      }}
      return originalFetch.call(this, input, init);
    }};

    // Intercept XMLHttpRequest
    const origOpen = XMLHttpRequest.prototype.open;
    XMLHttpRequest.prototype.open = function(method, url) {{
      if (typeof url === "string" && url.startsWith("/") && !url.startsWith(base)) {{
        url = base + url;
      }}
      return origOpen.apply(this, [method, url, ...Array.prototype.slice.call(arguments, 2)]);
    }};

    // Intercept history.pushState & replaceState
    const origPushState = history.pushState;
    history.pushState = function(state, title, url) {{
      if (typeof url === "string" && url.startsWith("/") && !url.startsWith(base)) {{
        url = base + url;
      }}
      return origPushState.apply(this, [state, title, url]);
    }};

    const origReplaceState = history.replaceState;
    history.replaceState = function(state, title, url) {{
      if (typeof url === "string" && url.startsWith("/") && !url.startsWith(base)) {{
        url = base + url;
      }}
      return origReplaceState.apply(this, [state, title, url]);
    }};
  }})();
</script>
"""


def _rewrite_html(html: str, app_id: str) -> str:
    base = f"/api/apps/{app_id}/proxy"
    html = html.replace('href="/assets/', f'href="{base}/assets/')
    html = html.replace('src="/assets/', f'src="{base}/assets/')
    html = html.replace('"/assets/', f'"{base}/assets/')
    html = html.replace("'/assets/", f"'{base}/assets/")
    html = html.replace('href="/favicon.ico"', f'href="{base}/favicon.ico"')
    script = _bridge(app_id, base)
    if "<head>" in html:
        return html.replace("<head>", f"<head>{script}", 1)
    if "<head " in html:
        return re.sub(r"<head([^>]*)>", lambda m: f"<head{m.group(1)}>{script}", html, count=1)
    return script + html


def _passed_back(upstream: httpx.Response) -> dict[str, str]:
    headers = {k: v for k, v in upstream.headers.items() if k.lower() not in _DROP_RESPONSE}
    headers["access-control-allow-origin"] = "*"
    return headers


async def _send(request: Request, target: str, headers: dict[str, str]) -> httpx.Response:
    body = None if request.method in ("GET", "HEAD") else await request.body()
    return await request.app.state.http.send(
        request.app.state.http.build_request(request.method, target, headers=headers, content=body),
        follow_redirects=False,
    )


@router.api_route("/apps/{app_id}/proxy", methods=_METHODS, include_in_schema=False)
@router.api_route("/apps/{app_id}/proxy/{path:path}", methods=_METHODS, include_in_schema=False)
async def proxy(app_id: str, request: Request, user: CurrentUser, session: Session, path: str = "") -> Response:
    """One page or file of an app, fetched from where it runs."""
    app = await get_app(session, user.org_id, app_id)
    if not app:
        return _error(404, {"error": "Embedded application not found"})
    base = urlsplit(app["url"])
    if base.scheme not in ("http", "https") or not base.netloc:
        return _error(500, {"error": "Invalid upstream URL configured for app"})
    origin = _origin(base)
    # The page asked for, else the app's own start page. Its query string is the request's.
    target = httpx.URL(_at(origin, path or base.path or "/"))
    try:
        await assert_safe_url(str(target))
    except UnsafeUrl as e:
        return _error(403, {"error": f"Blocked upstream: {e}"})
    if request.query_params:
        target = target.copy_with(params=dict(request.query_params))

    try:
        upstream = await _send(request, str(target), _upstream_headers(request, base, origin=origin))
    except httpx.HTTPError as e:
        return _error(502, {"error": "Failed to connect to upstream service", "detail": str(e)})

    location = upstream.headers.get("location")
    if location and 300 <= upstream.status_code < 400:
        rewritten = location
        if location.startswith(("http://", "https://")):
            to = urlsplit(location)
            if f"{to.scheme}://{to.netloc}" == origin:
                rewritten = f"/api/apps/{app_id}/proxy{to.path}" + (f"?{to.query}" if to.query else "")
        elif location.startswith("/"):
            rewritten = f"/api/apps/{app_id}/proxy{location}"
        out: Response = Response(
            status_code=upstream.status_code, headers={"location": urljoin(str(request.url), rewritten)}
        )
        _cookies(upstream, out, app_id)
        return out

    if "text/html" in upstream.headers.get("content-type", ""):
        html = _rewrite_html(upstream.text, app_id)
        out = Response(
            html,
            status_code=upstream.status_code,
            headers={"cache-control": "no-store, must-revalidate", "access-control-allow-origin": "*"},
            media_type="text/html; charset=utf-8",
        )
    else:
        out = Response(upstream.content, status_code=upstream.status_code, headers=_passed_back(upstream))
    _cookies(upstream, out, app_id)
    return out


async def _context_app(request: Request, session: Any, org_id: str) -> dict[str, Any] | None:
    """The app a page outside its proxy path belongs to: from the cookie the proxy sets,
    else the page it came from, else this workspace's most recently changed proxied app."""
    app_id = request.cookies.get(APP_COOKIE)
    if not app_id:
        m = re.search(r"/apps/([a-zA-Z0-9_-]+)", request.headers.get("referer", ""))
        app_id = m.group(1) if m else None
    app = await get_app(session, org_id, app_id) if app_id else None
    if app:
        return app
    row = (
        await session.execute(
            text(
                """select id from apps where org_id = cast(:o as uuid) and permissions = 'proxy'
                    order by updated_at desc limit 1"""
            ),
            {"o": org_id},
        )
    ).first()
    return await get_app(session, org_id, row[0]) if row else None


@router.api_route("/v1/{path:path}", methods=_METHODS, include_in_schema=False)
async def app_api(path: str, request: Request, user: CurrentUser, session: Session) -> Response:
    """An app's own /api/v1 call, made by root-relative path from a proxied page."""
    if _PUBLIC_API.match(path):
        return _error(404, {"error": "Not found"})
    mark_proxied(request.scope)
    app = await _context_app(request, session, user.org_id)
    if not app:
        return _error(404, {"error": "Application context not found"})
    base = urlsplit(app["url"])
    origin = _origin(base)
    try:
        target = httpx.URL(_at(origin, f"api/v1/{path}"))
        await assert_safe_url(str(target))
        if request.query_params:
            target = target.copy_with(params=dict(request.query_params))
        upstream = await _send(request, str(target), _upstream_headers(request, base, origin=origin))
    except (UnsafeUrl, httpx.HTTPError, ValueError) as e:
        return _error(502, {"error": "Upstream API error", "detail": str(e)})
    out = Response(upstream.content, status_code=upstream.status_code, headers=_passed_back(upstream))
    _cookies(upstream, out, None)
    return out


@assets_router.get("/assets/{path:path}", include_in_schema=False)
async def app_assets(path: str, request: Request, user: CurrentUser, session: Session) -> Response:
    """A proxied app's bundle, asked for by root-relative path from inside a script.
    (This app's own bundles are under /static, so /assets is free for this.)"""
    app = await _context_app(request, session, user.org_id)
    if not app:
        return _error(404, {"error": "Application context not found"})
    base = urlsplit(app["url"])
    origin = _origin(base)
    try:
        target = _at(origin, f"assets/{path}")
        await assert_safe_url(target)
        # Not followed: a redirect could lead to an address the check above refuses.
        upstream = await request.app.state.http.get(
            target, headers={"host": _host(base), "referer": origin + "/"}, follow_redirects=False
        )
    except (UnsafeUrl, httpx.HTTPError, ValueError) as e:
        return _error(502, {"error": "Failed to fetch asset", "detail": str(e)})
    if not upstream.is_success:
        return Response(status_code=upstream.status_code)
    return Response(
        upstream.content,
        headers={
            "content-type": upstream.headers.get("content-type", "application/octet-stream"),
            "cache-control": "public, max-age=86400, immutable",
            "access-control-allow-origin": "*",
        },
    )
