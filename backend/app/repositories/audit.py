"""Reading the audit trail: a port of src/lib/audit-report.ts and the CSV export in
src/app/api/audit/route.ts. Filtered, paged newest first, with the name of what each
event was about (from the event, or from the agent, run, skill, connection or app it
points at), where it can be opened, and the numbers above the list.

Two deliberate differences from the Next.js app:
- The page cursor keeps the event's time to the microsecond. Next.js cut it to the
  millisecond, so an older event in the same millisecond as the last one on a page
  was skipped by the next page.
- A category that is not one of AUDIT_CATEGORIES is ignored. Next.js tested it with
  JavaScript's `in`, so "constructor" or "toString" passed and the request failed.
"""

import math
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.schedule import to_iso_string
from app.export.js import num_str, number, slice16, stringify, trim

AUDIT_CATEGORIES: dict[str, dict[str, Any]] = {
    "agents": {"label": "Agents", "entities": ["agent"]},
    "runs": {"label": "Runs", "entities": ["run", "cfo_run"]},
    "skills": {"label": "Skills", "entities": ["skill"]},
    "connections": {"label": "Connections", "entities": ["connection"]},
    "access": {"label": "People & access", "entities": ["user", "api_key"]},
    "workspace": {"label": "Workspace & limits", "entities": ["org", "usage_limit", "document"]},
    "apps": {"label": "Apps", "entities": ["app"]},
}

# Removing or retiring something.
DESTRUCTIVE = r"(e.action ~* '^(deleted|removed|retired|withdrew)' or e.action ~* '\.delete$')"
# Who can get in and with what rights, and refused or failed checks.
SECURITY = (
    "(e.action ~* '(password|signed in|role|invited|joined|removed a member|withdrew an invitation|refused|api key)')"
)

JOINS = """
  left join agents a on e.entity = 'agent' and a.id::text = e.entity_id
  left join runs r on e.entity = 'run' and r.id::text = e.entity_id
  left join agents ra on ra.id = r.agent_id
  left join skills s on e.entity = 'skill' and s.id::text = e.entity_id
  left join connections c on e.entity = 'connection' and c.id::text = e.entity_id
  left join apps ap on e.entity = 'app' and ap.id::text = e.entity_id"""

_BIGINT_MAX = 2**63 - 1


class BadCursor(Exception):
    pass


@dataclass
class AuditFilters:
    q: str = ""
    category: str = ""
    actor: str = ""
    flag: str = ""
    days: float = 30
    entity: str = ""
    entity_id: str = ""
    cursor: str = ""
    limit: float = 100

    @classmethod
    def from_params(cls, get: Any) -> "AuditFilters":
        """`get(name)` is the first value of a query parameter, or None (as
        URLSearchParams.get). Same reading as filtersFrom() in the Next.js app."""
        cat = get("category") or ""
        flag = get("flag") or ""
        raw_days = get("days")
        days = number(raw_days if raw_days is not None else 30)
        raw_limit = get("limit")
        limit = number(raw_limit if raw_limit is not None else 100)
        cut = lambda name, n: slice16(v, n) if (v := get(name)) is not None else ""  # noqa: E731
        return cls(
            q=cut("q", 200),
            category=cat if cat in AUDIT_CATEGORIES else "",
            actor=cut("actor", 200),
            flag=flag if flag in ("destructive", "security") else "",
            days=days if math.isfinite(days) and 0 <= days <= 3650 else 30,
            entity=cut("entity", 40),
            entity_id=cut("entityId", 200),
            cursor=get("cursor") or "",
            # `Number(...) || 100`: NaN and zero become 100.
            limit=limit if limit and not math.isnan(limit) else 100,
        )


