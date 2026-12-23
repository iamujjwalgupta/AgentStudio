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
import json
import os
import secrets
import sys
import uuid
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.db.session import build_engine, build_sessionmaker
from app.repositories.identity import write_audit
from app.security import worker_keys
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
    # Agents, versions and runs with an outside agent's key that could not be opened.
    failed_agents: list[str] = field(default_factory=list)
    # Outside agents whose key went to another workspace with an offered agent, before keys were left out.
    given_away: list[str] = field(default_factory=list)
    # Agents with a password or key inside an outside agent's address, which cannot be sealed there.
    in_address: list[str] = field(default_factory=list)

    @property
    def outstanding(self) -> int:
        """Secrets still not on the current key."""
        return sum(n for k, n in self.by_key.items() if k != self.current) - self.changed

    @property
    def done(self) -> bool:
        return self.outstanding == 0 and not self.failed and not self.failed_agents

    def lines(self, ring: Keyring) -> list[str]:
        out = [f"New secrets are sealed with: {self.current}"]
        for key_id, n in sorted(self.by_key.items()):
            note = (
                ""
                if key_id in (UNKNOWN, worker_keys.PLAIN) or ring.reads(key_id)
                else "  <- THIS KEY IS NOT IN ENCRYPTION_KEYS"
            )
            out.append(f"  {key_id}: {n}{note}")
        if self.changed:
            out.append(f"Re-encrypted, or removed from finished work: {self.changed}")
        for cid in self.failed:
            out.append(f"Could not be opened, left as it was: connection {cid}")
        for what in self.failed_agents:
            out.append(f"Could not be opened, left as it was: an outside agent's key in {what}")
        for what in sorted(set(self.given_away)):
            out.append(f"REPLACE THIS KEY at the outside agent, another workspace was offered it: {what}")
        for what in self.in_address:
            out.append(f"MOVE THIS KEY out of the address: enter it in the Access token field, then publish: {what}")
        if self.done:
            out.append("Everything is on the current key.")
        else:
            out.append(f"Not on the current key: {self.outstanding}")
        return out


@dataclass(frozen=True)
class _Table:
    """Where agents' definitions are kept, with their outside agents' keys inside them."""

    what: str
    source: str  # the rows, as "t", and their workspace
    column: str
    org: str

    @property
    def _where(self) -> str:
        # Looked for in the text, so that a definition stored as JSON text is found as well.
        return f"{self.column}::text like '%apiKey%' and (cast(:o as uuid) is null or {self.org} = cast(:o as uuid))"

    @property
    def keys(self) -> str:
        return f"select {self.column} from {self.source} {self._where}"

    @property
    def rows(self) -> str:
        return (
            f"select t.id::text as id, {self.org}::text as org_id, {self.column} as spec from {self.source}"
            f" {self._where} and t.id > cast(:after as uuid) order by t.id limit :n for update of t"
        )

    @property
    def store(self) -> str:
        table, column = self.source.split()[0], self.column.removeprefix("t.")
        return f"update {table} t set {column} = cast(:s as jsonb) where t.id = cast(:i as uuid)"


@dataclass(frozen=True)
class _Sealed:
    """A column that holds one sealed secret in each row, or nothing."""

    what: str  # as a report names the row
    table: str
    column: str
    key: str
    audited: str


SEALED = (
    _Sealed("connection", "connections", "secret_enc", "id", "Re-encrypted connection secrets"),
    _Sealed(
        "sign-in client of connection", "oauth_clients", "client_secret_enc", "connection_id", "Re-encrypted sign-ins"
    ),
    _Sealed(
        "single sign-on of workspace", "workspace_identity", "client_secret_enc", "org_id", "Re-encrypted sign-ins"
    ),
    _Sealed("sign-in", "oauth_tokens", "access_enc", "id", "Re-encrypted sign-ins"),
    _Sealed("sign-in", "oauth_tokens", "refresh_enc", "id", "Re-encrypted sign-ins"),
    # Not oauth_states.verifier_enc: a sign-in in progress is over in ten minutes, one way or another.
)

