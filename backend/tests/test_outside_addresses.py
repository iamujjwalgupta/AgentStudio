"""What the server may call (app/security/ssrf.py): only the public internet for an address a
model or a web page chose, and never the cloud's metadata service for anyone."""

import socket

import httpx
import pytest

from app.engine.context import Deps, ToolContext
from app.security import ssrf
from app.security.ssrf import BlockedAddress, UnsafeUrl, assert_safe_url, outside_client
from app.tools import actions_outbound
from app.tools.actions_outbound import safe_fetch
from tests.conftest import make_settings


@pytest.mark.parametrize(
    "host",
    [
        "127.0.0.1", "10.1.2.3", "172.16.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1", "0.0.0.0",
        "198.18.0.1", "224.0.0.1", "240.0.0.1", "[::1]", "[::]", "[fd00::1]", "[fe80::1]",
        # The same IPv4 addresses inside IPv6 ones, however written.
        "[::ffff:127.0.0.1]", "[::ffff:7f00:1]", "[::ffff:a9fe:a9fe]", "[0:0:0:0:0:ffff:a9fe:a9fe]",
        "[64:ff9b::a9fe:a9fe]", "[2002:7f00:1::]",
        "localhost", "db.internal", "printer.local",
    ],
)  # fmt: skip
async def test_a_chosen_address_is_on_the_public_internet(host):
    with pytest.raises(UnsafeUrl):
        await assert_safe_url(f"http://{host}/x")


async def test_public_addresses_are_allowed():
    for host in ("93.184.216.34", "[2606:2800:220:1::1]", "[::ffff:93.184.216.34]"):
        await assert_safe_url(f"https://{host}/x")


def answers(monkeypatch, **names):
    """DNS, without asking any."""

    async def getaddrinfo(self, host, *_a, **_kw):
        if host not in names:
            raise socket.gaierror("not found")
        ip = names[host]
        return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, None, None, "", (ip, 0))]

    monkeypatch.setattr("asyncio.base_events.BaseEventLoop.getaddrinfo", getaddrinfo)


async def test_no_call_reaches_the_metadata_service(monkeypatch):
    answers(monkeypatch, **{"sneaky.example": "169.254.169.254", "jira.corp.example": "10.0.0.8"})
    asked = []

    def server(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        if request.url.host == "redirects.example":
            return httpx.Response(302, headers={"location": "http://169.254.169.254/computeMetadata/v1/"})
        return httpx.Response(200, text="ok")

    async with outside_client(transport=httpx.MockTransport(server), follow_redirects=True) as http:
        for url in ("http://169.254.169.254/", "http://[::ffff:a9fe:a9fe]/", "http://metadata.google.internal./",
                    "http://sneaky.example/", "http://[fd00:ec2::254]/", "http://100.100.100.200/"):  # fmt: skip
            with pytest.raises(BlockedAddress):
                await http.get(url)
        assert asked == []
        with pytest.raises(BlockedAddress):  # not through a redirect either
            await http.get("http://redirects.example/")
        # A connection may be on the company's own network, and an unknown name fails as it did.
        assert (await http.get("http://jira.corp.example/")).text == "ok"
        assert (await http.get("http://unknown.example/")).text == "ok"
    assert len(asked) == 3


async def test_the_app_and_its_notifications_use_that_client(client_for):
    async with client_for() as client:
        http = client._transport.app.state.http
        assert http.event_hooks["request"] == [ssrf.refuse_metadata]


async def test_credentials_are_not_sent_on_to_another_address(monkeypatch):
    async def public(_url):
        return None

    monkeypatch.setattr(actions_outbound, "assert_safe_url", public)
    seen = []

    def server(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.host, request.headers.get("authorization"), request.headers.get("x-api-key")))
        to = {"/": "https://api.example/moved", "/moved": "https://elsewhere.example/end"}.get(request.url.path)
        return httpx.Response(302, headers={"location": to}) if to else httpx.Response(200)

    async with httpx.AsyncClient(transport=httpx.MockTransport(server)) as http:
        ctx = ToolContext(Deps(None, http, make_settings()), "o", "u", {}, [])  # type: ignore[arg-type]
        headers = {"authorization": "Bearer t", "x-api-key": "k", "accept": "*/*"}
        await safe_fetch(ctx, "GET", "https://api.example/", headers=headers)
    assert seen == [("api.example", "Bearer t", "k")] * 2 + [("elsewhere.example", None, None)]