def _where(org_id: str, f: AuditFilters) -> tuple[list[str], dict[str, Any]]:
    cond = ["e.org_id = cast(:org as uuid)"]
    args: dict[str, Any] = {"org": org_id}
    if f.days and f.days > 0:
        cond.append("e.at >= now() - (cast(:days as text) || ' days')::interval")
        args["days"] = num_str(f.days)
    if f.category in AUDIT_CATEGORIES:
        cond.append("e.entity = any(cast(:entities as text[]))")
        args["entities"] = AUDIT_CATEGORIES[f.category]["entities"]
    if f.actor:
        cond.append("coalesce(e.actor_id::text, 'name:' || e.actor_name) = :actor")
        args["actor"] = f.actor
    if f.flag == "destructive":
        cond.append(DESTRUCTIVE)
    if f.flag == "security":
        cond.append(SECURITY)
    if f.entity:
        cond.append("e.entity = :entity")
        args["entity"] = f.entity
    if f.entity_id:
        cond.append("e.entity_id = :entity_id")
        args["entity_id"] = f.entity_id
    term = trim(f.q)
    if term:
        cond.append(
            "(e.action ilike :q or e.actor_name ilike :q or e.detail::text ilike :q"
            " or coalesce(a.name, ra.name, s.label, c.name, ap.name, '') ilike :q)"
        )
        args["q"] = "%" + re.sub(r"[%_\\]", lambda m: "\\" + m.group(0), term) + "%"
    return cond, args


def _href(r: dict[str, Any]) -> str | None:
    """Where the thing an event is about can be opened, if it still exists. Paths in
    the Next.js app's terms; the frontend knows which have moved."""
    e, i = r["entity"], r["entity_id"]
    if e == "agent" and r["agent_exists"]:
        return f"/agents/{i}"
    if e == "run" and r["run_exists"]:
        return f"/runs/{i}"
    if e == "skill" and r["skill_exists"]:
        return "/skills"
    if e == "connection" and r["conn_exists"]:
        return "/connections"
    if e == "app" and r["app_exists"]:
        return f"/apps/{i}"
    if e == "usage_limit":
        return "/usage"
    if e == "api_key":
        return "/api-keys"
    if e == "user" and r["action"] != "Signed in":
        return "/members"
    return None


async def _cursor_args(session: AsyncSession, cursor: str) -> tuple[datetime, int] | None:
    """`<time>|<id>`, as the Next.js app reads it: anything else is no cursor. A time
    the database cannot read is refused here (Next.js failed with a database error)."""
    parts = cursor.split("|")
    at, ident = parts[0], (parts[1] if len(parts) > 1 else "")
    if not at or not re.fullmatch(r"[0-9]+", ident):
        return None
    if int(ident) > _BIGINT_MAX:
        raise BadCursor
    try:
        async with session.begin_nested():
            # As text: asyncpg would otherwise want a datetime for a timestamptz parameter.
            read = text("select cast(cast(:at as text) as timestamptz)")
            when = (await session.execute(read, {"at": at})).scalar_one()
    except DBAPIError:
        raise BadCursor from None
    return when, int(ident)


def _cursor_of(at: datetime, ident: str) -> str:
    """The time to the microsecond, so the next page starts exactly after this event."""
    return at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ") + "|" + ident


