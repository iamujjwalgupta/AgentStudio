"""The audit trail's API on a real database: filters, the summary, what each event is
about and where it opens, paging (including events in the same millisecond), the
CSV, and that a workspace only ever sees its own trail."""

import csv
import io

import pytest

from tests.conftest import PASSWORD, needs_db

pytestmark = needs_db


@pytest.fixture
async def ws(api, seed):
    """Acme (Ann's) has a builder, Bob. Cat's workspace has a trail of its own."""
    ann = await seed.person("Ann", owns="Acme Finance")
    bob = await seed.person("Bob")
    cat = await seed.person("Cat", owns="Cat Co")
    await seed.join(bob["id"], ann["org"], "builder")
    await seed.sql(
        "update users set active_org_id = cast(:o as uuid) where id = cast(:u as uuid)", o=ann["org"], u=bob["id"]
    )

    async def event(org, action, entity, entity_id=None, *, actor=None, detail="{}", ago="1 hour", at=None):
        rows = await seed.sql(
            """insert into audit_events (org_id, actor_id, actor_name, action, entity, entity_id, detail, at)
               values (cast(:o as uuid), cast(:aid as uuid), :an, :act, :ent, :eid, cast(:d as jsonb),
                       coalesce(cast(cast(:at as text) as timestamptz), now() - cast(cast(:ago as text) as interval)))
               returning id::text""",
            o=org,
            aid=actor["id"] if actor else None,
            an=actor["name"] if actor else "system",
            act=action,
            ent=entity,
            eid=entity_id,
            d=detail,
            ago=ago,
            at=at,
        )
        return rows[0][0]

    def as_(person):
        class _C:
            async def __aenter__(self):
                self.ctx = api()
                client = await self.ctx.__aenter__()
                r = await client.post("/api/auth/login", json={"email": person["email"], "password": PASSWORD})
                assert r.status_code == 200
                return client

            async def __aexit__(self, *exc):
                await self.ctx.__aexit__(*exc)

        return _C()

    return {"ann": ann, "bob": bob, "cat": cat, "event": event, "as": as_}


async def _clean(seed, ws):
    """Signing in writes "Signed in" events; the tests count only what they made. In this test's own
    workspaces: other tests are at work in the same database."""
    mine = [ws[who]["org"] for who in ("ann", "bob", "cat")]
    await seed.sql("delete from audit_events where action = 'Signed in' and org_id = any(cast(:o as uuid[]))", o=mine)


async def test_each_event_says_what_it_was_about_and_where_it_opens(ws, seed):
    ann, ev = ws["ann"], ws["event"]
    agent = await seed.agent(ann["org"], "Invoice matcher")
    gone = "00000000-0000-4000-8000-0000000000aa"
    await ev(ann["org"], "Published agent", "agent", agent, actor=ann, detail='{"version": 3}', ago="5 minutes")
    await ev(ann["org"], "Deleted agent", "agent", gone, actor=ann, detail='{"name": "Old bot"}', ago="10 minutes")
    await ev(ann["org"], "Created API key", "api_key", "k1", actor=ann, detail='{"name": "ERP"}', ago="15 minutes")
    await ev(
        ann["org"], "Changed a member's role", "user", "u1", actor=ann, detail='{"member": "b@x.io"}', ago="20 minutes"
    )
    await ev(ann["org"], "Set usage limit", "usage_limit", None, detail='{"maxUsd": 50}', ago="25 minutes")
    await ev(ws["cat"]["org"], "Published agent", "agent", agent, ago="1 minute")  # another workspace's
    async with ws["as"](ws["bob"]) as client:
        await _clean(seed, ws)
        body = (await client.get("/api/audit?summary=1")).json()

    got = [(e["action"], e["target"], e["href"], e["destructive"], e["security"]) for e in body["events"]]
    assert got == [
        ("Published agent", "Invoice matcher", f"/agents/{agent}", False, False),
        ("Deleted agent", "Old bot", None, True, False),
        ("Created API key", "ERP", "/api-keys", False, True),
        ("Changed a member's role", "b@x.io", "/members", False, True),
        ("Set usage limit", None, "/usage", False, False),
    ]
    first = body["events"][0]
    assert first["actor_id"] == ann["id"] and first["actor_name"] == "Ann" and first["detail"] == {"version": 3}
    assert first["at"].endswith("Z") and len(first["at"]) == 24
    assert body["events"][4]["actor_id"] is None and body["events"][4]["actor_name"] == "system"
    assert body["nextCursor"] is None and body["timezone"] == "UTC"

    s = body["summary"]
    assert (s["total"], s["people"], s["publishes"], s["destructive"], s["security"], s["failedChecks"]) == (
        5,
        1,
        1,
        1,
        2,
        0,
    )
    assert s["categories"] == {
        "agents": 2, "runs": 0, "skills": 0, "connections": 0, "access": 2, "workspace": 1, "apps": 0
    }  # fmt: skip
    assert s["actors"] == [
        {"key": ann["id"], "name": "Ann", "count": 4, "system": False},
        {"key": "name:system", "name": "system", "count": 1, "system": True},
    ]


