"""What browsers are told about every response: who may show it inside another page, and what it
may load and run.

Four kinds of response:
- A page of this app runs its own scripts and nothing else's, and no site may frame it. It may
  show apps in frames: a workspace adds any address it likes, so any web address is allowed there.
- An API response is data. Opened as a page it can load nothing and run nothing, whatever is in it.
- A page loaded "via Agent Studio" (app/api/app_proxy.py) is somebody else's page, with their own
  scripts. This app's pages may frame it, no other site may.
- The bridge script apps load (/sdk) is for other sites to use.

A header a route sets itself is kept: some sign-in redirects send a stricter Referrer-Policy.
"""

import re

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

FONTS_CSS, FONTS = "https://fonts.googleapis.com", "https://fonts.gstatic.com"
DOCS_CDN = "https://cdn.jsdelivr.net"


def _policy(**directives: str) -> str:
    return "; ".join(f"{name.replace('_', '-')} {value}" for name, value in directives.items())


PAGE = _policy(
    default_src="'self'",
    script_src="'self'",
    # Styles written on elements (React's style={…}) count as inline. Scripts never do.
    style_src=f"'self' 'unsafe-inline' {FONTS_CSS}",
    font_src=f"'self' {FONTS}",
    img_src="'self' data: blob:",
    connect_src="'self'",
    frame_src="'self' https: http:",
    worker_src="'none'",
    object_src="'none'",
    base_uri="'none'",
    form_action="'self'",
    frame_ancestors="'none'",
)
DATA = _policy(default_src="'none'", base_uri="'none'", form_action="'none'", frame_ancestors="'none'") + "; sandbox"
SHOWN_HERE = _policy(frame_ancestors="'self'")
# FastAPI's own page of the API, where developers work (Settings.dev_routes_enabled).
DOCS = _policy(
    default_src="'self'",
    script_src=f"'self' 'unsafe-inline' {DOCS_CDN}",
    style_src=f"'self' 'unsafe-inline' {DOCS_CDN}",
    img_src="'self' data: https://fastapi.tiangolo.com",
    base_uri="'none'",
    frame_ancestors="'none'",
)

# Device access nothing here uses. What an app in a frame may use (camera, clipboard …) is given to
# it on the frame itself (pages/AppViewerPage.tsx) and must not be named here: that would stop it.
PERMISSIONS = "bluetooth=(), hid=(), midi=(), payment=(), serial=(), usb=()"
HSTS = "max-age=31536000"

_PROXIED = re.compile(r"^/(api/apps/[^/]+/proxy(/|$)|assets/)")


def mark_proxied(scope: Scope) -> None:
    """Says that this response is an app's own, passed on, where its address does not."""
    scope["agent_studio.proxied"] = True


def _headers_for(scope: Scope, *, docs: bool, https: bool) -> dict[str, str]:
    path = scope["path"]
    common = {"referrer-policy": "strict-origin-when-cross-origin"}
    if https:
        common["strict-transport-security"] = HSTS
    if scope.get("agent_studio.proxied") or _PROXIED.match(path):
        # Not nosniff, nor a Cross-Origin-Resource-Policy: the app is served as it was written,
        # and in a sandboxed frame its own files come from "another" origin.
        return {**common, "content-security-policy": SHOWN_HERE, "x-frame-options": "SAMEORIGIN"}
    common |= {"x-content-type-options": "nosniff", "x-frame-options": "DENY"}
    if path.startswith("/sdk/"):
        return {**common, "content-security-policy": DATA, "cross-origin-resource-policy": "cross-origin"}
    common["cross-origin-resource-policy"] = "same-origin"
    if docs and path == "/api/docs":
        return {**common, "content-security-policy": DOCS}
    if path == "/api" or path.startswith("/api/"):
        return {**common, "content-security-policy": DATA}
    return {
        **common,
        "content-security-policy": PAGE,
        "permissions-policy": PERMISSIONS,
        # Popups stay reachable: signing in to an app in its own window (AppViewerPage) needs it.
        "cross-origin-opener-policy": "same-origin-allow-popups",
    }


class SecurityHeadersMiddleware:
    """Plain ASGI, so a response that streams (a run's live feed) is passed on as it comes."""

    def __init__(self, app: ASGIApp, *, docs: bool, https: bool) -> None:
        self.app, self.docs, self.https = app, docs, https

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in _headers_for(scope, docs=self.docs, https=self.https).items():
                    headers.setdefault(name, value)
            await send(message)

        await self.app(scope, receive, with_headers)
