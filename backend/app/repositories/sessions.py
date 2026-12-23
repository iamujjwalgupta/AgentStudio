"""Sign-ins that can be ended (auth_sessions).

A password sign-in opens every workspace the person belongs to, except those whose owner requires
single sign-on. A sign-in through a workspace's identity provider opens that workspace: whoever
runs that provider decides who they say is signing in, so it must never open another's. Someone
signed in with their password who then goes through a workspace's provider has both in one session.
"""

import hashlib
import secrets
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.schedule import to_iso_string
from app.security.sessions import MAX_AGE, Token

# How often a session's "last used" is written: not on every request.
SEEN = timedelta(minutes=5)
# How long a platform administrator's password check lasts (app/api/platform.py).
PLATFORM_FOR = timedelta(minutes=30)
# Ended and expired sessions are kept this long, to be shown and looked into, then removed.
KEPT = "30 days"


@dataclass(frozen=True)
class SignIn:
    """The session behind a request."""

    id: str
    everywhere: bool
    org_ids: tuple[str, ...] = ()
    method: str = "password"
    expires_at: datetime | None = None
    platform_token_hash: str | None = field(default=None, repr=False)
    platform_until: datetime | None = None


async def start(
    session: AsyncSession,
    user_id: str,
    *,
    method: str,
    ip: str,
    user_agent: str,
    everywhere: bool,
    org_ids: tuple[str, ...] = (),
    until: datetime | None = None,
) -> SignIn:
    """`until`: when it ends, if that is sooner than a new sign-in's seven days."""
    sid = str(uuid.uuid4())
    await session.execute(
        text(
            """insert into auth_sessions (id, user_id, method, everywhere, org_ids, ip, user_agent, expires_at)
               values (cast(:i as uuid), cast(:u as uuid), :m, :e, cast(cast(:o as text[]) as uuid[]), :ip, :ua,
                       least(now() + make_interval(secs => :s), cast(:until as timestamptz)))"""
        ),
        {
            "until": until, "i": sid, "u": user_id, "m": method, "e": everywhere, "o": list(org_ids), "ip": ip[:100],
            "ua": user_agent[:300], "s": MAX_AGE,
        },
    )  # fmt: skip
    await session.execute(
        text(
            f"""delete from auth_sessions where id in
                  (select id from auth_sessions where expires_at < now() - interval '{KEPT}'
                    order by expires_at limit 50 for update skip locked)"""
        )
    )
    return SignIn(sid, everywhere, org_ids, method)


async def behind(session: AsyncSession, token: Token, valid_from: datetime | None) -> SignIn | None:
    """The session a token belongs to, while it stands."""
    row = (
        (
            await session.execute(
                text(
                    """select user_id::text as user_id, everywhere, org_ids::text[] as org_ids, method, last_seen_at,
                              expires_at,
                              platform_token_hash, platform_until,
                              (revoked_at is not null or expires_at < now()) as over
                         from auth_sessions where id = cast(:i as uuid)"""
                ),
                {"i": token.session_id},
            )
        )
        .mappings()
        .first()
    )
    if not token.named:
        # From before sessions were kept, or made by the Next.js app: good until it is ended here.
        if row or (valid_from and token.issued_at < valid_from.timestamp()):
            return None
        ends = datetime.fromtimestamp(token.issued_at + MAX_AGE, UTC)
        return SignIn(token.session_id, everywhere=True, expires_at=ends)
    if row is None or row["over"] or row["user_id"] != token.user_id or row["everywhere"] == token.limited:
        return None
    if datetime.now(UTC) - row["last_seen_at"] > SEEN:
        await session.execute(
            text("update auth_sessions set last_seen_at = now() where id = cast(:i as uuid)"), {"i": token.session_id}
        )
        await session.commit()  # at once: a long request must not hold the row for the others
    return SignIn(
        token.session_id,
        row["everywhere"],
        tuple(row["org_ids"] or ()),
        row["method"],
        row["expires_at"],
        row["platform_token_hash"],
        row["platform_until"],
    )


async def end(session: AsyncSession, token: Token, why: str) -> None:
    """Ends the session a token belongs to, so a copy of the token is no use to anyone."""
    if token.named:
        await session.execute(
            text(
                """update auth_sessions set revoked_at = now(), revoked_why = :w, platform_token_hash = null
                    where id = cast(:i as uuid) and revoked_at is null"""
            ),
            {"i": token.session_id, "w": why},
        )
        return
    await session.execute(
        text(
            """insert into auth_sessions (id, user_id, method, everywhere, expires_at, revoked_at, revoked_why)
               select cast(:i as uuid), id, 'password', true, now() + make_interval(secs => :s), now(), :w
                 from users where id = cast(:u as uuid)
               on conflict (id) do nothing"""
        ),
        {"i": token.session_id, "u": token.user_id, "s": MAX_AGE, "w": why},
    )


