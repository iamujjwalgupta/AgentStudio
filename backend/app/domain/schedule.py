"""Turns the plain-English schedule a person types into something a machine can
fire, and works out when it next falls due.

A port of src/lib/schedule.ts (parseSchedule, unattendedNotes, describeSchedule,
nextRun), checked against vectors produced by that file itself
(tests/fixtures/schedule_vectors.json). The timezone conversion follows the
TypeScript algorithm step by step rather than Python's own rules for
non-existent and repeated wall-clock times, so the two agree around daylight
saving changes too.

The typed sentence stays the human record. This module derives a structured
schedule from it, and is explicit about the parts it could not honour: a
phrase like "once results are final" names an event no clock can detect, so the
cadence is scheduled and the qualifier is reported back as a caveat.
"""

import re
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

Schedule = dict[str, Any]  # {"freq", "time", "weekday"?, "day"?, "workingDay"?}, as stored in agents.schedule

DAYS = ["sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday"]
ORDINALS = {
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "last": -1,
    "1st": 1, "2nd": 2, "3rd": 3, "4th": 4, "5th": 5,
}  # fmt: skip
DEFAULT_TIME = "08:00"

# ── parsing ──────────────────────────────────────────────────────────────────


def parse_schedule(text: str | None) -> tuple[Schedule | None, str]:
    """(schedule, caveat). The caveat says, in plain language, what could not be honoured."""
    raw = (text or "").strip()
    if not raw:
        return None, ""
    s = raw.lower()

    time = DEFAULT_TIME
    time_stated = False
    t = re.search(r"\b(?:at|by)\s+(\d{1,2})[:.](\d{2})\s*(am|pm)?", s)
    if t:
        h, m = int(t.group(1)), int(t.group(2))
        if t.group(3) == "pm" and h < 12:
            h += 12
        if t.group(3) == "am" and h == 12:
            h = 0
        if h <= 23 and m <= 59:
            time = f"{h:02d}:{m:02d}"
            time_stated = True

    named = next((i for i, d in enumerate(DAYS) if re.search(rf"\b{d}s?\b", s)), -1)
    schedule: Schedule | None = None

    if re.search(r"\bquarter(ly)?\b", s):
        schedule = {"freq": "quarterly", "time": time, "day": 1, "workingDay": True}
    elif (
        re.search(r"\b(working day|weekday|business day)s?\b", s)
        and re.search(r"\bevery\b", s)
        and not re.search(r"\bmonth\b", s)
    ):
        schedule = {"freq": "weekdays", "time": time}
    elif named >= 0:
        schedule = {"freq": "weekly", "time": time, "weekday": named}
    elif re.search(r"\bmonth(ly)?\b", s):
        ord_ = re.search(r"\b(first|second|third|fourth|fifth|last|1st|2nd|3rd|4th|5th)\b", s)
        dom = re.search(r"\bon the (\d{1,2})(?:st|nd|rd|th)?\b", s)
        working = bool(re.search(r"\b(working|business) day\b", s))
        schedule = {
            "freq": "monthly",
            "time": time,
            "day": int(dom.group(1)) if dom else ORDINALS[ord_.group(1)] if ord_ else 1,
            "workingDay": working or not dom,
        }
    elif re.search(r"\bweek(ly)?\b", s):
        schedule = {"freq": "weekly", "time": time, "weekday": 1}
    elif re.search(r"\bday\b|\bdaily\b", s):
        schedule = {"freq": "daily", "time": time}

    if not schedule:
        return None, ""

    # Anything left that names a human event rather than a clock.
    bits = [c.strip() for c in re.findall(r"\b(?:before|after|once|during|when)\b[^,.]*", s)]
    if not time_stated:
        bits.append(f"no time of day was given, so {DEFAULT_TIME} is used")
    return schedule, "; ".join(bits)


def unattended_notes(spec: dict[str, Any]) -> list[str]:
    """Warnings about running a spec unattended, independent of its cadence."""
    declared = spec.get("inputs") or []
    trigger = spec.get("trigger") or {}
    values = trigger.get("inputs") or {}
    filled = 0
    for idx, i in enumerate(declared):
        i = i if isinstance(i, dict) else {}
        key = i.get("key") or (
            re.sub(r"^_+|_+$", "", re.sub(r"[^a-z0-9]+", "_", str(i.get("label") or "").lower())) or f"input_{idx + 1}"
        )
        value = values.get(key)
        if str(value if value is not None else "").strip() != "":
            filled += 1
    needs = len(declared) - filled
    standing = str(trigger.get("input") or "").strip()
    if needs > 0 and not standing:
        return [
            f"this agent asks for {needs} input{'' if needs == 1 else 's'} at run time "
            f"and a scheduled run has nobody to supply {'it' if needs == 1 else 'them'} "
            "— set a standing input on the Schedule step"
        ]
    return []


