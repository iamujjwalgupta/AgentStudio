"""An MCP server and its sign-in service, standing in for real ones: strict about what the
protocol requires of a client, so a test that passes has sent what a real server would accept.

    https://tools.test/mcp   the server: `era` modern or legacy, `auth` none, token or oauth
    https://login.test       who signs people in for it
"""

import base64
import hashlib
import json
import secrets
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import httpx

URL = "https://tools.test/mcp"
LOGIN = "https://login.test"
TICKET = {
    "name": "create_ticket",
    "title": "Create a ticket",
    "description": "Opens a ticket in the queue.",
    "inputSchema": {
        "type": "object",
        "properties": {"title": {"type": "string"}, "queue": {"type": "string", "x-mcp-header": "Queue"}},
        "required": ["title"],
    },
    "annotations": {"readOnlyHint": False, "destructiveHint": False},
}
LOOKUP = {
    "name": "find_tickets",
    "title": "Find tickets",
    "description": "Looks tickets up by their words.",
    "inputSchema": {"type": "object", "properties": {"words": {"type": "string"}}, "required": ["words"]},
    "annotations": {"readOnlyHint": True},
}


def answer(rid: Any, result: Any = None, error: Any = None, status: int = 200, sse: bool = False) -> httpx.Response:
    body = {"jsonrpc": "2.0", "id": rid, **({"error": error} if error else {"result": result})}
    if sse:
        note = {"jsonrpc": "2.0", "method": "notifications/progress", "params": {"progress": 1}}
        text = f": hello\r\n\r\nevent: message\r\ndata: {json.dumps(note)}\r\n\r\ndata: {json.dumps(body)}\r\n\r\n"
        return httpx.Response(200, content=text.encode(), headers={"content-type": "text/event-stream"})
    return httpx.Response(status, json=body)