async def test_filters(ws, seed):
    ann, ev = ws["ann"], ws["event"]
    await ev(ann["org"], "Published agent", "agent", "a1", actor=ann, detail='{"name": "Matcher"}', ago="2 hours")
    await ev(ann["org"], "Retired agent", "agent", "a2", actor=ann, detail='{"name": "Old"}', ago="3 days")
    await ev(ann["org"], "Refused a sign-in", "user", None, detail='{"email": "x@y.zz"}', ago="40 days")
    await ev(ann["org"], "Edited skill", "skill", "s1", actor=ann, detail='{"note": "50% off_ok"}', ago="1 hour")
    async with ws["as"](ws["ann"]) as client:
        await _clean(seed, ws)

        async def actions(qs):
            r = await client.get(f"/api/audit?{qs}")
            assert r.status_code == 200, r.text
            return [e["action"] for e in r.json()["events"]]

        assert await actions("") == ["Edited skill", "Published agent", "Retired agent"]  # 30 days by default
        assert await actions("days=0") == ["Edited skill", "Published agent", "Retired agent", "Refused a sign-in"]
        assert await actions("days=1") == ["Edited skill", "Published agent"]
        assert await actions("days=") == await actions("days=0")  # Number("") is 0: all time
        assert await actions("days=abc") == await actions("days=30")
        assert await actions("category=agents&days=0") == ["Published agent", "Retired agent"]
        # A name that only JavaScript's `in` would accept: ignored, not an error.
        assert await actions("category=constructor&days=0") == await actions("days=0")
        assert await actions("flag=destructive&days=0") == ["Retired agent"]
        assert await actions("flag=security&days=0") == ["Refused a sign-in"]
        assert await actions(f"actor={ann['id']}&days=0") == ["Edited skill", "Published agent", "Retired agent"]
        assert await actions("actor=name:system&days=0") == ["Refused a sign-in"]
        assert await actions("q=matcher&days=0") == ["Published agent"]
        # % and _ are searched for as themselves.
        assert await actions("q=50%25&days=0") == ["Edited skill"]
        assert await actions("q=f_o&days=0") == ["Edited skill"]
        assert await actions("q=%25%25%25&days=0") == []
        assert await actions("entity=agent&entityId=a2&days=0") == ["Retired agent"]
        # The first of repeated parameters counts, as URLSearchParams.get gives it.
        assert await actions("days=1&days=0") == ["Edited skill", "Published agent"]
        summary = (await client.get("/api/audit?summary=1&days=0")).json()["summary"]
        assert summary["failedChecks"] == 1 and summary["security"] == 1


