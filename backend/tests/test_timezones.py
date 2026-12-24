"""One time zone for a workspace: which names are taken, clock changes, new workspaces, changing it
(who may, what it moves, what it leaves alone), and the files dated by it."""

import asyncio
import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker as sessions_of
from sqlalchemy.ext.asyncio import create_async_engine

from app.deliverables.build import _file_name, _when
from app.deliverables.files import generated_at
from app.domain.schedule import next_run, parse_schedule
from app.domain.timezones import canonical, local_to_utc, zone, zone_names
from app.engine.context import Deps
from app.engine.scheduler import _claim
from app.repositories import workspace_time
from app.repositories.agent_detail import sync_schedule
from tests.conftest import PASSWORD, TEST_DATABASE_URL, needs_db

VECTORS = json.loads((Path(__file__).parent / "fixtures" / "clock_changes.json").read_text(encoding="utf-8"))


# ── names ────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("given", "stored"),
    [
        ("Asia/Kolkata", "Asia/Kolkata"),
        ("Asia/Calcutta", "Asia/Kolkata"),  # what Chrome reports in India
        ("Asia/Katmandu", "Asia/Kathmandu"),
        ("Europe/Kiev", "Europe/Kyiv"),
        ("US/Eastern", "America/New_York"),
        (" Europe/London ", "Europe/London"),
        ("UTC", "UTC"),
        ("Etc/UTC", "UTC"),
        ("GMT", "UTC"),
        # Names no place's clock, not a zone, or not text.
        *((bad, None) for bad in ("EST", "CET", "Etc/GMT+5", "Factory", "Mars/Base", "../etc/passwd", "", None, 5, {})),
    ],
)
def test_a_zone_goes_by_todays_name(given, stored):
    assert canonical(given) == stored


def test_every_zone_offered_can_be_used():
    names = zone_names()
    assert names[0] == "UTC" and len(names) > 400 and len(set(names)) == len(names)
    for name in names:
        assert zone(name).key == name == canonical(name)


def test_an_unknown_stored_zone_is_worked_out_in_utc():
    daily = parse_schedule("every day at 9:00")[0]
    now = datetime(2026, 12, 24, 10, tzinfo=UTC)
    for name in ("Mars/Base", "../x", "", None):
        assert next_run(daily, name, now) == datetime(2026, 12, 25, 9, tzinfo=UTC)


# ── clock changes ────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("v", VECTORS, ids=lambda v: f"{v['zone']} {v['day']} {v['time']}")
def test_a_local_time_on_the_day_the_clocks_change(v):
    """The same cases are checked in the browser's copy (frontend/src/lib/builder/schedule.test.ts)."""
    hh, mm = map(int, v["time"].split(":"))
    assert local_to_utc(date.fromisoformat(v["day"]), hh, mm, zone(v["zone"])).isoformat() == v["utc"]


@pytest.mark.parametrize(
    "name",
    [
        "UTC", "Asia/Kolkata", "Asia/Kathmandu", "America/New_York", "Europe/London", "Europe/Berlin",
        "Australia/Sydney", "Australia/Lord_Howe", "Pacific/Chatham", "America/Santiago", "Africa/Cairo",
        "Asia/Beirut", "America/Havana", "Africa/Casablanca", "Antarctica/Troll",
    ],
)  # fmt: skip
@pytest.mark.parametrize("clock", ["00:00", "01:30", "02:30", "23:45"])
def test_a_daily_schedule_fires_once_on_every_local_day_of_a_year(name, clock):
    tz = zone(name)
    now = datetime(2026, 12, 24, 12, tzinfo=UTC)
    day = None
    for _ in range(366):
        now = next_run({"freq": "daily", "time": clock}, name, now)
        local = now.astimezone(tz)
        assert day is None or local.date() == day + timedelta(days=1)
        day = local.date()
        late = datetime.combine(day, local.time()) - datetime.combine(day, datetime.strptime(clock, "%H:%M").time())
        # At the time asked, or on a day the clocks skip it, later by what they skipped.
        assert late == timedelta(0) or (timedelta(0) < late <= timedelta(hours=2) and _changes(tz, day)), local


