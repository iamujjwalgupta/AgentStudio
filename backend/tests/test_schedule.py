"""The Python schedule module gives exactly the answers of the Next.js app's
src/lib/schedule.ts, recorded in fixtures/schedule_vectors.json by that file
itself (fixtures/make_schedule_vectors.mjs): 45 phrases, 1,960 next-run cases
across 7 timezones and start times around daylight saving changes, month ends
and a leap year, descriptions, and unattended-run warnings."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.domain.schedule import describe_schedule, next_run, parse_schedule, to_iso_string, unattended_notes

V = json.loads((Path(__file__).parent / "fixtures" / "schedule_vectors.json").read_text(encoding="utf-8"))


def iso(d: datetime | None) -> str | None:
    return to_iso_string(d) if d else None


@pytest.mark.parametrize("case", V["parse"], ids=lambda c: c["text"] or "<empty>")
def test_parse_matches_nextjs(case):
    schedule, caveat = parse_schedule(case["text"])
    assert schedule == case["schedule"]
    assert caveat == case["caveat"]


def test_parse_keeps_the_same_key_order_as_nextjs():
    # agents.schedule is stored as JSON; same keys in the same order.
    for case in V["parse"]:
        if case["schedule"]:
            assert list(parse_schedule(case["text"])[0]) == list(case["schedule"])


# The two cases where the Next.js app is wrong, both on a day the clocks change: it ran a time that
# is repeated again an hour later (London), and a time that is skipped an hour early (New York).
# Here: once, and an hour late (app/domain/timezones.py).
CORRECTED = {
    ("01:30", "Europe/London", "2026-10-25T00:30:00Z"): "2026-10-26T01:30:00.000Z",
    ("02:30", "America/New_York", "2026-03-08T06:00:00Z"): "2026-03-08T07:30:00.000Z",
}


def test_every_next_run_matches_nextjs():
    wrong = []
    corrected = dict(CORRECTED)
    for c in V["next"]:
        got = iso(next_run(c["schedule"], c["tz"], datetime.fromisoformat(c["from"].replace("Z", "+00:00"))))
        if got != corrected.pop((c["schedule"]["time"], c["tz"], c["from"]), c["next"]):
            wrong.append((c["schedule"], c["tz"], c["from"], c["next"], got))
    assert not wrong, f"{len(wrong)} of {len(V['next'])} differ, e.g. {wrong[:3]}"
    assert not corrected


def test_descriptions_match_nextjs():
    for c in V["describe"]:
        assert describe_schedule(c["schedule"], c["tz"]) == c["text"]


@pytest.mark.parametrize("case", V["notes"], ids=lambda c: json.dumps(c["spec"])[:60])
def test_unattended_notes_match_nextjs(case):
    assert unattended_notes(case["spec"]) == case["notes"]


def test_a_bad_time_never_fires():
    assert next_run({"freq": "daily", "time": "soon"}, "UTC") is None


def test_iso_strings_are_javascripts():
    assert to_iso_string(datetime(2026, 12, 3, 7, 30, 0, 123456, tzinfo=UTC)) == "2026-12-03T07:30:00.123Z"
    ist = datetime.fromisoformat("2026-12-03T13:00:00+05:30")
    assert to_iso_string(ist) == "2026-12-03T07:30:00.000Z"