async def end_one(session: AsyncSession, user_id: str, session_id: str, why: str) -> bool:
    row = await session.execute(
        text(
            """update auth_sessions set revoked_at = now(), revoked_why = :w, platform_token_hash = null
                where id = cast(:i as uuid) and user_id = cast(:u as uuid) and revoked_at is null returning id"""
        ),
        {"i": session_id, "u": user_id, "w": why},
    )
    return row.first() is not None


async def end_all(session: AsyncSession, user_id: str, why: str, *, but: str | None = None) -> int:
    """Ends every session of a person (`but` one), those of the Next.js app's tokens too. How many
    of the kept ones were ended."""
    rows = await session.execute(
        text(
            """update auth_sessions set revoked_at = now(), revoked_why = :w, platform_token_hash = null
                where user_id = cast(:u as uuid) and revoked_at is null
                  and id is distinct from cast(cast(:b as text) as uuid) returning id"""
        ),
        {"u": user_id, "w": why, "b": but},
    )
    ended = len(rows.all())
    await session.execute(
        text("update users set sessions_valid_from = now() where id = cast(:u as uuid)"), {"u": user_id}
    )
    return ended


async def end_for_workspace(session: AsyncSession, user_id: str, org_id: str, why: str) -> None:
    """Takes a workspace out of a person's sign-ins through its identity provider, and ends those
    that opened nothing else."""
    await session.execute(
        text(
            """update auth_sessions
                  set org_ids = array_remove(org_ids, cast(:o as uuid)),
                      revoked_at = case when not everywhere and org_ids <@ array[cast(:o as uuid)] then now() end,
                      revoked_why = case when not everywhere and org_ids <@ array[cast(:o as uuid)] then :w end
                where user_id = cast(:u as uuid) and revoked_at is null and cast(:o as uuid) = any(org_ids)"""
        ),
        {"u": user_id, "o": org_id, "w": why},
    )


async def end_provider(session: AsyncSession, org_id: str, why: str) -> None:
    """Ends what a workspace's identity provider opened, for everyone: it was changed or switched off."""
    await session.execute(
        text(
            """update auth_sessions
                  set org_ids = array_remove(org_ids, cast(:o as uuid)),
                      revoked_at = case when not everywhere and org_ids <@ array[cast(:o as uuid)] then now() end,
                      revoked_why = case when not everywhere and org_ids <@ array[cast(:o as uuid)] then :w end
                where revoked_at is null and expires_at > now() and cast(:o as uuid) = any(org_ids)"""
        ),
        {"o": org_id, "w": why},
    )


async def mine(session: AsyncSession, user_id: str, current: str) -> list[dict[str, Any]]:
    """A person's own sign-ins that still stand, the newest first."""
    rows = (
        (
            await session.execute(
                text(
                    """select id::text as id, method, everywhere, ip, user_agent, created_at, last_seen_at, expires_at
                         from auth_sessions
                        where user_id = cast(:u as uuid) and revoked_at is null and expires_at > now()
                        order by last_seen_at desc limit 100"""
                ),
                {"u": user_id},
            )
        )
        .mappings()
        .all()
    )
    return [
        {
            "id": r["id"],
            "current": r["id"] == current,
            "method": r["method"],
            "everywhere": r["everywhere"],
            "ip": r["ip"],
            "userAgent": r["user_agent"],
            "createdAt": to_iso_string(r["created_at"]),
            "lastSeenAt": to_iso_string(r["last_seen_at"]),
        }
        for r in rows
    ]


# ── the platform administrator's password check ────────────────────────────────


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def open_platform(session: AsyncSession, session_id: str) -> tuple[str, datetime] | None:
    """A token for the platform's administration, for this session alone and a short while. None
    for a session that is not kept here (made by the Next.js app, or before sessions were)."""
    token = secrets.token_urlsafe(32)
    until = datetime.now(UTC) + PLATFORM_FOR
    row = await session.execute(
        text(
            """update auth_sessions set platform_token_hash = :h, platform_until = :t
                where id = cast(:i as uuid) and revoked_at is null returning id"""
        ),
        {"i": session_id, "h": _hash(token), "t": until},
    )
    return (token, until) if row.first() else None


def platform_open(s: SignIn, token: str) -> bool:
    return bool(
        token
        and s.platform_token_hash
        and s.platform_until
        and s.platform_until > datetime.now(UTC)
        and secrets.compare_digest(s.platform_token_hash, _hash(token))
    )
