"""What a workspace's alert rules are, and which of the things found (operations.findings) it has
been told of, has said it knows about, or are over."""

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.alert_rules import rules_of
from app.domain.schedule import to_iso_string
from app.export.js import stringify

# Something a person said they know about stays out of the way this long, if it lasts that long.
QUIET = "7 days"
# The same thing coming and going is not announced again within this time.
AGAIN = "24 hours"


async def rules(session: AsyncSession, org_id: str) -> dict[str, Any]:
    saved = (
        await session.execute(text("select rules from alert_rules where org_id = cast(:o as uuid)"), {"o": org_id})
    ).scalar_one_or_none()
    return rules_of(saved)


async def save_rules(session: AsyncSession, org_id: str, user_id: str, after: dict[str, Any]) -> None:
    await session.execute(
        text(
            """insert into alert_rules (org_id, rules, updated_by) values (cast(:o as uuid), cast(:r as jsonb),
                                                                            cast(:u as uuid))
               on conflict (org_id) do update set rules = excluded.rules, updated_by = excluded.updated_by,
                                                  updated_at = now()"""
        ),
        {"o": org_id, "r": stringify(after), "u": user_id},
    )


async def known(session: AsyncSession, org_id: str) -> dict[tuple[str, str], dict[str, Any]]:
    """What people here have said they know about: by kind and target, who said so and when."""
    rows = await session.execute(
        text(
            f"""select kind, target, acknowledged_by_name as name, acknowledged_at as at from health_alerts
                 where org_id = cast(:o as uuid) and resolved_at is null
                   and acknowledged_at > now() - interval '{QUIET}'"""
        ),
        {"o": org_id},
    )
    return {(r.kind, r.target): {"by": r.name, "at": to_iso_string(r.at)} for r in rows.all()}


async def settle(session: AsyncSession, org_id: str, found: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Brings the open alerts in line with what was found just now: closes those that are over,
    opens the new ones. The ones to announce: new, and not the same as one announced lately.
    One at a time for a workspace, so instances looking at once never announce a thing twice; what
    was found must have been looked for after `hold`."""
    keys = [f"{f['kind']} {f['target']}" for f in found]
    await session.execute(
        text(
            """update health_alerts set resolved_at = now()
                where org_id = cast(:o as uuid) and resolved_at is null
                  and not (kind || ' ' || target = any(cast(:keys as text[])))"""
        ),
        {"o": org_id, "keys": keys},
    )
    new = []
    for f in found:
        row = (
            await session.execute(
                text(
                    f"""insert into health_alerts (org_id, kind, target, agent_id, run_id, detail, notified_at)
                        select cast(:o as uuid), :k, :t, cast(:a as uuid), cast(:r as uuid), :d,
                               (select max(notified_at) from health_alerts
                                 where org_id = cast(:o as uuid) and kind = :k and target = :t
                                   and notified_at > now() - interval '{AGAIN}')
                        on conflict (org_id, kind, target) where resolved_at is null
                        do update set detail = excluded.detail
                        returning id::text, notified_at, acknowledged_at"""
                ),
                {"o": org_id, "k": f["kind"], "t": f["target"], "a": f["agentId"], "r": f["runId"], "d": f["detail"]},
            )
        ).one()
        if row.notified_at is None and row.acknowledged_at is None:
            new.append({**f, "alertId": row.id})
    return new


async def hold(session: AsyncSession, org_id: str) -> bool:
    """This workspace's alerts are ours to bring up to date until the transaction ends. False when
    another instance is at it."""
    return bool(
        (
            await session.execute(
                text("select pg_try_advisory_xact_lock(hashtextextended('health_alerts ' || :o, 0))"), {"o": org_id}
            )
        ).scalar_one()
    )


async def told(session: AsyncSession, org_id: str, ids: list[str]) -> None:
    await session.execute(
        text(
            """update health_alerts set notified_at = now()
                where org_id = cast(:o as uuid) and id = any(cast(:ids as uuid[]))"""
        ),
        {"o": org_id, "ids": ids},
    )


async def acknowledge(session: AsyncSession, org_id: str, finding: dict[str, Any], user_id: str, name: str) -> None:
    """Somebody knows about it. The alert need not have been raised yet (the page finds things the
    moment they are so)."""
    await session.execute(
        text(
            """insert into health_alerts (org_id, kind, target, agent_id, run_id, detail, acknowledged_at,
                                          acknowledged_by, acknowledged_by_name)
               values (cast(:o as uuid), :k, :t, cast(:a as uuid), cast(:r as uuid), :d, now(), cast(:u as uuid), :n)
               on conflict (org_id, kind, target) where resolved_at is null
               do update set acknowledged_at = excluded.acknowledged_at, acknowledged_by = excluded.acknowledged_by,
                             acknowledged_by_name = excluded.acknowledged_by_name"""
        ),
        {
            "o": org_id, "k": finding["kind"], "t": finding["target"], "a": finding["agentId"],
            "r": finding["runId"], "d": finding["detail"], "u": user_id, "n": name,
        },
    )  # fmt: skip
