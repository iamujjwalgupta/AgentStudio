"""Whether an address is safe for the server to call: not loopback, private,
link-local (cloud metadata), carrier-grade NAT or a local hostname, also after DNS
resolution. A port of src/lib/ssrf.ts, with its messages.

assert_safe_url is for addresses a model, a builder or a web page chose, and for AI model
services (unless ALLOW_PRIVATE_MODEL_URLS is set): only the public internet.

Addresses an admin put on a connection may be on a private network (a Jira or a database of the
company's own), so those are not held to that. What no connection may ever reach is the cloud's
metadata service, which hands out the server's own credentials: outside_client() refuses it for
every call the app makes, redirects included.
"""

import asyncio
import ipaddress
import socket
from typing import Any
from urllib.parse import urlsplit

import httpx


class UnsafeUrl(Exception):
    pass


_NAT64 = ipaddress.ip_network("64:ff9b::/96")
IP = ipaddress.IPv4Address | ipaddress.IPv6Address


def _real(ip: str) -> IP | None:
    """The address a connection to `ip` really goes to: an IPv4 address written inside an IPv6
    one (mapped, 6to4 or NAT64, in any spelling) is that IPv4 address."""
    try:
        a = ipaddress.ip_address(ip.split("%")[0])
    except ValueError:
        return None
    if isinstance(a, ipaddress.IPv6Address):
        inner = a.ipv4_mapped or a.sixtofour
        if inner is None and a in _NAT64:
            inner = ipaddress.IPv4Address(int(a) & 0xFFFFFFFF)
        return inner or a
    return a


def _private(ip: str) -> bool:
    """Not an address on the public internet (or not an address at all): this machine, private
    networks, link-local (cloud metadata), carrier-grade NAT, multicast, reserved ranges."""
    a = _real(ip)
    return a is None or not a.is_global or a.is_multicast


def _is_v4(s: str) -> bool:
    try:
        return isinstance(ipaddress.ip_address(s), ipaddress.IPv4Address)
    except ValueError:
        return False


def _is_v6(s: str) -> bool:
    try:
        return isinstance(ipaddress.ip_address(s), ipaddress.IPv6Address)
    except ValueError:
        return False


async def assert_safe_url(url: str) -> None:
    """Raises UnsafeUrl when the address must not be called."""
    try:
        parts = urlsplit(url)
        hostname = (parts.hostname or "").lower()
    except ValueError:
        raise UnsafeUrl(f'Invalid URL: "{url}"') from None
    if not parts.scheme or not parts.netloc:
        raise UnsafeUrl(f'Invalid URL: "{url}"')
    if parts.scheme not in ("http", "https"):
        raise UnsafeUrl(f'Forbidden protocol "{parts.scheme}:". Only HTTP and HTTPS are permitted.')
    if hostname in ("localhost", "metadata.google.internal", "instance-data") or hostname.endswith(
        (".localhost", ".internal", ".local")
    ):
        raise UnsafeUrl(f'Access to local or cloud internal hostname "{hostname}" is forbidden.')
    if _is_v4(hostname):
        if _private(hostname):
            raise UnsafeUrl(f'Access to private/internal IPv4 address "{hostname}" is blocked.')
        return
    if _is_v6(hostname):
        if _private(hostname):
            raise UnsafeUrl(f'Access to private/internal IPv6 address "{hostname}" is blocked.')
        return
    # Resolved, so a name that points inside the network is caught too.
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(hostname, None)
    except OSError as e:
        raise UnsafeUrl(f'DNS lookup failed for "{hostname}": {e}') from None
    if not infos:
        raise UnsafeUrl(f'DNS lookup failed for "{hostname}": Could not resolve hostname "{hostname}".')
    for family, *_rest, addr in infos:
        ip = str(addr[0])
        if family in (socket.AF_INET, socket.AF_INET6) and _private(ip):
            raise UnsafeUrl(f'Hostname "{hostname}" resolved to blocked private address "{ip}".')


# ── for every outgoing call ──────────────────────────────────────────────────────

_METADATA_HOSTS = ("metadata.google.internal", "metadata", "instance-data", "instance-data.ec2.internal")
# Not link-local, but the same service on some clouds (Alibaba, Oracle; AWS over IPv6).
_METADATA_IPS = tuple(ipaddress.ip_address(a) for a in ("100.100.100.200", "192.0.0.192", "fd00:ec2::254"))


class BlockedAddress(httpx.RequestError):
    """A call that was not made. An httpx error, so callers report it like any failed call."""


def _metadata(ip: str) -> bool:
    a = _real(ip)
    return a is not None and (a.is_link_local or a in _METADATA_IPS)


async def refuse_metadata(request: httpx.Request) -> None:
    host = request.url.host.lower().rstrip(".")
    blocked = host in _METADATA_HOSTS or _metadata(host)
    if not blocked and _real(host) is None:
        try:
            infos = await asyncio.get_running_loop().getaddrinfo(host, None)
        except OSError:
            infos = []  # the call itself will say the name cannot be found
        blocked = any(_metadata(str(addr[0])) for *_rest, addr in infos)
    if blocked:
        raise BlockedAddress(f'Access to the cloud metadata service ("{host}") is blocked.', request=request)


def outside_client(**options: Any) -> httpx.AsyncClient:
    """The client for calls to outside services. Every request is checked before it is sent,
    each redirect too."""
    return httpx.AsyncClient(event_hooks={"request": [refuse_metadata]}, **options)