WORKER_KEYS = (
    _Table("agent", "agents t where", "t.draft_spec", "t.org_id"),
    _Table("agent version", "agent_versions t join agents a on a.id = t.agent_id where", "t.spec", "a.org_id"),
    # A finished run calls nobody again.
    _Table(
        "run",
        "runs t where t.status in ('running', 'awaiting_approval', 'awaiting_outcome_check') and",
        "t.spec",
        "t.org_id",
    ),
)


# Copies nobody calls an outside agent with again. Plain keys in them are not sealed but removed.
LEFTOVERS = (
    # (table, column, workspace, only these rows)
    ("runs", "spec", "org_id", "status not in ('running', 'awaiting_approval', 'awaiting_outcome_check')"),
    ("agent_shares", "spec", "from_org_id", "true"),
    ("eval_batches", "variants", "org_id", "true"),
)


def _specs(column: str, value: Any) -> list[Any]:
    return [v.get("spec") if isinstance(v, dict) else None for v in value] if column == "variants" else [value]


async def _leftovers(session: AsyncSession, org_id: str | None, after: str, n: int, which: Any) -> Sequence[Any]:
    table, column, org, only = which
    return (
        await session.execute(
            text(
                f"select id::text as id, {org}::text as org_id, {column} as v from {table}"
                f" where {column}::text like '%endpointUrl%' and {only} and id > cast(:after as uuid)"
                f" and (cast(:o as uuid) is null or {org} = cast(:o as uuid)) order by id limit :n for update"
            ),
            {"after": after, "n": n, "o": org_id},
        )
    ).all()


async def _each_leftover(
    sessionmaker: async_sessionmaker[AsyncSession], report: Report, org_id: str | None, batch: int, *, apply: bool
) -> None:
    """Counts the plain keys left in finished runs, offers and evaluations; with `apply`, takes
    them out. An offer that carried one gave it to another workspace: that key is named, since
    only replacing it at the outside agent takes it back."""
    for which in LEFTOVERS:
        table, column = which[0], which[1]
        after = "00000000-0000-0000-0000-000000000000"
        while True:
            async with sessionmaker() as s:
                rows = await _leftovers(s, org_id, after, batch, which)
                if not rows:
                    break
                after = rows[-1].id
                for row in rows:
                    held = [k for spec in _specs(column, row.v) for k in worker_keys.in_the_open(spec)]
                    if not held:
                        continue
                    if table == "agent_shares":
                        report.given_away += [f'"{name}" at {at} (workspace {row.org_id})' for name, at in held]
                    if not apply:
                        report.by_key[worker_keys.PLAIN] += len(held)
                        continue
                    v = (
                        [{**x, "spec": worker_keys.without(x["spec"])} if "spec" in x else x for x in row.v]
                        if column == "variants"
                        else worker_keys.without(row.v)
                    )
                    await s.execute(
                        text(f"update {table} set {column} = cast(:v as jsonb) where id = cast(:i as uuid)"),
                        {"v": json.dumps(v), "i": row.id},
                    )
                    report.changed += len(held)
                await (s.commit() if apply else s.rollback())


async def keys_in_use(session: AsyncSession, org_id: str | None = None) -> Counter[str]:
    """How many stored secrets each key id seals. Read from the text's own prefix, so
    nothing is opened."""
    found: Counter[str] = Counter()
    for c in SEALED:
        rows = await session.execute(
            text(
                f"""select case when {c.column} like :v and array_length(string_to_array({c.column}, '.'), 1) = 5
                               then split_part({c.column}, '.', 2)
                               when array_length(string_to_array({c.column}, '.'), 1) = 3 then 'auth-secret'
                               else :unknown end, count(*)
                     from {c.table} where {c.column} is not null and {c.column} <> ''
                      and (cast(:o as uuid) is null or org_id = cast(:o as uuid)) group by 1"""
            ),
            {"v": f"{VERSION}.%", "unknown": UNKNOWN, "o": org_id},
        )
        found.update({str(k): int(n) for k, n in rows.all()})
    for table in WORKER_KEYS:
        for (spec,) in await session.execute(text(table.keys), {"o": org_id}):
            found.update(worker_keys.key_of(stored) or UNKNOWN for stored in worker_keys.keys(spec))
    return found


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
    await _each_leftover(sessionmaker, report, org_id, batch, apply=False)
    async with sessionmaker() as s:
        drafts = await s.execute(
            text(
                "select id::text, draft_spec from agents where draft_spec::text like '%endpointUrl%'"
                " and (cast(:o as uuid) is null or org_id = cast(:o as uuid)) order by id"
            ),
            {"o": org_id},
        )
        for agent, spec in drafts:
            report.in_address += [f'"{n}" in agent {agent}' for n in worker_keys.addresses_with_a_key(spec)]
    if not apply:
        return report
    report.given_away.clear()
    for column in SEALED:
        await _rotate_sealed(sessionmaker, ring, column, report, org_id, batch)
    for table in WORKER_KEYS:
        await _rotate_worker_keys(sessionmaker, ring, table, report, org_id, batch)
    await _each_leftover(sessionmaker, report, org_id, batch, apply=True)
    return report


