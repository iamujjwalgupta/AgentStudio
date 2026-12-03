"""A Redis key-value store over its wire protocol (RESP), as the Next.js app talks to
it (src/lib/redis-client.ts): one command per connection, AUTH first when there is a
password, six seconds at most."""

import asyncio
import ssl
from typing import Any


class RedisError(Exception):
    pass


def _encode(args: list[str]) -> bytes:
    out = f"*{len(args)}\r\n"
    for a in args:
        out += f"${len(a.encode('utf-8'))}\r\n{a}\r\n"
    return out.encode("utf-8")


async def _reply(reader: asyncio.StreamReader) -> Any:
    line = (await reader.readline()).decode("utf-8")
    if not line:
        return None
    prefix, body = line[0], line[1:].split("\r\n")[0]
    if prefix == "+":
        return body
    if prefix == "-":
        raise RedisError(body)
    if prefix == ":":
        return int(body)
    if prefix == "$":
        n = int(body)
        if n == -1:
            return None
        return (await reader.readexactly(n + 2))[:n].decode("utf-8")
    return line.strip()


async def execute(config: dict[str, Any], password: str | None, command: list[str]) -> Any:
    host = str(config.get("host") or "").strip() or "localhost"
    try:
        port = int(float(config.get("port") or 0)) or 6379
    except (TypeError, ValueError):
        port = 6379
    use_tls = bool(config.get("tls")) or port == 6380
    # As in Next.js, the server's certificate is not checked (a known gap, listed for review).
    ctx: ssl.SSLContext | None = None
    if use_tls:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE

    async def run() -> Any:
        reader, writer = await asyncio.open_connection(host, port, ssl=ctx)
        try:
            if password and password.strip():
                writer.write(_encode(["AUTH", password.strip()]))
                await writer.drain()
                await _reply(reader)
            writer.write(_encode(command))
            await writer.drain()
            return await _reply(reader)
        finally:
            writer.close()

    try:
        return await asyncio.wait_for(run(), timeout=6)
    except TimeoutError:
        raise RedisError(f"Redis connection timed out after 6000ms ({host}:{port})") from None


async def test_redis(config: dict[str, Any], password: str | None) -> dict[str, Any]:
    try:
        res = await execute(config, password, ["PING"])
    except Exception as e:  # noqa: BLE001 - reported to the person testing, as in Next.js
        return {"ok": False, "detail": str(e) or type(e).__name__}
    if res == "PONG":
        host = config.get("host") or "localhost"
        return {"ok": True, "detail": f"Connected to Redis at {host}:{config.get('port') or 6379} (PONG)"}
    return {"ok": True, "detail": f"Redis responded: {res}"}