def _changes(tz, day):
    noon = datetime(day.year, day.month, day.day, 12, tzinfo=tz)
    return noon.utcoffset() != (noon - timedelta(days=1)).utcoffset()


# ── files the platform writes ────────────────────────────────────────────────────────


def test_reports_are_dated_by_the_workspaces_clock():
    late = {"generatedAt": "2026-12-31T20:00:00.000Z"}
    assert generated_at(late, "Asia/Kolkata") == "01/01/2027, 01:30:00 (Asia/Kolkata)"
    assert generated_at(late) == "31/12/2026, 20:00:00"
    # A day with no time is that day everywhere.
    assert generated_at({"generatedAt": "2026-12-31"}, "America/New_York") == "31/12/2026, 00:00:00"
    assert generated_at({"generatedAt": "soon"}, "Asia/Kolkata") == "Invalid Date"
    assert _when(late["generatedAt"], "Asia/Kolkata") == "01 Jan 2027"
    assert _when("2026-12-31", "America/New_York") == "31 Dec 2026"
    now = datetime(2026, 12, 31, 20, tzinfo=UTC).astimezone(zone("Asia/Kolkata"))
    assert _file_name("Daily report", "docx", now) == "Daily report - 01 Jan 2027.docx"


# ── the setting ──────────────────────────────────────────────────────────────────────


async def sign_in(client, person):
    r = await client.post("/api/auth/login", json={"email": person["email"], "password": PASSWORD})
    assert r.status_code == 200


SPEC = {"steps": ["Report."], "trigger": {"type": "schedule", "schedule": "every day at 9:00"}}


async def _agent(seed, person, name, *, status="published", hours=6.0, scheduled=True):
    """An agent due `hours` from now (as the zone before had it)."""
    schedule = parse_schedule("every day at 9:00")[0] if scheduled else None
    [(aid,)] = await seed.sql(
        """insert into agents (org_id, name, status, published_ver, draft_spec, owner_id, schedule, next_run_at,
                               last_run_at)
           values (cast(:o as uuid), :n, :st, 1, cast(:s as jsonb), cast(:u as uuid), cast(:sch as jsonb),
                   case when :armed then now() + make_interval(secs => :secs) end, '2026-11-01T08:00:00Z')
           returning id::text""",
        o=person["org"],
        n=name,
        st=status,
        s=json.dumps(SPEC),
        u=person["id"],
        sch=json.dumps(schedule) if schedule else None,
        armed=scheduled,
        secs=hours * 3600,
    )
    await seed.sql(
        "insert into agent_versions (agent_id, version, spec) values (cast(:a as uuid), 1, cast(:s as jsonb))",
        a=aid,
        s=json.dumps(SPEC),
    )
    return aid


async def _times(seed, org):
    rows = await seed.sql(
        "select name, next_run_at, last_run_at, created_at from agents where org_id = cast(:o as uuid)", o=org
    )
    return {r.name: (r.next_run_at, r.last_run_at, r.created_at) for r in rows}


NINE_IN_KOLKATA = (3, 30)  # 09:00 there, in UTC