async def audit_events(session: AsyncSession, org_id: str, f: AuditFilters) -> dict[str, Any]:
    limit = min(max(f.limit, 1), 10000)
    cond, args = _where(org_id, f)
    if f.cursor:
        after = await _cursor_args(session, f.cursor)
        if after:
            cond.append("(e.at, e.id) < (cast(:c_at as timestamptz), cast(:c_id as bigint))")
            args["c_at"], args["c_id"] = after
    # `limit ${limit + 1}` in SQL: Postgres rounds a fractional limit (half away from
    # zero); the page keeps slice(0, limit) of it.
    sql_limit = int(Decimal(str(limit + 1)).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    rows = (
        (
            await session.execute(
                text(
                    f"""select e.id::text, e.at, e.actor_id::text, e.actor_name, e.action, e.entity, e.entity_id,
                               e.detail,
                               coalesce(e.detail->>'name', e.detail->>'label', a.name, ra.name, s.label, c.name,
                                        ap.name, e.detail->>'member', e.detail->>'email') as target,
                               (a.id is not null) as agent_exists, r.id is not null as run_exists,
                               s.id is not null as skill_exists, c.id is not null as conn_exists,
                               ap.id is not null as app_exists,
                               {DESTRUCTIVE} as destructive, {SECURITY} as security
                          from audit_events e {JOINS}
                         where {" and ".join(cond)}
                         order by e.at desc, e.id desc
                         limit {sql_limit}"""
                ),
                args,
            )
        )
        .mappings()
        .all()
    )
    more = len(rows) > limit
    kept = [dict(r) for r in rows[: math.trunc(limit)]]
    events = [
        {
            "id": r["id"],
            "at": to_iso_string(r["at"]),
            "actor_id": r["actor_id"],
            "actor_name": r["actor_name"],
            "action": r["action"],
            "entity": r["entity"],
            "entity_id": r["entity_id"],
            "detail": r["detail"] if r["detail"] is not None else {},
            "target": r["target"],
            "href": _href(r),
            "destructive": r["destructive"],
            "security": r["security"],
        }
        for r in kept
    ]
    last = kept[-1] if kept else None
    return {"events": events, "nextCursor": _cursor_of(last["at"], last["id"]) if more and last else None}


async def audit_summary(session: AsyncSession, org_id: str, days: float) -> dict[str, Any]:
    """The numbers above the list for the period (other filters aside, so the chips
    keep their counts)."""
    cond, args = _where(org_id, AuditFilters(days=days))
    w = " and ".join(cond)
    head = (
        (
            await session.execute(
                text(
                    f"""select count(*)::int as total, count(distinct e.actor_id)::int as people,
                               count(*) filter (where e.action = 'Published agent')::int as publishes,
                               count(*) filter (where {DESTRUCTIVE})::int as destructive,
                               count(*) filter (where {SECURITY})::int as security,
                               count(*) filter (where e.action ~* '(failed|refused)')::int as failed
                          from audit_events e where {w}"""
                ),
                args,
            )
        )
        .mappings()
        .one()
    )
    cats = (
        (
            await session.execute(
                text(f"select e.entity, count(*)::int as n from audit_events e where {w} group by e.entity"), args
            )
        )
        .mappings()
        .all()
    )
    actors = (
        (
            await session.execute(
                text(
                    f"""select coalesce(e.actor_id::text, 'name:' || e.actor_name) as key, max(e.actor_name) as name,
                               count(*)::int as count, bool_and(e.actor_id is null) as system
                          from audit_events e where {w} group by 1 order by count desc limit 50"""
                ),
                args,
            )
        )
        .mappings()
        .all()
    )
    categories = {k: sum(x["n"] for x in cats if x["entity"] in c["entities"]) for k, c in AUDIT_CATEGORIES.items()}
    return {
        "total": head["total"],
        "people": head["people"],
        "publishes": head["publishes"],
        "destructive": head["destructive"],
        "security": head["security"],
        "failedChecks": head["failed"],
        "categories": categories,
        "actors": [dict(a) for a in actors],
    }


def _cell(v: Any) -> str:
    s = "" if v is None else v if isinstance(v, str) else stringify(v)
    return '"' + s.replace('"', '""') + '"' if re.search(r'[",\n\r]', s) else s


def audit_csv(events: list[dict[str, Any]]) -> str:
    """The filtered list as CSV, with the Next.js app's columns and quoting."""
    head = ",".join(["time_utc", "actor", "action", "about", "entity", "entity_id", "detail"])
    lines = [head] + [
        ",".join(
            _cell(v)
            for v in (e["at"], e["actor_name"], e["action"], e["target"], e["entity"], e["entity_id"], e["detail"])
        )
        for e in events
    ]
    return "\r\n".join(lines)


def csv_filename() -> str:
    return f"audit-trail-{datetime.now(UTC).strftime('%Y-%m-%d')}.csv"
