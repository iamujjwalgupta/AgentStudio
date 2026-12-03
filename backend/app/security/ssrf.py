"""Whether an address is safe for the server to call: not loopback, private,
link-local (cloud metadata), carrier-grade NAT or a local hostname, also after DNS
resolution. A port of src/lib/ssrf.ts, with its messages.

Used for AI model service addresses an admin types (Azure OpenAI, OpenAI-compatible),
unless ALLOW_PRIVATE_MODEL_URLS is set.
"""

import asyncio
import ipaddress
import socket
from urllib.parse import urlsplit


class UnsafeUrl(Exception):
    pass


def _private_v4(ip: str) -> bool:
    parts = ip.split(".")
    try:
        nums = [int(p) for p in parts]
    except ValueError:
        return True
    if len(nums) != 4 or any(n < 0 or n > 255 for n in nums):
        return True
    a, b = nums[0], nums[1]
    return (
        a == 0  # current network
        or a == 127  # loopback
        or a == 10  # private
        or (a == 172 and 16 <= b <= 31)
        or (a == 192 and b == 168)
        or (a == 169 and b == 254)  # link-local, cloud metadata
        or (a == 100 and 64 <= b <= 127)  # carrier-grade NAT
        or nums == [255, 255, 255, 255]
    )


def _private_v6(ip: str) -> bool:
    n = ip.lower()
    if n in ("::1", "0:0:0:0:0:0:0:1", "::", "0:0:0:0:0:0:0:0"):
        return True
    if n.startswith("::ffff:"):
        rest = n[7:]
        if _is_v4(rest):
            return _private_v4(rest)
    if n.startswith(("fc", "fd")):  # unique local
        return True
    return n.startswith(("fe8", "fe9", "fea", "feb"))  # link-local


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
        if _private_v4(hostname):
            raise UnsafeUrl(f'Access to private/internal IPv4 address "{hostname}" is blocked.')
        return
    if _is_v6(hostname):
        if _private_v6(hostname):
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
        if (family == socket.AF_INET and _private_v4(ip)) or (family == socket.AF_INET6 and _private_v6(ip)):
            raise UnsafeUrl(f'Hostname "{hostname}" resolved to blocked private address "{ip}".')
