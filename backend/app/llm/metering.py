"""Token metering: every model call is recorded in usage_events and checked against
the workspace's limits before it is made. A port of checkLimits,
assertWithinLimits, announce and recordUsage in src/lib/metering.ts, with their
messages.

Limits sit on a model key or on one agent, per calendar month or day in the workspace
timezone, in tokens and/or dollars; whichever is reached first applies. The owner and
approvers are told once per threshold per period: at 80% when a call crosses it, at
100% when the next call is refused."""

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.pricing import cost_of
from app.domain.providers import PROVIDER_LABEL
from app.evals import session as evals
from app.export.js import num_str
from app.llm.calls import Usage
from app.notify import approver_emails, notify
from app.repositories.platform import controls, spent_since
from app.repositories.usage import limits_for, period_starts, share_of, used_since
from app.security.crypto import Secret

log = structlog.get_logger()


class LimitError(Exception):
    """A usage limit is reached: the call was not made."""


@dataclass
class Meter:
    """What a model call is for, so it is recorded against the right things."""

    org_id: str
    # agent_run | drafting | skill_writing | web_search | sandbox | key_test; anything an
    # evaluation calls is recorded as "evaluation" (record_usage).
    feature: str
    agent_id: str | None = None
    run_id: str | None = None
    user_id: str | None = None
    # The call is the run's own (an agent run's model step): its tokens and cost are added to
    # the run as it is recorded, in the same transaction, so the run's totals are always its
    # metered calls' sum, whatever happens to the run afterwards (a crash, a takeover).
    charge_run: bool = False


# The platform administrator's limit on everything a workspace spends (org_controls, or the
# platform's own default): not one of the workspace's own limits, and not theirs to change.
WORKSPACE = "workspace"


def _platform_limit(org_id: str, usd: float) -> dict[str, Any]:
    return {"scope": WORKSPACE, "target": org_id, "period": "month", "max_tokens": None, "max_usd": usd}


def _round(x: float) -> int:
    """Math.round: halves go up."""
    return math.floor(x + 0.5)


def _thousands(n: float) -> str:
    """toLocaleString("en-US") for a whole number."""
    return f"{_round(n):,}"


def _who(limit: dict[str, Any], agent_name: str | None, fallback: str) -> str:
    if limit["scope"] == WORKSPACE:
        return "This workspace"
    if limit["scope"] == "provider":
        return f"The {PROVIDER_LABEL.get(limit['target'], limit['target'])} key"
    return f"The agent “{agent_name or fallback}”"


async def _agent_name(session: AsyncSession, limit: dict[str, Any]) -> str | None:
    if limit["scope"] != "agent":
        return None
    row = (await session.execute(text("select name from agents where id::text = :i"), {"i": limit["target"]})).first()
    return row[0] if row else None


async def _applying(session: AsyncSession, org_id: str, provider: str, agent_id: str | None) -> list[dict[str, Any]]:
    return [
        lim
        for lim in await limits_for(session, org_id)
        if (lim["scope"] == "provider" and lim["target"] == provider)
        or (lim["scope"] == "agent" and agent_id and lim["target"] == agent_id)
    ]


async def _announce(
    session: AsyncSession,
    secret: Secret,
    org_id: str,
    limit: dict[str, Any],
    level: int,
    since: datetime,
    used: dict[str, float],
    agent_name: str | None,
) -> None:
    """Once per threshold per period: the insert does nothing if it was already sent."""
    of = " / ".join(
        x
        for x in (
            f"{_thousands(limit['max_tokens'])} tokens" if limit["max_tokens"] else "",
            f"${limit['max_usd']:.2f}" if limit["max_usd"] else "",
        )
        if x
    )
    spent = f"${used['usd']:.2f} of {of}"
    detail = spent if limit["scope"] == WORKSPACE else f"{_thousands(used['tokens'])} tokens · {spent}"
    row = (
        await session.execute(
            text(
                """insert into usage_alerts (org_id, scope, target, period, level, period_start, detail)
                   values (cast(:o as uuid), :s, :t, :p, :l, :since, :d) on conflict do nothing returning id"""
            ),
            {
                "o": org_id,
                "s": limit["scope"],
                "t": limit["target"],
                "p": limit["period"],
                "l": level,
                "since": since,
                "d": detail,
            },
        )  # fmt: skip
    ).first()
    if not row:
        return
    await session.commit()
    name = _who(limit, agent_name, "an agent")
    await notify(
        session,
        secret,
        org_id,
        event="spend_cap",
        to=await approver_emails(session, org_id),
        subject=f"{name} has reached its usage limit" if level == 100 else f"{name} has used 80% of its usage limit",
        body=f"{name} has used {detail} this {limit['period']}.\n\n"
        + (
            "New model calls are being refused until your platform administrator raises the limit, or the month turns."
            if level == 100 and limit["scope"] == WORKSPACE
            else "New model calls on it are being refused until the limit is raised under Usage & limits, "
            "or the period turns."
            if level == 100
            else "Nothing is blocked yet. Review it under Usage & limits if this is more than expected."
        ),
    )