async def _rotate_sealed(
    sessionmaker: async_sessionmaker[AsyncSession],
    ring: Keyring,
    c: _Sealed,
    report: Report,
    org_id: str | None,
    batch: int,
) -> None:
    after = "00000000-0000-0000-0000-000000000000"
    while True:
        async with sessionmaker() as s:
            rows = (
                await s.execute(
                    text(
                        f"""select {c.key}::text as id, org_id::text as org_id, {c.column} as sealed from {c.table}
                            where {c.key} > cast(:after as uuid) and {c.column} is not null and {c.column} <> ''
                              and (cast(:o as uuid) is null or org_id = cast(:o as uuid))
                            order by {c.key} limit :n for update"""
                    ),
                    {"after": after, "n": batch, "o": org_id},
                )
            ).all()
            if not rows:
                return
            after = rows[-1].id
            moved: Counter[str] = Counter()
            for row in rows:
                if key_id_of(row.sealed) == ring.current_id:
                    continue
                plain = decrypt(row.sealed, ring)
                sealed = encrypt(plain, ring) if plain else ""
                # Read back before it replaces the only copy there is.
                if not plain or decrypt(sealed, ring) != plain:
                    report.failed.append(row.id if c.table == "connections" else f"({c.what}) {row.id}")
                    continue
                await s.execute(
                    text(f"update {c.table} set {c.column} = :e where {c.key} = cast(:i as uuid)"),
                    {"e": sealed, "i": row.id},
                )
                moved[row.org_id] += 1
            for org, n in moved.items():
                await write_audit(
                    s, org, None, "System", c.audited, "org", org, {"key": ring.current_id, "count": n}
                )  # fmt: skip
            await s.commit()
            report.changed += sum(moved.values())


async def _rotate_worker_keys(
    sessionmaker: async_sessionmaker[AsyncSession],
    ring: Keyring,
    table: _Table,
    report: Report,
    org_id: str | None,
    batch: int,
) -> None:
    after = "00000000-0000-0000-0000-000000000000"
    while True:
        async with sessionmaker() as s:
            rows = (await s.execute(text(table.rows), {"after": after, "n": batch, "o": org_id})).all()
            if not rows:
                return
            after = rows[-1].id
            moved: Counter[str] = Counter()
            for row in rows:
                spec, changed, failed = worker_keys.reseal(row.spec, ring, row.org_id, ring.current_id)
                if failed:
                    report.failed_agents.append(f"{table.what} {row.id}")
                if changed:
                    await s.execute(text(table.store), {"s": json.dumps(spec), "i": row.id})
                    moved[row.org_id] += changed
            for org, n in moved.items():
                await write_audit(
                    s, org, None, "System", "Re-encrypted outside agents' keys", "org", org,
                    {"key": ring.current_id, "count": n},
                )  # fmt: skip
            await s.commit()
            report.changed += sum(moved.values())


async def warn_of_missing_keys(sessionmaker: async_sessionmaker[AsyncSession], ring: Keyring) -> list[str]:
    """At start-up: the key ids stored secrets need that this app does not hold. A key removed
    too early is said here, not first by an agent whose connection stopped working."""
    try:
        async with sessionmaker() as s:
            missing = [k for k in await keys_in_use(s) if k not in (UNKNOWN, worker_keys.PLAIN) and not ring.reads(k)]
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
