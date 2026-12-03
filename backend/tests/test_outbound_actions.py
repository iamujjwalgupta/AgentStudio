"""Actions that reach outside services, against stand-ins: email through a small SMTP
server, the key-value store through a small Redis server, and requests that a
redirect tries to send inside the network. (Requests to web services are compared
with the Next.js engine's, call for call, by the parity runs.)"""

import asyncio
import socketserver
import threading
from email import message_from_bytes
from typing import Any

import httpx
import pytest

from app.engine.context import Deps, ToolContext
from app.security.crypto import encrypt
from app.security.ssrf import UnsafeUrl
from app.tools.actions_outbound import _search_params
from app.tools.registry import tool_by_id
from tests.conftest import make_settings

SETTINGS = make_settings()
SECRET = SETTINGS.auth_secret.get_secret_value()


def ctx_with(*connections: dict[str, Any], http: httpx.AsyncClient | None = None) -> ToolContext:
    rows = {}
    for n, c in enumerate(connections):
        rows[f"c{n}"] = {
            "id": f"c{n}",
            "name": c.get("name", c["kind"]),
            "kind": c["kind"],
            "config": c.get("config", {}),
            "secret_enc": encrypt(c["secret"], SECRET) if c.get("secret") else None,
        }
    deps = Deps(None, http or httpx.AsyncClient(), SETTINGS)  # type: ignore[arg-type]
    return ToolContext(deps=deps, org_id="o", user_id="u", connections=rows, skills=[])


async def run(tool: str, input: dict[str, Any], ctx: ToolContext) -> Any:
    d = tool_by_id(tool)
    assert d is not None
    return await d.run(input, ctx)


# ── email ────────────────────────────────────────────────────────────────────────


class _Smtp(socketserver.StreamRequestHandler):
    received: list[dict[str, Any]] = []

    def handle(self) -> None:
        w = self.wfile.write
        w(b"220 stand-in ready\r\n")
        mail: dict[str, Any] = {"rcpt": []}
        while True:
            line = self.rfile.readline()
            if not line:
                return
            cmd = line.decode().strip()
            upper = cmd.upper()
            if upper.startswith(("EHLO", "HELO")):
                w(b"250-stand-in\r\n250 AUTH PLAIN LOGIN\r\n")
            elif upper.startswith("AUTH"):
                mail["auth"] = cmd
                w(b"235 ok\r\n")
            elif upper.startswith("MAIL FROM"):
                mail["from"] = cmd
                w(b"250 ok\r\n")
            elif upper.startswith("RCPT TO"):
                mail["rcpt"].append(cmd)
                w(b"550 no such mailbox\r\n" if "nobody@" in cmd else b"250 ok\r\n")
            elif upper == "DATA":
                w(b"354 go ahead\r\n")
                data = b""
                while True:
                    chunk = self.rfile.readline()
                    if chunk == b".\r\n":
                        break
                    data += chunk
                mail["data"] = data
                _Smtp.received.append(mail)
                w(b"250 queued\r\n")
            elif upper == "QUIT":
                w(b"221 bye\r\n")
                return
            else:
                w(b"250 ok\r\n")


@pytest.fixture
def smtp_server():
    _Smtp.received = []
    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _Smtp)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_address[1]
    server.shutdown()
    server.server_close()


async def test_sending_an_email(smtp_server):
    ctx = ctx_with(
        {
            "kind": "smtp",
            "secret": "pw",
            "config": {"host": "127.0.0.1", "port": smtp_server, "user": "ap@acme.test", "from": "AP <ap@acme.test>"},
        }
    )
    out = await run(
        "send_email",
        {"to": "a@x.test, Bea <b@x.test>, nobody@x.test", "subject": "Hold INV-2", "body": "<p>Hold it</p>"},
        ctx,
    )
    assert out["accepted"] == ["a@x.test", "b@x.test"]
    assert out["messageId"].startswith("<") and out["messageId"].endswith("@acme.test>")
    [mail] = _Smtp.received
    assert mail["auth"].startswith("AUTH PLAIN")
    msg = message_from_bytes(mail["data"])
    assert msg["Subject"] == "Hold INV-2" and msg["From"] == "AP <ap@acme.test>"
    assert msg.get_content_type() == "text/html"

    _Smtp.received = []
    await run("send_email", {"to": "a@x.test", "subject": "Plain", "body": "Just text, 5 < 6"}, ctx)
    assert message_from_bytes(_Smtp.received[0]["data"]).get_content_type() == "text/plain"


