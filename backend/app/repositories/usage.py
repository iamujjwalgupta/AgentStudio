"""Usage & limits: a port of src/lib/usage-report.ts, the reading half of
src/lib/metering.ts, and src/app/api/usage (the overview, setting and clearing a
limit, and the CSV of every model call in a month).

Limits sit on a model key (one per provider) or on one agent, per calendar month or
day in the workspace timezone, in tokens and/or dollars; whichever is reached first
applies. Enforcing them happens where model calls are made: in the run engine,
still in the Next.js app, which reads the same table.

Deliberate differences from the Next.js app:
- An alert on a key is named after that key's provider (Next.js named every
  non-Gemini key "Anthropic key").
- The CSV is named after the month in the workspace's timezone (Next.js used the
  UTC month of its first instant: a month behind east of UTC), and the previous
  month starts where the workspace's calendar says, not the server's.
- `days` is a whole number of days (a fraction failed in the database there).
- A limit beyond what the table can hold is refused with a message (a database
  error there).
- Ties are broken the same way every time: agents with the same name by id, and
  each day's providers in their usual order (Next.js left both to the database).
"""

import math
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.pricing import rate_for
from app.domain.providers import FEATURE_LABEL, PROVIDER_IDS, PROVIDER_LABEL, is_provider
from app.domain.schedule import to_iso_string
from app.export.js import num_str, number, truthy
from app.export.js import text as js_text
from app.repositories.identity import write_audit
from app.repositories.platform import controls, spent_since

SCOPES = ("provider", "agent")
PERIODS = ("month", "day")
TOKENS = "(input_tokens + output_tokens + cache_read_tokens + cache_write_tokens)"
E_TOKENS = "(e.input_tokens + e.output_tokens + e.cache_read_tokens + e.cache_write_tokens)"
_BIGINT_MAX = 2**63 - 1
_USD_MAX = 9_999_999_999.99  # numeric(12,2)


