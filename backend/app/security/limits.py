"""Limits that hold across every instance of the API: how often an agent runs, and how many
wrong passwords may be tried. Counted in Postgres (limit_counters), by its clock.

Each check locks its counter's row for one short transaction of its own, so two instances
asking at the same moment are answered one after the other and never both get the last place.
"""

import hashlib
import hmac
import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.requests import Request

Sessions = async_sessionmaker[AsyncSession]

# Expired counters removed each time a new one is added: they never pile up, and no job is needed.
_SWEEP = 50


@dataclass
class _Counter:
    now: datetime
    hits: list[datetime]
    locked_until: datetime | None


async def _locked(session: AsyncSession, key: str, window: timedelta) -> _Counter:
    """The counter, created if need be, held until the transaction ends. Hits older than the
    window are left out."""
    made = await session.execute(
        text(
            """insert into limit_counters (key, expires_at) values (:k, clock_timestamp() + :w)
               on conflict (key) do nothing returning key"""
        ),
        {"k": key, "w": window},
    )
    if made.first():
        await session.execute(
            text(
                """delete from limit_counters where key in
                     (select key from limit_counters where expires_at < clock_timestamp()
                       order by expires_at limit :n for update skip locked)"""
            ),
            {"n": _SWEEP},
        )
    while True:
        row = (
            await session.execute(
                text("select hits, locked_until from limit_counters where key = :k for update"), {"k": key}
            )
        ).first()
        if row:
            break
        # Another instance swept or cleared it in between.
        await session.execute(
            text(
                "insert into limit_counters (key, expires_at) values (:k, clock_timestamp() + :w)"
                " on conflict (key) do nothing"
            ),
            {"k": key, "w": window},
        )
    # Read after the lock was won: the wait for it can be longer than what is being counted.
    now = (await session.execute(text("select clock_timestamp()"))).scalar_one()
    locked = row.locked_until if row.locked_until and row.locked_until > now else None
    return _Counter(now, sorted(h for h in row.hits if now - h < window), locked)


async def _store(session: AsyncSession, key: str, c: _Counter, window: timedelta) -> None:
    last = max([c.now + window, *([c.locked_until + window] if c.locked_until else [])])
    await session.execute(
        text(
            """update limit_counters set hits = cast(:h as timestamptz[]), locked_until = :l, expires_at = :e
                where key = :k"""
        ),
        {"k": key, "h": c.hits, "l": c.locked_until, "e": last},
    )


def _seconds(until: datetime, now: datetime) -> int:
    return max(1, math.ceil((until - now).total_seconds()))


# ── an agent's runs per minute ───────────────────────────────────────────────────

MINUTE = timedelta(minutes=1)


def _limit(v: Any) -> float:
    """A limit from an agent's settings; 0 when there is none."""
    try:
        n = float(v or 0)
    except (TypeError, ValueError):
        return 0
    return n if 0 < n < math.inf else 0


async def check_rate_limit(sessions: Sessions, agent_id: str, limit_rpm: Any = 60, limit_tpm: Any = None) -> dict:
    """Counts one run against an agent's limits, over a sliding minute: {allowed, remainingRpm,
    remainingTpm, retryAfterSeconds}. A refused run is not counted.

    Tokens are the ones the agent's model calls really used in the last minute (usage_events),
    so a run starts while there is room and its own calls are counted as they are made."""
    rpm, tpm = _limit(limit_rpm), _limit(limit_tpm)
    key = f"agent:{agent_id}"
    async with sessions() as s, s.begin():
        c = await _locked(s, key, MINUTE)
        left = max(0, int(rpm) - len(c.hits))
        if rpm and len(c.hits) >= rpm:
            retry = _seconds(c.hits[0] + MINUTE, c.now)
            return {"allowed": False, "remainingRpm": 0, "remainingTpm": None, "retryAfterSeconds": retry}
        room = None
        if tpm:
            used, first = (
                await s.execute(
                    text(
                        """select coalesce(sum(input_tokens + output_tokens), 0)::bigint, min(at) from usage_events
                            where agent_id = cast(:a as uuid) and not replayed and at > cast(:since as timestamptz)"""
                    ),
                    {"a": agent_id, "since": c.now - MINUTE},
                )
            ).one()
            room = max(0, int(tpm) - used)
            if used >= tpm:
                retry = _seconds((first or c.now) + MINUTE, c.now)
                return {"allowed": False, "remainingRpm": left, "remainingTpm": 0, "retryAfterSeconds": retry}
        c.hits.append(c.now)
        await _store(s, key, c, MINUTE)
        return {
            "allowed": True,
            "remainingRpm": max(0, int(rpm) - len(c.hits)),
            "remainingTpm": room,
            "retryAfterSeconds": 0,
        }


