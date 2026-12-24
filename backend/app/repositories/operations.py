"""How a workspace's agents are doing, from the platform's own records (runs, their steps, their
approvals, the action log): the figures behind the Operations page and an agent's Health tab, and
what needs somebody's attention now. The same figures for either runtime: both keep these records.

What is counted. Real runs, by when they started: not rehearsals, a builder's tests or an
evaluation's runs. A run that has ended counts once, as one of

    succeeded   completed, and nothing marked for review
    review      completed, but the platform's own check says a person should look at it
    failed      did not finish
    stopped     a person rejected it or cancelled it: neither the agent's success nor its failure

  success rate  succeeded / (succeeded + review + failed); nothing when none has ended so
  working time  from start to end without the time it waited for a person; completed runs only,
                the middle one (median) and the one 95 in 100 are quicker than (p95)
  cost          what its model calls cost, as shown on the run
  tool calls    each action carried out, or that failed when it was

Everything here says which workspace it is for, and reads only."""

from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.alert_rules import KINDS
from app.domain.schedule import to_iso_string
from app.repositories.runs import STUCK_MINUTES, stuck_sql
from app.tools.catalog import TOOLS

PERIODS = (1, 7, 30, 90)

REAL = """r.eval_result_id is null and not coalesce(r.dry_run, false)
      and coalesce(r.trigger, 'manual') not in ('test', 'rehearsal')"""

OUTCOME = """case when r.status = 'completed' and r.review->>'status' = 'needs_review' then 'review'
                  when r.status = 'completed' then 'succeeded'
                  when r.status = 'failed' then 'failed'
                  when r.status in ('rejected', 'cancelled') then 'stopped'
                  else 'open' end"""

# The runs in question. :since and :until are instants; :agent is one agent, or null for all.
_RUNS = f"""
  from runs r
 where r.org_id = cast(:org as uuid) and r.started_at >= :since and r.started_at < :until and {REAL}
   and (cast(:agent as uuid) is null or r.agent_id = cast(:agent as uuid))"""

_TOTALS = f"""
with mine as (
    select r.id, r.agent_id, {OUTCOME} as outcome, coalesce(r.cost_usd, 0)::float8 as cost, r.started_at,
           case when r.status = 'completed' and r.ended_at is not null then
             greatest(0, extract(epoch from r.ended_at - r.started_at)::float8 - coalesce((
               -- Two approvals asked for at once are one wait, not two.
               select sum(extract(epoch from upper(w) - lower(w)))::float8
                 from unnest((select range_agg(tstzrange(a.created_at, greatest(a.created_at, a.decided_at)))
                                from approvals a
                               where a.run_id = r.id and a.org_id = r.org_id and a.decided_at is not null)) w), 0))
           end as worked
    {_RUNS})
select agent_id::text as agent_id, count(*)::int as runs,
       count(*) filter (where outcome = 'succeeded')::int as succeeded,
       count(*) filter (where outcome = 'review')::int as review,
       count(*) filter (where outcome = 'failed')::int as failed,
       count(*) filter (where outcome = 'stopped')::int as stopped,
       count(*) filter (where outcome = 'open')::int as open,
       coalesce(sum(cost), 0)::float8 as cost, max(started_at) as last_run_at,
       percentile_cont(0.5) within group (order by worked) as seconds,
       percentile_cont(0.95) within group (order by worked) as seconds_p95
  from mine group by grouping sets ((), (agent_id))"""

_APPROVALS = f"""
select r.agent_id::text as agent_id, count(*)::int as asked,
       count(*) filter (where a.status = 'approved')::int as approved,
       count(*) filter (where a.status = 'rejected')::int as rejected,
       count(*) filter (where a.status = 'pending')::int as waiting,
       percentile_cont(0.5) within group (order by extract(epoch from a.decided_at - a.created_at)::float8)
         filter (where a.decided_at is not null) as wait_seconds
  from approvals a join runs r on r.id = a.run_id and r.org_id = a.org_id
 where a.org_id = cast(:org as uuid) and a.kind = 'action'
   and r.started_at >= :since and r.started_at < :until and {REAL}
   and (cast(:agent as uuid) is null or r.agent_id = cast(:agent as uuid))
 group by grouping sets ((), (r.agent_id))"""

_TOOLS = f"""
select s.tool, count(*)::int as calls, count(*) filter (where s.status = 'error')::int as errors,
       count(distinct s.run_id)::int as runs, max(split_part(s.title, ' — ', 1)) as title,
       percentile_cont(0.5) within group (order by s.duration_ms)::float8 as ms,
       percentile_cont(0.95) within group (order by s.duration_ms)::float8 as ms_p95
  from run_steps s
 where s.kind = 'tool' and s.tool is not null and s.status in ('ok', 'error')
   and s.run_id in (select r.id {_RUNS})
 group by s.tool order by calls desc, s.tool limit 40"""

