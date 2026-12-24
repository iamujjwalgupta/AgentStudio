"""Notification settings: what is sent by default, who may choose, that the choice is what the
sender follows, and that each workspace sees its own messages only and no address in them."""

import json

import httpx
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.notifications import EVENTS
from app.notify import DEFAULTS, notify
from tests.conftest import PASSWORD, make_settings, needs_db

URL = "/api/workspace/notifications"


@pytest.fixture
async def shop(seed):
    ann, bob, eve = [await seed.person(n) for n in ("Ann", "Bob", "Eve")]
    await seed.join(bob["id"], ann["org"], "builder")
    return ann, bob, eve


@pytest.fixture
async def web(api):
    async with api() as client:
        yield client


async def sign_in(api, who) -> None:
    r = await api.post("/api/auth/login", json={"email": who["email"], "password": PASSWORD})
    assert r.status_code == 200, r.text


def test_every_message_the_app_can_send_can_be_chosen():
    assert set(EVENTS) == set(DEFAULTS)


@needs_db
async def test_the_choice_is_what_the_sender_follows(web, seed, shop):
    ann, _, _ = shop
    await sign_in(web, ann)
    page = (await web.get(URL)).json()
    assert {e["id"]: e["channels"] for e in page["events"]} == DEFAULTS
    assert page["available"] == {"email": False, "slack": False} and page["recent"] == []

    r = await web.put(URL, json={"event": "invitation", "channels": ["slack", "email", "slack"]})
    assert r.status_code == 200, r.text
    r = await web.put(URL, json={"event": "run_failed", "channels": []})
    chosen = {e["id"]: e["channels"] for e in r.json()["events"]}
    assert chosen == {**DEFAULTS, "invitation": ["email", "slack"], "run_failed": []}  # the others are left alone

    secrets = make_settings().secrets
    async with async_sessionmaker(seed.engine)() as s:
        for event in ("run_failed", "invitation"):
            await notify(s, secrets, ann["org"], event=event, subject=f"About {event}", body="b", to=["x@y.example"])
        await s.commit()
    recent = (await web.get(URL)).json()["recent"]
    assert sorted((m["event"], m["channel"], m["status"]) for m in recent) == [
        ("invitation", "email", "skipped"),
        ("invitation", "slack", "skipped"),
    ]
    assert {m["detail"] for m in recent} == {
        "No email connection in this workspace.",
        "No Slack connection in this workspace.",
    }

    # Kept once each in the audit trail; choosing the same again changes nothing.
    await web.put(URL, json={"event": "run_failed", "channels": []})
    rows = await seed.sql(
        "select detail from audit_events where org_id = cast(:o as uuid) and action = 'Changed notification settings'"
        " order by id",
        o=ann["org"],
    )
    assert [(d["message"], d["from"], d["to"]) for (d,) in rows] == [
        ("Someone was invited to the workspace", ["email"], ["email", "slack"]),
        ("A run failed", ["email", "slack"], []),
    ]


@needs_db
async def test_what_was_stored_before_is_read_as_the_sender_reads_it(web, seed, shop):
    ann, _, _ = shop
    await sign_in(web, ann)
    for stored, channels in (({"invitation": ["fax", "slack"]}, ["slack"]), ({"invitation": "no"}, ["email"])):
        await seed.sql(
            "update orgs set notify = cast(:n as jsonb) where id = cast(:o as uuid)",
            n=json.dumps(stored),
            o=ann["org"],
        )
        page = (await web.get(URL)).json()
        assert next(e for e in page["events"] if e["id"] == "invitation")["channels"] == channels


@needs_db
async def test_only_the_owner_and_admins_and_only_what_exists(web, shop):
    ann, bob, _ = shop
    assert (await web.get(URL)).status_code == 401
    await sign_in(web, bob)
    assert (await web.post("/api/workspace", json={"orgId": ann["org"]})).status_code == 200
    assert (await web.get(URL)).status_code == 403
    assert (await web.put(URL, json={"event": "invitation", "channels": []})).status_code == 403
    await sign_in(web, ann)
    for body in (
        {"event": "weather", "channels": []},
        {"event": "invitation", "channels": ["fax"]},
        {"event": "invitation"},
        {"event": "invitation", "channels": [], "org_id": "x"},
    ):
        assert (await web.put(URL, json=body)).status_code == 422, body


@needs_db
async def test_each_workspace_sees_its_own_and_no_address(web, seed, shop):
    ann, _, eve = shop
    hook = "https://hooks.slack.example/services/T0/B0/very-secret"
    for who, detail in ((ann, f"could not reach {hook} in time"), (eve, "theirs")):
        await seed.sql(
            """insert into notifications (org_id, event, channel, recipient, subject, status, detail)
               values (cast(:o as uuid), 'run_failed', 'slack', '#ops', 'A run failed', 'failed', :d)""",
            o=who["org"],
            d=detail,
        )
    await sign_in(web, ann)
    r: httpx.Response = await web.get(URL)
    assert [m["detail"] for m in r.json()["recent"]] == ["could not reach [address] in time"]
    assert "very-secret" not in r.text

    await web.put(URL, json={"event": "run_failed", "channels": []})
    await sign_in(web, eve)
    page = (await web.get(URL)).json()
    assert next(e for e in page["events"] if e["id"] == "run_failed")["channels"] == ["email", "slack"]
    assert [m["detail"] for m in page["recent"]] == ["theirs"]
