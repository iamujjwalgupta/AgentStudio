"""Moves every stored secret to the current encryption key.

    python -m app.security.rotate            # what is sealed with which key; changes nothing
    python -m app.security.rotate --apply    # re-encrypts whatever is not on the current key
    python -m app.security.rotate --org ID   # the same, for one workspace only
    python -m app.security.rotate --new-key  # prints a new entry for ENCRYPTION_KEYS

Safe to run while the app is in use and to stop at any point: each secret is locked, opened,
sealed again and read back before it is stored, in small transactions, and a second run carries
on with what is left. A secret that cannot be opened is reported and left exactly as it was.

Ends with 0 when everything is on the current key, 1 when something is left to do or could not
be read, so a deployment can check before an old key is removed. The steps are in
backend/README.md, "Encryption keys".
"""

import argparse
import asyncio
import base64
import os
import secrets
import sys
import uuid
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.db.session import build_engine, build_sessionmaker
from app.repositories.identity import write_audit
from app.security.crypto import KEY_BYTES, VERSION, Keyring, decrypt, encrypt, key_id_of

log = structlog.get_logger(__name__)

# Rows re-encrypted in one transaction: short enough that saving a connection never waits long.
BATCH = 50
UNKNOWN = "unreadable"


@dataclass
class Report:
    current: str
    # How many secrets each key holds, before anything was changed.
    by_key: Counter[str] = field(default_factory=Counter)
    changed: int = 0
    # Connections whose secret could not be opened, by id (never by content).
    failed: list[str] = field(default_factory=list)

    @property
    def outstanding(self) -> int:
        """Secrets still not on the current key."""
        return sum(n for k, n in self.by_key.items() if k != self.current) - self.changed

    @property
    def done(self) -> bool:
        return self.outstanding == 0 and not self.failed

    def lines(self, ring: Keyring) -> list[str]:
        out = [f"New secrets are sealed with: {self.current}"]
        for key_id, n in sorted(self.by_key.items()):
            note = "" if key_id == UNKNOWN or ring.reads(key_id) else "  <- THIS KEY IS NOT IN ENCRYPTION_KEYS"
            out.append(f"  {key_id}: {n}{note}")
        if self.changed:
            out.append(f"Re-encrypted: {self.changed}")
        for cid in self.failed:
            out.append(f"Could not be opened, left as it was: connection {cid}")
        if self.done:
            out.append("Everything is on the current key.")
        else:
            out.append(f"Not on the current key: {self.outstanding}")
        return out


async def keys_in_use(session: AsyncSession, org_id: str | None = None) -> Counter[str]:
    """How many stored secrets each key id seals. Read from the text's own prefix, so
    nothing is opened."""
    rows = await session.execute(
        text(
            """select case when secret_enc like :v and array_length(string_to_array(secret_enc, '.'), 1) = 5
                           then split_part(secret_enc, '.', 2)
                           when array_length(string_to_array(secret_enc, '.'), 1) = 3 then 'auth-secret'
                           else :unknown end, count(*)
                 from connections where secret_enc is not null and secret_enc <> ''
                  and (cast(:o as uuid) is null or org_id = cast(:o as uuid)) group by 1"""
        ),
        {"v": f"{VERSION}.%", "unknown": UNKNOWN, "o": org_id},
    )
    return Counter({str(k): int(n) for k, n in rows.all()})


async def rotate(
    sessionmaker: async_sessionmaker[AsyncSession],
    ring: Keyring,
    *,
    apply: bool,
    org_id: str | None = None,
    batch: int = BATCH,
) -> Report:
    async with sessionmaker() as s:
        report = Report(current=ring.current_id, by_key=await keys_in_use(s, org_id))
    if not apply:
        return report
    after = "00000000-0000-0000-0000-000000000000"
    while True:
        async with sessionmaker() as s:
            rows = (
                await s.execute(
                    text(
                        """select id::text as id, org_id::text as org_id, name, secret_enc from connections
                            where id > cast(:after as uuid) and secret_enc is not null and secret_enc <> ''
                              and (cast(:o as uuid) is null or org_id = cast(:o as uuid))
                            order by id limit :n for update"""
                    ),
                    {"after": after, "n": batch, "o": org_id},
                )
            ).all()
            if not rows:
                return report
            after = rows[-1].id
            moved: Counter[str] = Counter()
            for row in rows:
                if key_id_of(row.secret_enc) == ring.current_id:
                    continue
                plain = decrypt(row.secret_enc, ring)
                sealed = encrypt(plain, ring) if plain else ""
                # Read back before it replaces the only copy there is.
                if not plain or decrypt(sealed, ring) != plain:
                    report.failed.append(row.id)
                    continue
                await s.execute(
                    text("update connections set secret_enc = :e where id = cast(:i as uuid)"),
                    {"e": sealed, "i": row.id},
                )
                moved[row.org_id] += 1
            for org_id, n in moved.items():
                await write_audit(
                    s, org_id, None, "System", "Re-encrypted connection secrets", "org", org_id,
                    {"key": ring.current_id, "count": n},
                )  # fmt: skip
            await s.commit()
            report.changed += sum(moved.values())


async def warn_of_missing_keys(sessionmaker: async_sessionmaker[AsyncSession], ring: Keyring) -> list[str]:
    """At start-up: the key ids stored secrets need that this app does not hold. A key removed
    too early is said here, not first by an agent whose connection stopped working."""
    try:
        async with sessionmaker() as s:
            missing = [k for k in await keys_in_use(s) if k != UNKNOWN and not ring.reads(k)]
    except Exception as e:  # noqa: BLE001 - the app starts, and answers its health check, without a database
        log.warning("encryption_keys.not_checked", error=type(e).__name__)
        return []
    if missing:
        log.error("encryption_keys.missing", key_ids=missing)
    return missing


def new_entry() -> str:
    return f"k{secrets.token_hex(3)}:{base64.b64encode(os.urandom(KEY_BYTES)).decode('ascii')}"


async def _run(settings: Settings, apply: bool, org_id: str | None) -> Report:
    engine = build_engine(settings.database_url)
    try:
        return await rotate(build_sessionmaker(engine), settings.secrets, apply=apply, org_id=org_id)
    finally:
        await engine.dispose()


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m app.security.rotate", description=__doc__.split("\n")[0])
    how = p.add_mutually_exclusive_group()
    how.add_argument("--apply", action="store_true", help="re-encrypt; without it nothing is changed")
    how.add_argument("--new-key", action="store_true", help="print a new entry for ENCRYPTION_KEYS")
    p.add_argument("--org", type=lambda v: str(uuid.UUID(v)), help="only this workspace (its id)")
    args = p.parse_args(argv)
    if args.new_key:
        print(new_entry())
        return 0
    settings = get_settings()
    report = asyncio.run(_run(settings, args.apply, args.org))
    print("\n".join(report.lines(settings.secrets)))
    return 0 if report.done else 1


if __name__ == "__main__":
    sys.exit(main())
