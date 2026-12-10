"""The network off, below the app (promoted from phase0/offline_api.py): while a replay runs,
no host name resolves but the database's and the loopback. Every outbound connection by
name resolves through getaddrinfo first (asyncio's and httpx's included), so a replayed run
cannot reach a provider, or anything else, by a path the app's HTTP client does not see.
Each refusal is counted, and the replay gate requires none.
"""

import socket
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from urllib.parse import urlparse

LOOPBACK = frozenset({"localhost", "127.0.0.1", "::1"})


@contextmanager
def network_off(database_url: str) -> Iterator[list[str]]:
    allowed = set(LOOPBACK)
    host = urlparse(database_url.replace("+asyncpg", "")).hostname
    if host:
        allowed.add(host)
    refused: list[str] = []
    real = socket.getaddrinfo

    def guarded(host: Any, *args: Any, **kwargs: Any) -> Any:
        name = host.decode() if isinstance(host, bytes) else str(host)
        if name not in allowed:
            refused.append(name)
            raise socket.gaierror(socket.EAI_NONAME, f"network off (eval replay): {name}")
        return real(host, *args, **kwargs)

    socket.getaddrinfo = guarded
    try:
        yield refused
    finally:
        socket.getaddrinfo = real