# ── describing ───────────────────────────────────────────────────────────────


def _nth(n: int) -> str:
    if n == -1:
        return "last"
    words = ["", "first", "second", "third", "fourth", "fifth"]
    return words[n] if 0 < n < len(words) else f"{n}th"


def describe_schedule(s: Schedule, tz: str) -> str:
    at = f"at {s['time']}"
    freq = s["freq"]
    if freq == "daily":
        return f"Every day {at} {tz}"
    if freq == "weekdays":
        return f"Every working day {at} {tz}"
    if freq == "weekly":
        d = DAYS[s.get("weekday", 1)]
        return f"Every {d[0].upper()}{d[1:]} {at} {tz}"
    kind = "working day" if s.get("workingDay") else "day"
    if freq == "monthly":
        return f"Monthly, on the {_nth(s.get('day', 1))} {kind} {at} {tz}"
    return f"Quarterly, on the {_nth(s.get('day', 1))} {kind} of the quarter {at} {tz}"


# ── timezone helpers (the TypeScript algorithm) ─────────────────────────────


def _offset(at: datetime, tz: ZoneInfo) -> timedelta:
    """Offset of tz from UTC at the given instant, to the second (as tzOffset)."""
    off = at.astimezone(tz).utcoffset() or timedelta(0)
    return timedelta(seconds=int(off.total_seconds()))


def _zoned_to_utc(y: int, m: int, d: int, hh: int, mm: int, tz: ZoneInfo) -> datetime:
    """The instant at which a wall-clock time occurs in tz (as zonedToUtc)."""
    guess = datetime(y, m, d, hh, mm, tzinfo=UTC)
    o1 = _offset(guess, tz)
    ts = guess - o1
    o2 = _offset(ts, tz)
    if o2 != o1:
        ts = guess - o2
    return ts


def _is_working_day(day: date) -> bool:
    return day.weekday() < 5  # Monday..Friday


def _days_in_month(y: int, m: int) -> int:
    return ((date(y + (m == 12), m % 12 + 1, 1)) - timedelta(days=1)).day


def _day_for_month(y: int, m: int, day: int, working: bool) -> int | None:
    """The calendar day matching a monthly/quarterly day rule, or None."""
    last = _days_in_month(y, m)
    if not working:
        if day == -1:
            return last
        return day if 1 <= day <= last else None
    if day == -1:
        for d in range(last, 0, -1):
            if _is_working_day(date(y, m, d)):
                return d
        return None
    seen = 0
    for d in range(1, last + 1):
        if _is_working_day(date(y, m, d)):
            seen += 1
            if seen == day:
                return d
    return None


def to_iso_string(d: datetime) -> str:
    """As JavaScript's Date.toISOString(): UTC, milliseconds, Z. For values stored as
    text that the Next.js app also writes and reads (the audit trail)."""
    u = d.astimezone(UTC)
    return u.strftime("%Y-%m-%dT%H:%M:%S.") + f"{u.microsecond // 1000:03d}Z"


# ── the next occurrence ─────────────────────────────────────────────────────


def next_run(s: Schedule, tz_name: str, now: datetime | None = None) -> datetime | None:
    """The first firing strictly after `now` (UTC), or None if it can never fire.
    Walks candidate local days forward, so daylight saving and month lengths are
    handled by the calendar rather than by arithmetic."""
    try:
        hh, mm = (int(x) for x in str(s.get("time", "")).split(":"))
    except ValueError:
        return None
    now = now or datetime.now(UTC)
    tz = ZoneInfo(tz_name or "UTC")
    day = now.astimezone(tz).date()
    freq = s.get("freq")

    for _ in range(800):
        js_weekday = (day.weekday() + 1) % 7  # 0 = Sunday, as in JavaScript
        if freq == "daily":
            matches = True
        elif freq == "weekdays":
            matches = 1 <= js_weekday <= 5
        elif freq == "weekly":
            matches = js_weekday == s.get("weekday", 1)
        elif freq == "monthly":
            matches = _day_for_month(day.year, day.month, s.get("day", 1), bool(s.get("workingDay"))) == day.day
        elif freq == "quarterly":
            matches = (
                day.month % 3 == 1
                and _day_for_month(day.year, day.month, s.get("day", 1), bool(s.get("workingDay"))) == day.day
            )
        else:
            return None
        if matches:
            at = _zoned_to_utc(day.year, day.month, day.day, hh, mm, tz)
            if at > now:
                return at
        day += timedelta(days=1)
    return None