class LimitRefused(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


async def _all(session: AsyncSession, sql: str, **params: Any) -> list[dict[str, Any]]:
    return [dict(r) for r in (await session.execute(text(sql), params)).mappings().all()]


async def _one(session: AsyncSession, sql: str, **params: Any) -> dict[str, Any] | None:
    row = (await session.execute(text(sql), params)).mappings().first()
    return dict(row) if row else None


async def period_starts(session: AsyncSession, org_id: str) -> dict[str, datetime]:
    """Starts of the current month and day (and the next ones), as instants, in the
    workspace timezone."""
    r = await _one(
        session,
        """select date_trunc('month', now() at time zone tz) at time zone tz as month,
                  date_trunc('day', now() at time zone tz) at time zone tz as day,
                  (date_trunc('month', now() at time zone tz) + interval '1 month') at time zone tz as next_month,
                  (date_trunc('day', now() at time zone tz) + interval '1 day') at time zone tz as next_day
             from (select coalesce(timezone, 'UTC') as tz from orgs where id = cast(:o as uuid)) o""",
        o=org_id,
    )
    assert r is not None  # the signed-in person's workspace
    return {"month": r["month"], "day": r["day"], "next_month": r["next_month"], "next_day": r["next_day"]}


async def limits_for(session: AsyncSession, org_id: str) -> list[dict[str, Any]]:
    return await _all(
        session,
        """select scope, target, period, max_tokens::float8 as max_tokens, max_usd::float8 as max_usd,
                  updated_by, updated_at
             from usage_limits where org_id = cast(:o as uuid) order by scope, target, period""",
        o=org_id,
    )


async def used_since(session: AsyncSession, org_id: str, scope: str, target: str, since: datetime) -> dict[str, float]:
    """Tokens and dollars used against one limit since a moment."""
    on = "provider = :t" if scope == "provider" else "agent_id = cast(:t as uuid)"
    r = await _one(
        session,
        f"""select coalesce(sum({TOKENS}), 0)::float8 as tokens, coalesce(sum(cost_usd), 0)::float8 as usd
              from usage_events where org_id = cast(:o as uuid) and at >= :since and not replayed and {on}""",
        o=org_id,
        since=since,
        t=target,
    )
    return {"tokens": r["tokens"] if r else 0, "usd": r["usd"] if r else 0}


def share_of(limit: dict[str, Any], used: dict[str, float]) -> float:
    """How far into a limit usage is, 0-1+: the larger of the token and dollar shares."""
    return max(
        used["tokens"] / limit["max_tokens"] if limit["max_tokens"] else 0,
        used["usd"] / limit["max_usd"] if limit["max_usd"] else 0,
    )


async def usage_overview(session: AsyncSession, org_id: str, days: int, *, server_gemini_key: bool) -> dict[str, Any]:
    """Everything the Usage & limits page shows: this month's totals per model key,
    each limit and how far into it the workspace is, a daily series, breakdowns by
    agent, feature, person and model, the heaviest runs, and the alerts sent."""
    starts = await period_starts(session, org_id)
    since = starts["month"]
    month_s = (starts["next_month"] - starts["month"]).total_seconds()
    elapsed = max(0.02, min(1, (datetime.now(UTC) - starts["month"]).total_seconds() / month_s))
    o = {"o": org_id}
    month = {"o": org_id, "since": since}

    keys = await _all(
        session,
        """select distinct kind from connections
            where org_id = cast(:o as uuid)
              and kind in ('gemini', 'anthropic', 'openai', 'azure_openai', 'openai_compatible')
              and (secret_enc is not null or kind = 'openai_compatible')""",
        **o,
    )
    per_provider = await _all(
        session,
        f"""select provider, count(*)::int as calls, count(distinct run_id)::int as runs,
                   coalesce(sum(input_tokens), 0)::float8 as input, coalesce(sum(output_tokens), 0)::float8 as output,
                   coalesce(sum(cache_read_tokens), 0)::float8 as cache_read,
                   coalesce(sum(cache_write_tokens), 0)::float8 as cache_write,
                   coalesce(sum({TOKENS}), 0)::float8 as tokens, coalesce(sum(cost_usd), 0)::float8 as usd
              from usage_events where org_id = cast(:o as uuid) and at >= :since and not replayed group by provider""",
        **month,
    )
    per_model_month = await _all(
        session,
        """select model, coalesce(sum(cache_read_tokens), 0)::float8 as cache_read, provider
             from usage_events where org_id = cast(:o as uuid) and at >= :since and not replayed
            group by model, provider""",
        **month,
    )
    today = await _all(
        session,
        f"""select provider, coalesce(sum({TOKENS}), 0)::float8 as tokens, coalesce(sum(cost_usd), 0)::float8 as usd
              from usage_events where org_id = cast(:o as uuid) and at >= :since and not replayed group by provider""",
        o=org_id,
        since=starts["day"],
    )
    daily = await _all(
        session,
        """with tz as (select coalesce(timezone, 'UTC') as tz from orgs where id = cast(:o as uuid)),
                d as (select generate_series(
                                date_trunc('day', now() at time zone (select tz from tz))
                                  - (cast(:days as int) - 1) * interval '1 day',
                                date_trunc('day', now() at time zone (select tz from tz)),
                                interval '1 day') as day)
           select to_char(d.day, 'YYYY-MM-DD') as day, p.provider,
                  coalesce(sum(e.input_tokens), 0)::float8 as input,
                  coalesce(sum(e.output_tokens), 0)::float8 as output,
                  coalesce(sum(e.cache_read_tokens + e.cache_write_tokens), 0)::float8 as cache,
                  coalesce(sum(e.cost_usd), 0)::float8 as usd
             from d cross join (values ('gemini'), ('anthropic'), ('openai'), ('azure_openai'), ('openai_compatible'))
                  as p(provider)
             left join usage_events e
               on e.org_id = cast(:o as uuid) and e.provider = p.provider
              and date_trunc('day', e.at at time zone (select tz from tz)) = d.day
            group by d.day, p.provider
            order by d.day,
                     array_position(array['gemini', 'anthropic', 'openai', 'azure_openai', 'openai_compatible'],
                                    p.provider)""",
        o=org_id,
        days=days,
    )
    by_agent = await _all(
        session,
        f"""select a.id::text, a.name, a.status, coalesce(sum({E_TOKENS}), 0)::float8 as tokens,
                   coalesce(sum(e.cost_usd), 0)::float8 as usd, count(*)::int as calls,
                   count(distinct e.run_id)::int as runs
              from usage_events e join agents a on a.id = e.agent_id
             where e.org_id = cast(:o as uuid) and e.at >= :since and not e.replayed
             group by a.id, a.name, a.status order by tokens desc limit 25""",
        **month,
    )
    by_feature = await _all(
        session,
        f"""select feature, coalesce(sum({TOKENS}), 0)::float8 as tokens, coalesce(sum(cost_usd), 0)::float8 as usd,
                   count(*)::int as calls
              from usage_events where org_id = cast(:o as uuid) and at >= :since and not replayed
             group by feature order by tokens desc""",
        **month,
    )
    by_user = await _all(
        session,
        f"""select e.user_id::text as id, coalesce(us.name, 'Scheduled or system') as name,
                   coalesce(sum({E_TOKENS}), 0)::float8 as tokens,
                   coalesce(sum(e.cost_usd), 0)::float8 as usd, count(*)::int as calls
              from usage_events e left join users us on us.id = e.user_id
             where e.org_id = cast(:o as uuid) and e.at >= :since and not e.replayed
             group by e.user_id, us.name order by tokens desc limit 15""",
        **month,
    )
    by_model = await _all(
        session,
        f"""select provider, model, coalesce(sum({TOKENS}), 0)::float8 as tokens,
                   coalesce(sum(cost_usd), 0)::float8 as usd, count(*)::int as calls
              from usage_events where org_id = cast(:o as uuid) and at >= :since and not replayed
             group by provider, model order by tokens desc""",
        **month,
    )
    heaviest = await _all(
        session,
        f"""select r.id::text, r.agent_id::text, coalesce(a.name, 'Deleted agent') as agent, r.status, r.started_at,
                   coalesce(sum({E_TOKENS}), 0)::float8 as tokens, coalesce(sum(e.cost_usd), 0)::float8 as usd
              from usage_events e join runs r on r.id = e.run_id left join agents a on a.id = r.agent_id
             where e.org_id = cast(:o as uuid) and e.at >= :since and not e.replayed
             group by r.id, r.agent_id, a.name, r.status, r.started_at order by tokens desc limit 10""",
        **month,
    )
    alerts = await _all(
        session,
        """select al.scope, al.target, al.period, al.level, al.detail, al.at,
                  coalesce(a.name, 'Deleted agent') as agent_name
             from usage_alerts al left join agents a on al.scope = 'agent' and a.id::text = al.target
            where al.org_id = cast(:o as uuid) order by al.at desc limit 20""",
        **o,
    )
    agents = await _all(
        session,
        "select id::text, name from agents where org_id = cast(:o as uuid) and status <> 'retired' order by name, id",
        **o,
    )
    limits = await limits_for(session, org_id)
    cap = (await controls(session, org_id)).monthly_usd

    configured = {k["kind"] for k in keys}
    # A card per key the workspace has, and per provider with usage this month (a
    # key removed since). Gemini, the default, always.
    shown = [
        p
        for p in PROVIDER_IDS
        if p == "gemini" or p in configured or any(x["provider"] == p and (x["calls"] or 0) > 0 for x in per_provider)
    ]
    providers = []
    for p in shown:
        r = next((x for x in per_provider if x["provider"] == p), {})
        t = next((x for x in today if x["provider"] == p), {})
        savings: float = 0
        for m in per_model_month:
            if m["provider"] == p:
                savings += (m["cache_read"] * rate_for(m["model"] or "")[0].input * 0.9) / 1_000_000
        tokens, usd = r.get("tokens", 0), r.get("usd", 0)
        providers.append(
            {
                "provider": p,
                "configured": p in configured or (p == "gemini" and server_gemini_key),
                "calls": r.get("calls", 0),
                "runs": r.get("runs", 0),
                "input": r.get("input", 0),
                "output": r.get("output", 0),
                "cacheRead": r.get("cache_read", 0),
                "cacheWrite": r.get("cache_write", 0),
                "tokens": tokens,
                "usd": usd,
                "projectedTokens": tokens / elapsed,
                "projectedUsd": usd / elapsed,
                "cacheSavingsUsd": savings,
                "today": {"tokens": t.get("tokens", 0), "usd": t.get("usd", 0)},
            }
        )

    names = {a["id"]: a["name"] for a in agents}
    statuses = []
    for limit in limits:
        start = starts["day"] if limit["period"] == "day" else starts["month"]
        used = await used_since(session, org_id, limit["scope"], limit["target"], start)
        name = f"{PROVIDER_LABEL.get(limit['target'], limit['target'])} key"
        if limit["scope"] == "agent":
            row = names.get(limit["target"]) or await _one(
                session, "select name from agents where id::text = :t", t=limit["target"]
            )
            name = row if isinstance(row, str) else (row["name"] if row else "Deleted agent")
        statuses.append(
            {
                **limit,
                "updated_at": to_iso_string(limit["updated_at"]) if limit["updated_at"] else None,
                "name": name,
                "used": used,
                "share": share_of(limit, used),
                "resetsAt": to_iso_string(starts["next_day"] if limit["period"] == "day" else starts["next_month"]),
            }
        )

    return {
        "monthStart": to_iso_string(starts["month"]),
        "nextMonth": to_iso_string(starts["next_month"]),
        "providers": providers,
        "limits": statuses,
        # The platform administrator's limit on the whole workspace, when there is one.
        "platformLimit": None
        if cap is None
        else {
            "usd": cap,
            "used": await spent_since(session, org_id, since),
            "resetsAt": to_iso_string(starts["next_month"]),
        },
        "daily": daily,
        "byAgent": by_agent,
        "byFeature": [{**f, "label": FEATURE_LABEL.get(f["feature"], f["feature"])} for f in by_feature],
        "byUser": by_user,
        "byModel": by_model,
        "heaviestRuns": [{**h, "started_at": to_iso_string(h["started_at"])} for h in heaviest],
        "alerts": [
            {
                "scope": a["scope"],
                "target": a["target"],
                "period": a["period"],
                "level": a["level"],
                "detail": a["detail"],
                "at": to_iso_string(a["at"]),
                "name": a["agent_name"]
                if a["scope"] == "agent"
                else "This workspace"
                if a["scope"] == "workspace"
                else f"{PROVIDER_LABEL.get(a['target'], a['target'])} key",
            }
            for a in alerts
        ],
        "agents": agents,
    }


# ── setting a limit ─────────────────────────────────────────────────────────


def _js_json_number(v: Any) -> Any:
    """A number as JSON.stringify writes it: 5, not 5.0 (jsonb keeps the scale)."""
    if isinstance(v, float) and v.is_integer() and abs(v) < 1e21:
        return int(v)
    return v


async def set_limit(
    session: AsyncSession,
    *,
    org_id: str,
    user_id: str,
    user_name: str,
    scope: Any,
    target: Any,
    period: Any,
    max_tokens: Any,
    max_usd: Any,
) -> dict[str, Any]:
    """Sets a limit, or clears it when neither tokens nor dollars are given."""
    if scope not in SCOPES or period not in PERIODS or not truthy(target):
        raise LimitRefused(400, "Choose what the limit is on and for which period.")
    if scope == "provider" and not is_provider(target):
        raise LimitRefused(400, "Limits are on a model key (Gemini, Anthropic, OpenAI …) or on one agent.")
    label = target if isinstance(target, str) else js_text(target)
    if scope == "agent" and not await _one(
        session,
        "select 1 as ok from agents where id::text = :t and org_id = cast(:o as uuid)",
        t=label,
        o=org_id,
    ):
        raise LimitRefused(404, "That agent is not in this workspace.")

    def num(v: Any) -> float | None:
        return None if v is None or v == "" else number(v)

    tokens, usd = num(max_tokens), num(max_usd)
    if (tokens is not None and not (tokens > 0)) or (usd is not None and not (usd > 0)):
        raise LimitRefused(400, "Limits must be greater than zero.")

    where = {"o": org_id, "s": scope, "t": label, "p": period}
    entity_id = f"{scope}:{label}:{period}"
    if tokens is None and usd is None:
        await session.execute(
            text(
                "delete from usage_limits"
                " where org_id = cast(:o as uuid) and scope = :s and target = :t and period = :p"
            ),
            where,
        )
        await write_audit(
            session, org_id, user_id, user_name, "Removed a usage limit", "usage_limit", entity_id,
            {"scope": scope, "target": target, "period": period},
        )  # fmt: skip
        return {"ok": True, "removed": True}

    # Math.round: halves go up.
    rounded = math.floor(tokens + 0.5) if tokens is not None and math.isfinite(tokens) else tokens
    if (rounded is not None and rounded > _BIGINT_MAX) or (usd is not None and usd > _USD_MAX):
        raise LimitRefused(400, "That limit is too large.")
    await session.execute(
        text(
            """insert into usage_limits (org_id, scope, target, period, max_tokens, max_usd, updated_by, updated_at)
               values (cast(:o as uuid), :s, :t, :p, cast(:tok as bigint),
                       cast(cast(:usd as text) as numeric), :by, now())
               on conflict (org_id, scope, target, period)
               do update set max_tokens = excluded.max_tokens, max_usd = excluded.max_usd,
                             updated_by = excluded.updated_by, updated_at = now()"""
        ),
        # Dollars go to the database as Node would write the number; it rounds to cents.
        {
            **where,
            "tok": int(rounded) if rounded is not None else None,
            "usd": num_str(usd) if usd is not None else None,
            "by": user_name,
        },
    )  # fmt: skip
    await write_audit(
        session, org_id, user_id, user_name, "Set a usage limit", "usage_limit", entity_id,
        {"scope": scope, "target": target, "period": period,
         "maxTokens": _js_json_number(tokens), "maxUsd": _js_json_number(usd)},
    )  # fmt: skip
    return {"ok": True}


# ── the CSV of every model call in a month ──────────────────────────────────


def _cell(v: Any) -> str:
    if v is None:
        return ""
    s = num_str(v) if isinstance(v, float) else str(v)
    return '"' + s.replace('"', '""') + '"' if any(c in s for c in '",\n') else s


async def usage_csv(session: AsyncSession, org_id: str, *, previous: bool) -> tuple[str, str]:
    """Every model call this month (or the previous one) in the workspace's calendar,
    one row each, and the file name."""
    shift = "- interval '1 month'" if previous else ""
    bounds = await _one(
        session,
        f"""select (date_trunc('month', now() at time zone tz) {shift}) at time zone tz as start,
                   (date_trunc('month', now() at time zone tz) {shift} + interval '1 month') at time zone tz as finish,
                   to_char(date_trunc('month', now() at time zone tz) {shift}, 'YYYY-MM') as label
              from (select coalesce(timezone, 'UTC') as tz from orgs where id = cast(:o as uuid)) o""",
        o=org_id,
    )
    assert bounds is not None
    rows = await _all(
        session,
        """select e.at, e.provider, e.model, e.feature, a.name as agent, e.run_id::text, us.name as person,
                  e.input_tokens, e.output_tokens, e.cache_read_tokens, e.cache_write_tokens,
                  e.cost_usd::float8 as cost_usd
             from usage_events e left join agents a on a.id = e.agent_id left join users us on us.id = e.user_id
            where e.org_id = cast(:o as uuid) and e.at >= :start and e.at < :finish and not e.replayed order by e.at""",
        o=org_id,
        start=bounds["start"],
        finish=bounds["finish"],
    )
    head = [
        "time", "provider", "model", "feature", "agent", "run_id", "person",
        "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "cost_usd",
    ]  # fmt: skip
    keys = head[1:]
    body = "\n".join(
        [",".join(head)] + [",".join(_cell(v) for v in [to_iso_string(r["at"]), *(r[k] for k in keys)]) for r in rows]
    )
    return body, f"usage-{bounds['label']}.csv"