_SKILLS = f"""
select s.output->>'skill' as skill, count(*)::int as opened, count(distinct s.run_id)::int as runs
  from run_steps s
 where s.kind = 'tool' and s.tool = 'load_skill' and s.status = 'ok' and s.output->>'skill' is not null
   and s.run_id in (select r.id {_RUNS})
 group by 1 order by runs desc, 1 limit 40"""

_FAILURES = f"""
select left(coalesce(nullif(btrim(r.error), ''), 'No reason was recorded.'), 240) as reason, count(*)::int as runs,
       (array_agg(r.id::text order by r.started_at desc, r.id desc))[1] as run_id, max(r.started_at) as last_at
  {_RUNS} and r.status = 'failed'
 group by 1 order by runs desc, last_at desc, reason limit 6"""

_DAILY = f"""
with mine as (
    select (r.started_at at time zone :tz)::date as day, {OUTCOME} as outcome, coalesce(r.cost_usd, 0) as cost
    {_RUNS})
select to_char(d, 'YYYY-MM-DD') as day, count(m.day)::int as runs,
       count(*) filter (where m.outcome = 'succeeded')::int as succeeded,
       count(*) filter (where m.outcome = 'review')::int as review,
       count(*) filter (where m.outcome = 'failed')::int as failed,
       count(*) filter (where m.outcome in ('stopped', 'open'))::int as other,
       coalesce(sum(m.cost), 0)::float8 as cost
  from generate_series(cast(cast(:since as timestamptz) at time zone :tz as date),
                       cast(now() at time zone :tz as date), interval '1 day') d
  left join mine m on m.day = d::date
 group by d order by d"""

_UNKNOWN = f"""
select count(*) filter (where l.state = 'uncertain')::int as open,
       count(*) filter (where l.state in ('confirmed_done', 'confirmed_not_done'))::int as settled
  from action_log l
 where l.org_id = cast(:org as uuid) and l.run_id in (select r.id {_RUNS})"""