# ── wrong passwords ──────────────────────────────────────────────────────────────

# As in the Next.js app: 5 failures lock that address for that account, for 5 minutes.
MAX_FAILURES = 5
LOCK = timedelta(minutes=5)
# Failures older than this no longer count.
MEMORY = timedelta(minutes=15)
# Guessing at one account from many addresses. High enough that nobody is locked out of their
# account by a few wrong guesses made elsewhere.
MAX_ACCOUNT_FAILURES = 50


class LoginLimiter:
    """Counts an attempt before its password is looked at, and takes it back when the password
    was right. Counting only afterwards would let any number be tried at the same moment."""

    def __init__(self, sessions: Sessions, secret: str) -> None:
        self._sessions = sessions
        self._secret = secret.encode()

    def _key(self, kind: str, *parts: str) -> str:
        said = "\0".join((kind, *parts)).encode()
        return f"{kind}:{hmac.new(self._secret, b'login-limit' + said, hashlib.sha256).hexdigest()}"

    def _keys(self, ip: str, email: str) -> list[tuple[str, int]]:
        # Always in this order, so two attempts never wait for each other.
        return [
            (self._key("login-account", email), MAX_ACCOUNT_FAILURES),
            (self._key("login", ip, email), MAX_FAILURES),
        ]

    async def attempt(self, ip: str, email: str) -> int | None:
        """Seconds to wait, or None when the password may be tried (and is counted)."""
        async with self._sessions() as s, s.begin():
            counters = [(k, limit, await _locked(s, k, MEMORY)) for k, limit in self._keys(ip, email)]
            waits = [_seconds(c.locked_until, c.now) for _, _, c in counters if c.locked_until]
            if waits:
                return max(waits)
            for key, limit, c in counters:
                c.hits.append(c.now)
                if len(c.hits) >= limit:
                    c.hits = c.hits[-limit:]
                    c.locked_until = c.now + LOCK
                await _store(s, key, c, MEMORY)
        return None

    async def succeeded(self, ip: str, email: str) -> None:
        """The password was right: this address starts afresh, and the account's count loses
        only this attempt, so a person signing in does not clear someone else's guesses."""
        (account, limit), (own, _) = self._keys(ip, email)
        async with self._sessions() as s, s.begin():
            c = await _locked(s, account, MEMORY)
            c.hits = c.hits[:-1]
            if len(c.hits) < limit:
                c.locked_until = None
            await _store(s, account, c, MEMORY)
            await s.execute(text("delete from limit_counters where key = :k"), {"k": own})


def client_ip(request: Request, trusted_hops: int) -> str:
    """Who is calling. Each proxy adds the address it was called from at the end of
    X-Forwarded-For, so only the last `trusted_hops` entries were written by ours: whatever a
    caller put in the header itself comes before them and is not believed."""
    if trusted_hops > 0:
        said = [p.strip() for p in ",".join(request.headers.getlist("x-forwarded-for")).split(",") if p.strip()]
        if len(said) >= trusted_hops:
            return said[-trusted_hops]
    return request.client.host if request.client else "local"