# ── the key-value store ──────────────────────────────────────────────────────────


async def test_reading_and_writing_the_key_value_store():
    store: dict[str, str] = {}
    seen: list[list[str]] = []

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        while True:
            head = await reader.readline()
            if not head:
                break
            args = []
            for _ in range(int(head[1:])):
                n = int((await reader.readline())[1:])
                args.append((await reader.readexactly(n + 2))[:-2].decode())
            seen.append(args)
            if args[0] == "AUTH":
                writer.write(b"+OK\r\n" if args[1] == "s3cret" else b"-WRONGPASS invalid password\r\n")
            elif args[0] == "SET":
                store[args[1]] = args[2]
                writer.write(b"+OK\r\n")
            elif args[0] == "GET":
                v = store.get(args[1])
                writer.write(b"$-1\r\n" if v is None else f"${len(v.encode())}\r\n{v}\r\n".encode())
            await writer.drain()
        writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        config = {"host": "127.0.0.1", "port": port, "keyPrefix": "ap"}
        ctx = ctx_with({"kind": "redis", "secret": "s3cret", "config": config})
        assert await run("kv_set", {"key": "last", "value": "INV-2", "ttlSeconds": 60.7}, ctx) == {
            "key": "last",
            "set": True,
            "ttlSeconds": 60.7,
        }
        assert await run("kv_get", {"key": "last"}, ctx) == {"key": "last", "found": True, "value": "INV-2"}
        assert await run("kv_get", {"key": "none"}, ctx) == {"key": "none", "found": False, "value": None}
        assert ["SET", "ap:last", "INV-2", "EX", "60"] in seen
        wrong = ctx_with({"kind": "redis", "secret": "nope", "config": {"host": "127.0.0.1", "port": port}})
        with pytest.raises(Exception, match="WRONGPASS"):
            await run("kv_get", {"key": "last"}, wrong)


# ── requests that a redirect sends inside the network ────────────────────────────


async def test_a_redirect_cannot_send_a_request_inside_the_network(monkeypatch):
    async def public(url: str) -> None:
        if "127.0.0.1" in url or "169.254" in url:
            raise UnsafeUrl("that address is private")

    monkeypatch.setattr("app.tools.actions_outbound.assert_safe_url", public)
    monkeypatch.setattr("app.tools.actions_basic.assert_safe_url", public)
    calls: list[str] = []

    def outside(req: httpx.Request) -> httpx.Response:
        calls.append(str(req.url))
        return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data/"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(outside)) as http:
        api = ctx_with({"kind": "http", "config": {"baseUrl": "https://example.com"}}, http=http)
        with pytest.raises(UnsafeUrl):
            await run("http_request", {"method": "GET", "path": "/x"}, api)
        with pytest.raises(UnsafeUrl):
            await run("fetch_url", {"url": "https://example.com/page"}, api)
    # Each time, only the public address was asked; the redirect was refused before it was followed.
    assert calls == ["https://example.com/x", "https://example.com/page"]


def test_query_strings_are_written_as_the_url_standard_writes_them():
    assert _search_params("https://e.test/a", {"q": "a b~*", "n": 2}) == "https://e.test/a?q=a+b%7E*&n=2"
    assert _search_params("https://e.test/a?q=1&x=y&q=2", {"q": "z"}) == "https://e.test/a?q=z&x=y"
    assert _search_params("https://e.test/a?keep=1", {}) == "https://e.test/a?keep=1"