async def assert_within_limits(
    session: AsyncSession, secret: Secret, org_id: str, provider: str, agent_id: str | None = None
) -> None:
    """Raises LimitError when a call on this key, by this agent, must not go ahead.
    Checked before every model call, so a long run cannot carry the workspace past one."""
    if evals.replaying():  # answered from a recording: nothing is called or spent
        return
    platform = await controls(session, org_id)
    if platform.suspended:
        raise LimitError(platform.why_suspended)
    limits = await _applying(session, org_id, provider, agent_id)
    if not limits and platform.monthly_usd is None:
        return
    starts = await period_starts(session, org_id)
    if platform.monthly_usd is not None:
        spent = await spent_since(session, org_id, starts["month"])
        if spent >= platform.monthly_usd:
            if platform.monthly_usd:
                await _announce(
                    session, secret, org_id, _platform_limit(org_id, platform.monthly_usd), 100, starts["month"],
                    {"tokens": 0, "usd": spent}, None,
                )  # fmt: skip
            raise LimitError(
                f"This workspace has reached its monthly spending limit of ${platform.monthly_usd:,.2f}, set by your "
                "platform administrator, so the call was stopped. They can raise it, or it resets next month."
            )
    for limit in limits:
        since = starts["day"] if limit["period"] == "day" else starts["month"]
        used = await used_since(session, org_id, limit["scope"], limit["target"], since)
        if share_of(limit, used) >= 1:
            agent_name = await _agent_name(session, limit)
            await _announce(session, secret, org_id, limit, 100, since, used, agent_name)
            who = _who(limit, agent_name, "this agent")
            period = "daily" if limit["period"] == "day" else "monthly"
            resets = "tomorrow" if limit["period"] == "day" else "next month"
            raise LimitError(
                f"{who} has reached its {period} usage limit, so the call was stopped. An admin can raise it under "
                f"Usage & limits, or it resets {resets}."
            )


def priced(model: str, u: Usage, replayed: bool = False) -> float:
    """What a call cost: nothing when it was replayed from a recording (no provider was called)."""
    return 0.0 if replayed else cost_of(model or "", u.input, u.output, u.cache_read, u.cache_write)


async def record_usage(
    session: AsyncSession, secret: Secret, meter: Meter, provider: str, model: str, u: Usage, replayed: bool = False
) -> None:
    """Records one model call, then sends the 80% warning when it crossed it. Never
    raises: metering must not break the work it measures. A replayed call is recorded at
    zero cost and marked, so limits and the Usage page leave it out (they count tokens too)."""
    if not (u.input or u.output or u.cache_read or u.cache_write):
        return
    feature = meter.feature
    evaluation = evals.current()
    if evaluation is not None:
        feature = "evaluation"
        if meter.feature != "agent_run":  # a run's own calls are counted as they are made (transport)
            evaluation.spend(0, priced(model, u, replayed))
    try:
        async with session.begin_nested():
            await session.execute(
                text(
                    """insert into usage_events (org_id, provider, model, feature, agent_id, run_id, user_id,
                                                 input_tokens, output_tokens, cache_read_tokens, cache_write_tokens,
                                                 cost_usd, replayed)
                       values (cast(:o as uuid), :p, :m, :f, cast(:a as uuid), cast(:r as uuid), cast(:u as uuid),
                               :i, :out, :cr, :cw, :cost, :replayed)"""
                ),
                {
                    "o": meter.org_id, "p": provider, "m": model or "", "f": feature, "a": meter.agent_id,
                    "r": meter.run_id, "u": meter.user_id, "i": u.input, "out": u.output, "cr": u.cache_read,
                    "cw": u.cache_write, "cost": priced(model, u, replayed), "replayed": replayed,
                },
            )  # fmt: skip
            if meter.charge_run and meter.run_id:
                await session.execute(
                    text(
                        """update runs set input_tokens = input_tokens + :i, output_tokens = output_tokens + :out,
                                  cache_read_tokens = cache_read_tokens + :cr,
                                  cache_write_tokens = cache_write_tokens + :cw,
                                  cost_usd = cost_usd + cast(:cost as numeric)
                            where id = cast(:r as uuid)"""
                    ),
                    {"r": meter.run_id, "i": u.input, "out": u.output, "cr": u.cache_read, "cw": u.cache_write,
                     "cost": num_str(priced(model, u, replayed))},
                )  # fmt: skip
        await session.commit()
        if replayed:  # counts against no limit, so it cannot cross one
            return
        limits = await _applying(session, meter.org_id, provider, meter.agent_id)
        cap = (await controls(session, meter.org_id)).monthly_usd
        if not limits and not cap:
            return
        starts = await period_starts(session, meter.org_id)
        if cap:
            spent = await spent_since(session, meter.org_id, starts["month"])
            if 0.8 <= spent / cap < 1:
                await _announce(
                    session, secret, meter.org_id, _platform_limit(meter.org_id, cap), 80, starts["month"],
                    {"tokens": 0, "usd": spent}, None,
                )  # fmt: skip
        for limit in limits:
            since = starts["day"] if limit["period"] == "day" else starts["month"]
            used = await used_since(session, meter.org_id, limit["scope"], limit["target"], since)
            if 0.8 <= share_of(limit, used) < 1:
                await _announce(
                    session, secret, meter.org_id, limit, 80, since, used, await _agent_name(session, limit)
                )
    except Exception:  # noqa: BLE001 - see the docstring
        log.warning("usage_recording_failed", feature=meter.feature)