@needs_db
async def test_changing_it_moves_what_is_ahead_and_nothing_else(api, seed):
    ann = await seed.person("Ann", owns="Acme")
    for name, kw in {
        "Coming": {},
        "Due": {"hours": -0.1},
        "On demand": {"scheduled": False},
        "Retired": {"status": "retired", "scheduled": False},
    }.items():
        await _agent(seed, ann, name, **kw)
    before = await _times(seed, ann["org"])
    async with api() as client:
        await sign_in(client, ann)
        shown = (await client.get("/api/workspace/timezone", params={"mine": "Asia/Calcutta"})).json()
        assert shown["mine"] == "Asia/Kolkata"
        assert shown["timezone"] == "UTC" and "Asia/Kolkata" in shown["zones"] and "Asia/Calcutta" not in shown["zones"]

        # First what it would do, which does nothing.
        r = await client.get("/api/workspace/timezone/preview", params={"to": "Asia/Calcutta"})
        would = r.json()
        assert would["timezone"] == "Asia/Kolkata" and [a["name"] for a in would["agents"]] == ["Coming"]
        assert would["agents"][0]["schedule"] == "Every day at 09:00 Asia/Kolkata"
        assert await _times(seed, ann["org"]) == before

        done = (await client.put("/api/workspace/timezone", json={"timezone": "Asia/Calcutta"})).json()
        assert done == {"timezone": "Asia/Kolkata", "agents": would["agents"]}
        assert (await client.get("/api/me")).json()["timezone"] == "Asia/Kolkata"
        # The same again changes nothing, and is not a change in the trail.
        again = (await client.put("/api/workspace/timezone", json={"timezone": "Asia/Kolkata"})).json()
        assert again == {"timezone": "Asia/Kolkata", "agents": []}

    after = await _times(seed, ann["org"])
    coming = after["Coming"][0]
    assert (coming.hour, coming.minute) == NINE_IN_KOLKATA and coming > datetime.now(UTC)
    assert coming.isoformat() == datetime.fromisoformat(done["agents"][0]["after"]).isoformat()
    # What has happened keeps its time; a run already due still runs.
    assert after["Coming"][1:] == before["Coming"][1:]
    assert {n: t for n, t in after.items() if n != "Coming"} == {n: t for n, t in before.items() if n != "Coming"}

    trail = await seed.sql(
        "select actor_name, action, detail from audit_events where org_id = cast(:o as uuid) and entity = 'org'",
        o=ann["org"],
    )
    assert [tuple(r) for r in trail] == [
        (
            "Ann",
            "Changed workspace time zone",
            {"from": "UTC", "to": "Asia/Kolkata", "rescheduled": 1, "agents": ["Coming"]},
        )
    ]


@needs_db
async def test_only_the_owner_and_admins(api, seed):
    ann = await seed.person("Ann", owns="Acme")
    async with api() as client:
        assert (await client.get("/api/workspace/timezone")).status_code == 401
    for role, allowed in (("admin", True), ("builder", False), ("approver", False)):
        p = await seed.person(role.title())
        await seed.join(p["id"], ann["org"], role)
        await seed.sql(
            "update users set active_org_id = cast(:o as uuid) where id = cast(:u as uuid)", o=ann["org"], u=p["id"]
        )
        async with api() as client:
            await sign_in(client, p)
            got = [
                (await client.get("/api/workspace/timezone")).status_code,
                (await client.get("/api/workspace/timezone/preview", params={"to": "Asia/Tokyo"})).status_code,
                (await client.put("/api/workspace/timezone", json={"timezone": "Asia/Tokyo"})).status_code,
            ]
            assert got == [200 if allowed else 403] * 3, role
            # Everyone is told the zone their times are in.
            assert (await client.get("/api/me")).json()["timezone"] == "Asia/Tokyo"


@needs_db
@pytest.mark.parametrize("bad", ["Mars/Base", "EST", "", None, 7, "'; drop table orgs; --"])
async def test_what_is_not_a_zone_is_refused(api, seed, bad):
    ann = await seed.person("Ann", owns="Acme")
    async with api() as client:
        await sign_in(client, ann)
        r = await client.put("/api/workspace/timezone", json={"timezone": bad})
        assert (r.status_code, r.json()["detail"]) == (400, workspace_time_unknown())
        assert (await client.get("/api/me")).json()["timezone"] == "UTC"


def workspace_time_unknown():
    from app.api.workspace_time import UNKNOWN

    return UNKNOWN


