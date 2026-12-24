"""Time zones by name: which ones a workspace may use, and the one rule for turning a local time
into an instant.

A workspace's zone decides how its times are shown, when its schedules fire and when its daily and
monthly limits start again. Names are the current ones of the IANA database that ships with the
app (the tzdata package). Older names, which browsers still report (Chrome says Asia/Calcutta),
are turned into today's name for the same place.
"""

from datetime import UTC, date, datetime
from functools import lru_cache
from importlib.resources import files
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import structlog

log = structlog.get_logger(__name__)

DEFAULT = "UTC"
# Every way of saying UTC that is not itself a place.
_UTC = frozenset({"UTC", "Etc/UTC", "GMT", "Etc/GMT", "UCT", "Etc/UCT", "Zulu", "Etc/Zulu", "Universal"})


@lru_cache
def _tables() -> tuple[frozenset[str], dict[str, str]]:
    data = files("tzdata") / "zoneinfo"
    rows = (data / "zone.tab").read_text(encoding="utf-8").splitlines()
    places = frozenset(r.split("\t")[2].strip() for r in rows if r and not r.startswith("#"))
    links = {}
    for line in (data / "tzdata.zi").read_text(encoding="utf-8").splitlines():
        if line.startswith("L "):
            _, target, alias = line.split()
            links[alias] = target
    return places, links


def zone_names() -> list[str]:
    """The zones a workspace may use: UTC, and one for every place in the IANA database."""
    return [DEFAULT, *sorted(_tables()[0])]


def canonical(name: Any) -> str | None:
    """Today's name for a zone, or None when it is not one a workspace may use: not a zone at all,
    or a bare abbreviation or offset ("EST", "Etc/GMT+5"), which names no place's clock."""
    if not isinstance(name, str):
        return None
    name = name.strip()
    if name in _UTC:
        return DEFAULT
    places, links = _tables()
    if name in places:
        return name
    target = links.get(name) if "/" in name else None
    return target if target in places else None


def zone(name: str | None) -> ZoneInfo:
    """The zone to work in. A stored name this server does not know is worked out in UTC, and said
    in the log: one workspace's setting never stops a scheduler tick that serves them all."""
    try:
        return ZoneInfo(name or DEFAULT)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        log.warning("timezone.unknown", timezone=name, used=DEFAULT)
        return ZoneInfo(DEFAULT)


def local_to_utc(day: date, hh: int, mm: int, tz: ZoneInfo) -> datetime:
    """The instant at which a clock in `tz` shows this time on this day.

    When the clocks go forward past it, that much later (02:30 becomes 03:30): never earlier than
    asked, and never skipped. When the clocks go back over it, the first of the two. The same rule
    as `localToUtc` in frontend/src/lib/builder/schedule.ts."""
    at = datetime(day.year, day.month, day.day, hh, mm, tzinfo=tz)  # fold=0 is this rule (PEP 495)
    return at.astimezone(UTC)