async def test_paging_shows_every_event_once_even_within_one_millisecond(ws, seed):
    ann, ev = ws["ann"], ws["event"]
    # Four events in the same millisecond, apart by microseconds, and more around them.
    stamps = [
        "2026-11-20T10:00:00.900000Z",
        "2026-11-20T10:00:00.123900Z",
        "2026-11-20T10:00:00.123700Z",
        "2026-11-20T10:00:00.123500Z",
        "2026-11-20T10:00:00.123100Z",
        "2026-11-20T09:00:00Z",
    ]
    made = [await ev(ann["org"], f"Event {i}", "agent", None, actor=ann, at=t) for i, t in enumerate(stamps)]
    async with ws["as"](ws["ann"]) as client:
        await _clean(seed, ws)
        seen, cursor, pages = [], "", 0
        while True:
            r = await client.get(
                "/api/audit", params={"days": "0", "limit": "2", **({"cursor": cursor} if cursor else {})}
            )
            body = r.json()
            seen += [e["id"] for e in body["events"]]
            pages += 1
            if not body["nextCursor"]:
                break
            cursor = body["nextCursor"]
        # A marker cut to the millisecond (as Next.js made them) still works, for the
        # events strictly before it.
        old_style = (
            await client.get("/api/audit", params={"days": 0, "cursor": f"2026-11-20T10:00:00.124Z|{made[0]}"})
        ).json()
        bad = await client.get("/api/audit", params={"days": 0, "cursor": "not a time|12"})
        huge = await client.get("/api/audit", params={"days": 0, "cursor": "2026-11-20T10:00:00Z|99999999999999999999"})
        ignored = await client.get("/api/audit", params={"days": 0, "cursor": "2026-11-20T10:00:00Z|abc"})
    assert seen == made and pages == 3
    assert [e["id"] for e in old_style["events"]] == made[1:]
    for r in (bad, huge):
        assert r.status_code == 400 and r.json()["detail"] == "That page marker is not valid; start from the top."
    assert ignored.status_code == 200 and len(ignored.json()["events"]) == 6


async def test_limits_like_the_nextjs_app(ws, seed):
    ann, ev = ws["ann"], ws["event"]
    for i in range(5):
        await ev(ann["org"], f"Event {i}", "agent", None, actor=ann, ago=f"{i + 1} minutes")
    async with ws["as"](ws["ann"]) as client:
        await _clean(seed, ws)

        async def page(limit):
            body = (await client.get(f"/api/audit?days=0&limit={limit}")).json()
            return len(body["events"]), body["nextCursor"] is not None

        assert await page(2) == (2, True)
        assert await page(0) == (5, False)  # 0 and NaN mean 100
        assert await page("abc") == (5, False)
        assert await page(-3) == (1, True)  # at least 1
        assert await page("2.5") == (2, True)  # slice(0, 2.5) keeps 2
        assert await page(5) == (5, False)


async def test_csv_has_the_filtered_list_with_quoting(ws, seed):
    ann, ev = ws["ann"], ws["event"]
    await ev(ann["org"], "Published agent", "agent", "a1", actor=ann, detail='{"name": "Say \\"hi\\", then go"}')
    await ev(ann["org"], "Set usage limit", "usage_limit", None, detail='{"maxUsd": 50}', ago="2 hours")
    async with ws["as"](ws["ann"]) as client:
        await _clean(seed, ws)
        r = await client.get("/api/audit?format=csv&category=agents&limit=1")
        everything = await client.get("/api/audit?format=csv&limit=1")
    assert r.headers["content-type"] == "text/csv; charset=utf-8"
    assert r.headers["content-disposition"].startswith('attachment; filename="audit-trail-20')
    assert "\r\n" in everything.text and not everything.text.endswith("\r\n")
    rows = list(csv.reader(io.StringIO(r.text, newline="")))
    assert rows[0] == ["time_utc", "actor", "action", "about", "entity", "entity_id", "detail"]
    assert rows[1][1:6] == ["Ann", "Published agent", 'Say "hi", then go', "agent", "a1"]
    assert rows[1][6] == '{"name":"Say \\"hi\\", then go"}'
    # The limit does not apply to the download.
    assert len(list(csv.reader(io.StringIO(everything.text, newline="")))) == 3