async def _all(session: AsyncSession, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    return [dict(r) for r in (await session.execute(text(sql), params)).mappings().all()]


def success_rate(row: dict[str, Any]) -> float | None:
    ended = row["succeeded"] + row["review"] + row["failed"]
    return row["succeeded"] / ended if ended else None


def _figures(row: dict[str, Any] | None, approvals: dict[str, Any] | None) -> dict[str, Any]:
    r = row or {}
    counts = {k: r.get(k) or 0 for k in ("runs", "succeeded", "review", "failed", "stopped", "open")}
    a = approvals or {}
    return {
        **counts,
        "successRate": success_rate(counts),
        "costUsd": r.get("cost") or 0.0,
        "seconds": r.get("seconds"),
        "secondsP95": r.get("seconds_p95"),
        "lastRunAt": to_iso_string(r["last_run_at"]) if r.get("last_run_at") else None,
        "approvals": {
            "asked": a.get("asked") or 0,
            "approved": a.get("approved") or 0,
            "rejected": a.get("rejected") or 0,
            "waiting": a.get("waiting") or 0,
            "waitSeconds": a.get("wait_seconds"),
        },
    }


async def _bounds(session: AsyncSession, days: int, tz: str) -> dict[str, datetime]:
    """The period: today and the days before it, by the workspace's calendar; one day is the last
    24 hours. And the same length again before that."""
    row = (
        (
            await session.execute(
                text(
                    """select now() as until,
                              case when :d = 1 then now() - interval '1 day'
                                   else (date_trunc('day', now() at time zone :tz) - make_interval(days => :d - 1))
                                        at time zone :tz end as since"""
                ),
                {"d": days, "tz": tz},
            )
        )
        .mappings()
        .one()
    )
    since, until = row["since"], row["until"]
    return {"since": since, "until": until, "before": since - (until - since)}


async def health(
    session: AsyncSession, org_id: str, *, days: int, timezone: str, agent_id: str | None = None
) -> dict[str, Any]:
    """The figures for a period and the one before it: for one agent, or for the workspace with a
    row for each agent that ran."""
    b = await _bounds(session, days, timezone)
    p = {"org": org_id, "agent": agent_id, "since": b["since"], "until": b["until"]}
    before = {**p, "since": b["before"], "until": b["since"]}
    totals = {r["agent_id"]: r for r in await _all(session, _TOTALS, p)}
    asked = {r["agent_id"]: r for r in await _all(session, _APPROVALS, p)}
    earlier = {r["agent_id"]: r for r in await _all(session, _TOTALS, before)}
    out: dict[str, Any] = {
        "days": days,
        "since": to_iso_string(b["since"]),
        "now": _figures(totals.get(None), asked.get(None)),
        "before": _figures(earlier.get(None), None),
        "daily": await _all(session, _DAILY, {**p, "tz": timezone}),
        "tools": [
            {
                "tool": t["tool"],
                "label": TOOLS[t["tool"]].label if t["tool"] in TOOLS else t["title"] or t["tool"],
                "calls": t["calls"],
                "errors": t["errors"],
                "runs": t["runs"],
                "ms": t["ms"],
                "msP95": t["ms_p95"],
            }
            for t in await _all(session, _TOOLS, p)
        ],
        "skills": await _all(session, _SKILLS, p),
        "failures": [
            {"reason": f["reason"], "runs": f["runs"], "runId": f["run_id"], "lastAt": to_iso_string(f["last_at"])}
            for f in await _all(session, _FAILURES, p)
        ],
        "unknownOutcomes": (await _all(session, _UNKNOWN, p))[0],
    }
    if agent_id is None:
        names = {
            r["id"]: r
            for r in await _all(
                session,
                "select id::text, name, status from agents where org_id = cast(:org as uuid) and id::text = any(:ids)",
                {"org": org_id, "ids": [a for a in totals if a]},
            )
        }
        rows = [
            {
                "id": a,
                "name": names[a]["name"],
                "status": names[a]["status"],
                **_figures(r, asked.get(a)),
                "successRateBefore": _figures(earlier.get(a), None)["successRate"],
            }
            for a, r in totals.items()
            if a and a in names
        ]
        out["agents"] = sorted(rows, key=lambda r: (-r["runs"], r["name"].lower(), r["id"]))
    return out


# ── what needs attention ─────────────────────────────────────────────────────────

# Each finds (target, agent_id, agent_name, run_id, n, amount, usual, since): `target` is what the
# finding is about, so that the same one is not raised twice while it lasts.
_FIND: dict[str, str] = {
    # The action log could not tell whether a call happened. Whoever is asked settles it; a run
    # that ended there leaves it for somebody to look into, and it is shown for a week.
    "outcome_unknown": """
        select r.id::text as target, r.agent_id::text as agent_id, g.name as agent_name, r.id::text as run_id,
               count(*)::int as n, null::float8 as amount, null::float8 as usual, min(l.updated_at) as since
          from action_log l join runs r on r.id = l.run_id and r.org_id = l.org_id
          join agents g on g.id = r.agent_id
         where l.org_id = cast(:org as uuid) and l.state = 'uncertain' and r.eval_result_id is null
           and (r.status = 'awaiting_outcome_check' or l.updated_at > now() - interval '7 days')
         group by r.id, r.agent_id, g.name order by since, target limit 50""",
    "stuck": """
        select r.id::text as target, r.agent_id::text as agent_id, g.name as agent_name, r.id::text as run_id,
               1 as n, null::float8 as amount, null::float8 as usual, r.started_at as since
          from runs r join agents g on g.id = r.agent_id
         where r.org_id = cast(:org as uuid) and r.eval_result_id is null and {stuck}
         order by r.started_at, target limit 50""",
    # Not once it has started again on its schedule.
    "not_started": """
        select g.id::text as target, g.id::text as agent_id, g.name as agent_name, null::text as run_id,
               count(*)::int as n, null::float8 as amount, null::float8 as usual, max(e.at) as since
          from audit_events e join agents g on g.id::text = e.entity_id::text and g.org_id = e.org_id
         where e.org_id = cast(:org as uuid) and e.action = 'Scheduled run could not start'
           and e.at > now() - interval '1 day'
           and not exists (select 1 from runs r where r.agent_id = g.id and r.org_id = e.org_id
                              and r.trigger = 'schedule' and r.started_at > e.at)
         group by g.id, g.name order by since desc, target limit 50""",
    "failing": """
        select g.id::text as target, g.id::text as agent_id, g.name as agent_name,
               (array_agg(r.id::text order by r.started_at desc, r.id desc)
                    filter (where r.status = 'failed'))[1] as run_id,
               count(*) filter (where r.status = 'failed')::int as n,
               (100.0 * count(*) filter (where r.status = 'failed') / count(*))::float8 as amount,
               null::float8 as usual, min(r.started_at) filter (where r.status = 'failed') as since
          from runs r join agents g on g.id = r.agent_id
         where r.org_id = cast(:org as uuid) and r.started_at > now() - interval '1 day' and {real}
           and r.status in ('completed', 'failed')
         group by g.id, g.name
        having count(*) filter (where r.status = 'failed') >= :failure_runs
           and 100.0 * count(*) filter (where r.status = 'failed') / count(*) >= :failure_percent
         order by n desc, g.name, target limit 50""",
    "approval_waiting": """
        select g.id::text as target, g.id::text as agent_id, g.name as agent_name,
               (array_agg(r.id::text order by a.created_at, r.id))[1] as run_id, count(*)::int as n,
               null::float8 as amount, null::float8 as usual, min(a.created_at) as since
          from approvals a join runs r on r.id = a.run_id and r.org_id = a.org_id join agents g on g.id = r.agent_id
         where a.org_id = cast(:org as uuid) and a.status = 'pending' and a.kind = 'action'
           and r.status = 'awaiting_approval' and r.eval_result_id is null
           and a.created_at < now() - make_interval(hours => :approval_hours)
         group by g.id, g.name order by since, target limit 50""",
    # Against the days it did spend something in the two weeks before, at least three of them: an
    # agent that is new, or runs once a month, has no usual day.
    "cost": """
        with spent as (
            select u.agent_id, floor(extract(epoch from now() - u.at) / 86400)::int as days_ago,
                   sum(u.cost_usd)::float8 as usd, min(u.at) as since
              from usage_events u
             where u.org_id = cast(:org as uuid) and u.agent_id is not null and not u.replayed
               and u.feature <> 'evaluation' and u.at > now() - interval '15 days'
             group by 1, 2)
        select g.id::text as target, g.id::text as agent_id, g.name as agent_name, null::text as run_id, 1 as n,
               today.usd as amount, usual.usd as usual, today.since
          from spent today
          join (select agent_id, avg(usd) as usd from spent where days_ago > 0 and usd > 0
                 group by agent_id having count(*) >= 3) usual using (agent_id)
          join agents g on g.id = today.agent_id and g.org_id = cast(:org as uuid)
         where today.days_ago = 0 and today.usd >= :cost_usd and today.usd >= :cost_times * usual.usd
         order by today.usd desc, target limit 50""",
}


def _said(kind: str, f: dict[str, Any], rules: dict[str, Any]) -> str:
    n, many = f["n"], "" if f["n"] == 1 else "s"
    if kind == "outcome_unknown":
        them = "it" if n == 1 else "them"
        return f"{n} action{many} may or may not have happened. Check {them} before running the agent again."
    if kind == "stuck":
        return f"It has been running for more than {STUCK_MINUTES} minutes and has probably stopped."
    if kind == "not_started":
        return f"{n} scheduled run{many} could not start in the last day. The audit trail has the reason."
    if kind == "failing":
        return f"{n} run{many} failed in the last day: {round(f['amount'])}% of those that ended."
    if kind == "approval_waiting":
        hours = rules["approvalHours"]
        return f"{n} approval{many} waiting for more than {hours} hour{'' if hours == 1 else 's'}."
    return f"${f['amount']:,.2f} in the last day. Its usual day is ${f['usual']:,.2f}."


async def findings(
    session: AsyncSession, org_id: str, rules: dict[str, Any], *, recovering: bool
) -> list[dict[str, Any]]:
    """What needs attention in the workspace now, by its own rules, most pressing kind first."""
    out: list[dict[str, Any]] = []
    for kind, title in KINDS.items():
        if kind in rules["off"]:
            continue
        # Nothing here comes from a person: the pieces put into the SQL are this module's own.
        sql = _FIND[kind].replace("{stuck}", stuck_sql(recovering)).replace("{real}", REAL)
        p: dict[str, Any] = {"org": org_id}
        if kind == "failing":
            p |= {"failure_runs": rules["failureRuns"], "failure_percent": float(rules["failurePercent"])}
        elif kind == "approval_waiting":
            p |= {"approval_hours": rules["approvalHours"]}
        elif kind == "cost":
            p |= {"cost_usd": float(rules["costUsd"]), "cost_times": float(rules["costTimes"])}
        for f in await _all(session, sql, p):
            out.append(
                {
                    "kind": kind,
                    "title": title,
                    "target": f["target"],
                    "agentId": f["agent_id"],
                    "agentName": f["agent_name"],
                    "runId": f["run_id"],
                    "detail": _said(kind, f, rules),
                    "since": to_iso_string(f["since"]),
                }
            )
    return out