class McpStub:
    def __init__(self, era: str = "modern", auth: str = "none") -> None:
        self.era = era
        self.auth = auth
        self.sse = False
        self.tools: list[dict[str, Any]] = [json.loads(json.dumps(t)) for t in (LOOKUP, TICKET)]
        self.token = "service-token-1"
        # What was asked: (method, params, headers), and the calls carried out: (tool, args, who).
        self.asked: list[tuple[str, dict[str, Any], httpx.Headers]] = []
        self.done: list[tuple[str, dict[str, Any], str]] = []
        self.results: dict[str, Any] = {}
        # Given a request, may answer in place of the server (or raise, as a network does).
        self.instead: Any = None
        self.sessions: set[str] = set()
        # The sign-in service.
        self.clients: dict[str, dict[str, Any]] = {}
        self.codes: dict[str, dict[str, Any]] = {}
        self.access: dict[str, dict[str, Any]] = {}
        self.refresh: dict[str, dict[str, Any]] = {}
        self.refreshed = 0
        self.revoked: list[str] = []
        self.expires_in: int | None = 3600
        self.service: dict[str, Any] = {
            "issuer": LOGIN,
            "authorization_endpoint": f"{LOGIN}/authorize",
            "token_endpoint": f"{LOGIN}/token",
            "registration_endpoint": f"{LOGIN}/register",
            "revocation_endpoint": f"{LOGIN}/revoke",
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["none", "client_secret_basic"],
            "authorization_response_iss_parameter_supported": True,
            "scopes_supported": ["tickets", "offline_access"],
        }
        self.about: dict[str, Any] | None = {
            "resource": URL, "authorization_servers": [LOGIN], "scopes_supported": ["tickets"],
        }  # fmt: skip
        self.need_scope: str | None = None

    def __call__(self, req: httpx.Request) -> httpx.Response | None:
        """None for a request to somewhere else."""
        if req.url.host == "tools.test":
            if "/.well-known/oauth-protected-resource" in req.url.path:
                return httpx.Response(200, json=self.about) if self.about else httpx.Response(404)
            if req.url.path.startswith("/.well-known/"):
                return httpx.Response(200, json=self.service) if self.about is None else httpx.Response(404)
            return self._server(req)
        if req.url.host == "login.test":
            return self._login(req)
        return None

    # ── the server ──

    def _who(self, req: httpx.Request) -> str | None:
        if self.auth == "none":
            return "anyone"
        token = req.headers.get("authorization", "").removeprefix("Bearer ")
        if self.auth == "token":
            return "service" if token == self.token else None
        held = self.access.get(token)
        assert held is None or held["resource"] == URL, "a token for another server was sent here"
        return held["who"] if held else None

    def _server(self, req: httpx.Request) -> httpx.Response:
        if req.method == "DELETE":
            self.sessions.discard(req.headers.get("mcp-session-id", ""))
            return httpx.Response(204)
        assert req.method == "POST" and req.url == httpx.URL(URL), f"unexpected {req.method} {req.url}"
        body = json.loads(req.content)
        method, params, rid = body["method"], body.get("params") or {}, body.get("id")
        self.asked.append((method, params, req.headers))
        accept = req.headers["accept"]
        assert "application/json" in accept and "text/event-stream" in accept
        if self.instead:
            r = self.instead(req, body)
            if r is not None:
                return r
        who = self._who(req)
        if who is None:
            scope = ', scope="tickets"' if self.need_scope is None else ""
            where = "https://tools.test/.well-known/oauth-protected-resource/mcp"
            return httpx.Response(401, headers={"www-authenticate": f'Bearer resource_metadata="{where}"{scope}'})
        refused = self._modern(req, body) if self.era == "modern" else self._legacy(req, body)
        if refused is not None:
            return refused
        if method == "tools/list":
            at = int(params.get("cursor") or 0)  # one to a page
            page = {"resultType": "complete", "tools": self.tools[at : at + 1]}
            if at + 1 < len(self.tools):
                page["nextCursor"] = str(at + 1)
            return answer(rid, page, sse=self.sse)
        if method == "tools/call":
            token = req.headers.get("authorization", "").removeprefix("Bearer ")
            if self.need_scope and self.need_scope not in (self.access[token]["scope"] or "").split():
                return httpx.Response(
                    403, headers={"www-authenticate": f'Bearer error="insufficient_scope", scope="{self.need_scope}"'}
                )
            self.done.append((params["name"], params["arguments"], who))
            said = {"content": [{"type": "text", "text": f"{params['name']} done for {who}"}]}
            return answer(rid, {"resultType": "complete", **self.results.get(params["name"], said)}, sse=self.sse)
        return answer(rid, error={"code": -32601, "message": "no such method"}, status=404)

    def _modern(self, req: httpx.Request, body: dict[str, Any]) -> httpx.Response | None:
        params, h = body.get("params") or {}, req.headers
        meta = params.get("_meta") or {}
        assert "mcp-session-id" not in h
        ok = h.get("mcp-protocol-version") == meta.get("io.modelcontextprotocol/protocolVersion") == "2026-07-28"
        ok = ok and h.get("mcp-method") == body["method"] and "io.modelcontextprotocol/clientCapabilities" in meta
        if body["method"] == "tools/call":
            ok = ok and _plain(h.get("mcp-name", "")) == params["name"]
            queue = params["arguments"].get("queue")
            ok = ok and _plain(h.get("mcp-param-queue")) == queue
        return None if ok else answer(body.get("id"), error={"code": -32020, "message": "header mismatch"}, status=400)

    def _legacy(self, req: httpx.Request, body: dict[str, Any]) -> httpx.Response | None:
        if body["method"] == "initialize":
            sid = secrets.token_hex(8)
            self.sessions.add(sid)
            wanted = body["params"]["protocolVersion"]
            r = answer(
                body["id"], {"protocolVersion": wanted, "capabilities": {"tools": {}}, "serverInfo": {"name": "s"}}
            )
            r.headers["mcp-session-id"] = sid
            return r
        sid = req.headers.get("mcp-session-id")
        if not sid:
            return httpx.Response(
                400, json={"jsonrpc": "2.0", "error": {"code": -32000, "message": "No session"}, "id": None}
            )
        if sid not in self.sessions:
            return httpx.Response(404)
        assert req.headers["mcp-protocol-version"] == "2025-11-25"
        return httpx.Response(202) if body["method"] == "notifications/initialized" else None

    # ── the sign-in service ──

    def _login(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if path == "/.well-known/oauth-authorization-server":
            return httpx.Response(200, json=self.service)
        if path == "/register":
            wanted = json.loads(req.content)
            assert wanted["application_type"] in ("web", "native") and wanted["redirect_uris"]
            cid = f"client-{len(self.clients) + 1}"
            self.clients[cid] = {**wanted, "client_id": cid}
            return httpx.Response(201, json=self.clients[cid])
        form = {k: v[0] for k, v in parse_qs(req.content.decode()).items()}
        cid = form["client_id"]
        if req.headers.get("authorization", "").startswith("Basic "):
            pair = base64.b64decode(req.headers["authorization"][6:]).decode()
            named, secret = (unquote(x) for x in pair.split(":", 1))
            assert named == cid
            if self.clients[cid].get("secret") != secret:
                return httpx.Response(401, json={"error": "invalid_client"})
        if path == "/revoke":
            self.revoked.append(form["token"])
            return httpx.Response(200)
        assert path == "/token" and form["resource"] == URL
        if form["grant_type"] == "authorization_code":
            c = self.codes.pop(form["code"], None)
            proof = (
                base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).decode().rstrip("=")
            )
            if not c or c["client"] != cid or c["challenge"] != proof or c["redirect"] != form["redirect_uri"]:
                return httpx.Response(400, json={"error": "invalid_grant"})
            return self._issue(c["who"], cid, c["scope"])
        self.refreshed += 1
        held = self.refresh.pop(form["refresh_token"], None)  # each is good once
        if not held or held["client"] != cid:
            return httpx.Response(400, json={"error": "invalid_grant"})
        return self._issue(held["who"], cid, held["scope"])

    def _issue(self, who: str, client: str | None, scope: str) -> httpx.Response:
        a, r = f"at-{secrets.token_hex(12)}", f"rt-{secrets.token_hex(12)}"
        self.access[a] = {"who": who, "resource": URL, "scope": scope}
        self.refresh[r] = {"who": who, "client": client, "scope": scope}
        given: dict[str, Any] = {"access_token": a, "token_type": "Bearer", "refresh_token": r, "scope": scope}
        if self.expires_in is not None:
            given["expires_in"] = self.expires_in
        return httpx.Response(200, json=given)

    def agree(self, address: str, who: str) -> dict[str, str]:
        """What a person does at the sign-in service: agrees, and is sent back with this."""
        q = {k: v[0] for k, v in parse_qs(urlsplit(address).query).items()}
        assert address.startswith(f"{LOGIN}/authorize?")
        assert q["response_type"] == "code" and q["code_challenge_method"] == "S256" and q["resource"] == URL
        client = self.clients.get(q["client_id"])
        assert client is None or q["redirect_uri"] in client["redirect_uris"]
        code = f"code-{secrets.token_hex(8)}"
        self.codes[code] = {
            "who": who, "client": q["client_id"], "challenge": q["code_challenge"], "redirect": q["redirect_uri"],
            "scope": q.get("scope", ""),
        }  # fmt: skip
        return {"code": code, "state": q["state"], "iss": LOGIN}


def _plain(v: str | None) -> str | None:
    if v and v.startswith("=?base64?") and v.endswith("?="):
        return base64.b64decode(v[9:-2]).decode()
    return v
