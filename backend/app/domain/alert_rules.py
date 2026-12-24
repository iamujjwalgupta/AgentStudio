"""When a workspace is told that something needs attention, and what about.

What each figure and each kind means is written down here and in app/repositories/operations.py,
once; the pages, the alerts and the README all say the same."""

import math
from typing import Any

# What can need attention, in the order it is shown: the first stop somebody's work.
KINDS: dict[str, str] = {
    "outcome_unknown": "An action may or may not have happened",
    "stuck": "A run has stopped making progress",
    "not_started": "A scheduled run could not start",
    "failing": "An agent keeps failing",
    "approval_waiting": "Approvals have waited too long",
    "cost": "An agent is spending much more than usual",
}

# (name, default, least, most)
NUMBERS: tuple[tuple[str, float, float, float], ...] = (
    ("approvalHours", 4, 1, 720),  # an approval has waited this long
    ("failurePercent", 50, 1, 100),  # this share of an agent's ended runs failed in the last day...
    ("failureRuns", 3, 1, 1000),  # ...and at least this many did
    ("costTimes", 3, 1.5, 100),  # a day's spend is this many times the agent's usual day...
    ("costUsd", 5, 0.01, 1_000_000),  # ...and at least this much
)
WHOLE = ("approvalHours", "failurePercent", "failureRuns")


class RulesRefused(ValueError):
    """What is wrong with the rules, in words for the person setting them."""


NAMES = {
    "approvalHours": "hours an approval may wait",
    "failurePercent": "percentage of runs that fail",
    "failureRuns": "number of failed runs",
    "costTimes": "times the usual spend",
    "costUsd": "smallest spend",
}


def defaults() -> dict[str, Any]:
    return {"notify": True, "off": [], **{n: d for n, d, _, _ in NUMBERS}}


def rules_of(saved: Any) -> dict[str, Any]:
    """The rules as saved, with the default wherever there is nothing usable."""
    out = defaults()
    if not isinstance(saved, dict):
        return out
    if isinstance(saved.get("notify"), bool):
        out["notify"] = saved["notify"]
    if isinstance(saved.get("off"), list):
        out["off"] = [k for k in KINDS if k in saved["off"]]
    for name, _, least, most in NUMBERS:
        v = saved.get(name)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and least <= v <= most:
            out[name] = v
    return out


def checked(asked: Any) -> dict[str, Any]:
    """The rules as asked for, or RulesRefused."""
    if not isinstance(asked, dict):
        raise RulesRefused("Send the alert settings as an object.")
    unknown = set(asked) - set(defaults())
    if unknown:
        raise RulesRefused(f"There is no alert setting called “{sorted(map(str, unknown))[0][:60]}”.")
    out = defaults()
    if "notify" in asked:
        if not isinstance(asked["notify"], bool):
            raise RulesRefused("Say whether to send alerts with true or false.")
        out["notify"] = asked["notify"]
    if "off" in asked:
        off = asked["off"]
        if (
            not isinstance(off, list)
            or any(k not in KINDS for k in off if isinstance(k, str))
            or any(not isinstance(k, str) for k in off)
        ):
            raise RulesRefused("One of the alerts to switch off is not one there is.")
        out["off"] = [k for k in KINDS if k in off]
    for name, _, least, most in NUMBERS:
        if name not in asked:
            continue
        v = asked[name]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not least <= v <= most:
            raise RulesRefused(f"The {NAMES[name]} must be a number from {least:g} to {most:,g}.")
        if name in WHOLE and v != int(v):
            raise RulesRefused(f"The {NAMES[name]} must be a whole number.")
        out[name] = int(v) if name in WHOLE else v
    return out