# ── new workspaces ───────────────────────────────────────────────────────────────────


@needs_db
@pytest.mark.parametrize(
    ("said", "starts"),
    [({"timezone": "Asia/Calcutta"}, "Asia/Kolkata"), ({}, "UTC"), ({"timezone": "Mars/Base"}, "UTC")],
)
async def test_a_new_workspace_starts_in_its_creators_zone(api, seed, said, starts):
    ann = await seed.person("Ann", owns="Acme")
    async with api() as client:
        await sign_in(client, ann)
        r = await client.post("/api/workspace", json={"action": "create", "name": "New", **said})
        seed.orgs.append(r.json()["orgId"])
        assert (await client.get("/api/me")).json()["timezone"] == starts
    [(detail,)] = await seed.sql("select detail from audit_events where org_id = cast(:o as uuid)", o=r.json()["orgId"])
    assert detail["timezone"] == starts
    # The one they were in is as it was.
    [(old,)] = await seed.sql("select timezone from orgs where id = cast(:o as uuid)", o=ann["org"])
    assert old == "UTC"


# ── at the same moment ───────────────────────────────────────────────────────────────


@pytest.fixture
async def sessions():
    engine = create_async_engine(TEST_DATABASE_URL)
    yield sessions_of(engine, expire_on_commit=False)
    await engine.dispose()


@needs_db
async def test_an_agent_published_during_the_change_is_planned_in_the_new_zone(seed, sessions):
    ann = await seed.person("Ann", owns="Acme")
    aid = await _agent(seed, ann, "Just published", status="draft", scheduled=False)

    async def change():
        async with sessions() as s, s.begin():
            await workspace_time.change(s, ann["org"], "Asia/Kolkata")

    async with sessions() as publishing:
        await publishing.execute(text("update agents set status = 'published' where id = cast(:a as uuid)"), {"a": aid})
        await sync_schedule(publishing, aid)  # planned in UTC: the change has not happened yet
        changing = asyncio.create_task(change())
        await asyncio.sleep(0.5)
        assert not changing.done()  # it waits for the agent
        await publishing.commit()
    await changing
    [(at,)] = await seed.sql("select next_run_at from agents where id = cast(:a as uuid)", a=aid)
    assert (at.hour, at.minute) == NINE_IN_KOLKATA


@needs_db
async def test_the_scheduler_never_plans_in_the_zone_just_left(api, seed, sessions):
    ann = await seed.person("Ann", owns="Acme")
    aid = await _agent(seed, ann, "Due", hours=-0.1)
    async with api() as client:
        deps = Deps.of(client._transport.app)
        async with sessions() as s:
            await workspace_time.change(s, ann["org"], "Asia/Kolkata")
            # Held by the change: this tick leaves it for the next one.
            assert aid not in {a["id"] for a in await _claim(deps)}
            await s.commit()
        assert aid in {a["id"] for a in await _claim(deps)}
    [(at,)] = await seed.sql("select next_run_at from agents where id = cast(:a as uuid)", a=aid)
    assert (at.hour, at.minute) == NINE_IN_KOLKATA and at > datetime.now(UTC)


@needs_db
async def test_one_workspaces_bad_zone_does_not_stop_the_others(api, seed):
    ann = await seed.person("Ann", owns="Acme")
    bob = await seed.person("Bob", owns="Beta")
    bad, good = await _agent(seed, ann, "Bad", hours=-0.2), await _agent(seed, bob, "Good", hours=-0.1)
    await seed.sql("update orgs set timezone = 'Mars/Base' where id = cast(:o as uuid)", o=ann["org"])
    async with api() as client:
        claimed = {a["id"] for a in await _claim(Deps.of(client._transport.app))}
    assert {bad, good} <= claimed
    rows = await seed.sql("select next_run_at > now() from agents where id = any(cast(:a as uuid[]))", a=[bad, good])
    assert [r[0] for r in rows] == [True, True]
