"""The API with the network off (Spike 3 replay): only the database's host resolves.

    <python> -m phase0.offline_api        # serves on 127.0.0.1:8011

Every outbound connection by name resolves through getaddrinfo first (asyncio's and
httpx's included); here that refuses any host but the database's and the loopback, and
counts each refusal in the log. A replayed run therefore cannot reach a model provider,
or anything else, without failing loudly.
"""

import logging
import os
import socket
from urllib.parse import urlparse

import uvicorn

log = logging.getLogger("phase0.offline")
_real = socket.getaddrinfo
_ALLOWED = {"localhost", "127.0.0.1", "::1"}


def _guarded(host, *args, **kwargs):  # type: ignore[no-untyped-def]
    name = host.decode() if isinstance(host, bytes) else str(host)
    if name not in _ALLOWED:
        log.error("network off: refused %s", name)
        print(f"NETWORK OFF: refused {name}", flush=True)
        raise socket.gaierror(socket.EAI_NONAME, f"network off (Phase 0 replay): {name}")
    return _real(host, *args, **kwargs)


def main() -> None:
    db = urlparse(os.environ["DATABASE_URL"].replace("+asyncpg", ""))
    if db.hostname:
        _ALLOWED.add(db.hostname)
    socket.getaddrinfo = _guarded
    print(f"network off: only {sorted(_ALLOWED)} resolve", flush=True)
    uvicorn.run("app.main:create_app", factory=True, host="127.0.0.1", port=8011, log_level="warning")


if __name__ == "__main__":
    main()
