# ruff: noqa: F811 - pytest fixtures imported from other test modules
"""A staging drill never sends a real notification (Phase 1b item 7, app/staging/sink.py).

The drill transport answers what goes through the app's HTTP client. Everything else is kept
as a file instead of sent: notify's email and Slack (when its caller had no client to hand),
the send_email tool, and the SMTP connection test. Here a real SMTP connection, or a client
notify opens itself, fails the test outright. Out of a drill nothing changes."""

import ast
import json
import smtplib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

import app.notify as notify_module
from app.integrations import testers
from app.notify import DRILL_KEPT, notify
from app.security.crypto import encrypt
from app.staging import sink
from app.tools import actions_outbound
from tests.conftest import PASSWORD, TEST_DATABASE_URL, make_settings, needs_db
from tests.test_engine_action_log import Model, ws  # noqa: F401 - fixtures

SECRET = make_settings().auth_secret.get_secret_value()
APP = Path(__file__).resolve().parents[1] / "app"


class NoSMTP:
    def __init__(self, *a: Any, **kw: Any) -> None:
        raise AssertionError("a real SMTP connection was opened")


class NoClient:
    def __init__(self, *a: Any, **kw: Any) -> None:
        raise AssertionError("notify opened an HTTP client of its own")


@pytest.fixture
def no_real_sends(monkeypatch):
    monkeypatch.setattr(smtplib, "SMTP", NoSMTP)
    monkeypatch.setattr(smtplib, "SMTP_SSL", NoSMTP)
    monkeypatch.setattr(notify_module, "httpx", SimpleNamespace(AsyncClient=NoClient))


@pytest.fixture
def armed(tmp_path: Path, no_real_sends):
    root = tmp_path / "drill"
    sink.arm(root)
    yield root
    sink.disarm()


def kept(root: Path, channel: str) -> list[dict[str, Any]]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted((root / "notices" / channel).rglob("*.json"))]


SMTP = {"host": "smtp.example.test", "port": 587, "user": "bot@example.test"}


# --- each path ------------------------------------------------------------------------------------


def test_notify_email_is_kept_not_sent(armed):
    notify_module._send_mail(SMTP, "pw", ["ann@example.test"], "Run failed", "drill d-7 stopped")
    [notice] = kept(armed, "email")
    assert notice == {
        "channel": "email",
        "to": ["ann@example.test"],
        "subject": "Run failed",
        "body": "drill d-7 stopped",
    }
    assert (armed / "notices" / "email" / "d-7").is_dir(), "filed by the drill it names"


def test_the_send_email_tool_is_kept_not_sent(armed):
    out = actions_outbound._send_mail(SMTP, "pw", "Ann <ann@example.test>, bob@example.test", "Paid", "Run 42 paid.")
    assert out["accepted"] == ["ann@example.test", "bob@example.test"] and out["messageId"].startswith("<drill-")
    [notice] = kept(armed, "email")
    assert (notice["subject"], notice["body"]) == ("Paid", "Run 42 paid.")


async def test_the_smtp_connection_test_does_not_reach_a_mail_server(armed):
    conn = {"kind": "smtp", "config": SMTP}
    out = await testers.test_connection(None, None, None, "org", conn, "pw")  # type: ignore[arg-type]
    assert out == {"ok": True, "detail": "Staging drill: the mail server was not contacted"}


def test_unarmed_the_sink_refuses_to_pretend():
    assert not sink.armed()
    with pytest.raises(RuntimeError, match="not armed"):
        sink.keep("email", to=[], subject="", body="")


# --- notify end to end, both channels --------------------------------------------------------------


async def with_channels(ws: dict) -> None:
    org = ws["ann"]["org"]
    await ws["seed"].sql(
        """insert into connections (org_id, name, kind, config, secret_enc) values
             (cast(:o as uuid), 'Mail', 'smtp', cast(:c as jsonb), :pw),
             (cast(:o as uuid), 'Alerts', 'slack', '{"channel": "#ops"}', :hook)""",
        o=org,
        c=json.dumps(SMTP),
        pw=encrypt("pw", SECRET),
        hook=encrypt("https://hooks.slack.example.test/T/B/X", SECRET),
    )


async def recorded(ws: dict, subject: str) -> list[tuple]:
    return [
        tuple(r)
        for r in await ws["seed"].sql(
            "select channel, status, detail from notifications where subject = :s order by channel", s=subject
        )
    ]


@needs_db
async def test_in_a_drill_notify_sends_neither_email_nor_slack(ws, armed):
    """No client passed (as the spend-cap notice is): Slack is kept too, never sent."""
    await with_channels(ws)
    d = ws["deps"](Model())
    async with d.session() as s:
        await notify(s, d.secret, ws["ann"]["org"], event="run_failed", subject="Drill run failed",
                     body="drill d-9 stopped", to=["ann@example.test"])  # fmt: skip
    assert await recorded(ws, "Drill run failed") == [
        ("email", "skipped", DRILL_KEPT),
        ("slack", "skipped", DRILL_KEPT),
    ]
    assert [n["to"] for n in kept(armed, "email")] == [["ann@example.test"]]
    assert [n["to"] for n in kept(armed, "slack")] == ["#ops"]


@needs_db
async def test_out_of_a_drill_notify_sends_as_before(ws, monkeypatch):
    await with_channels(ws)
    sent: list[Any] = []

    class FakeSMTP:
        def __init__(self, host: str, port: int, timeout: float) -> None:
            sent.append(("connect", host, port))

        def __enter__(self) -> "FakeSMTP":
            return self

        def __exit__(self, *exc: Any) -> None: ...
        def ehlo(self) -> None: ...
        def has_extn(self, name: str) -> bool:
            return False

        def login(self, user: str, password: str) -> None: ...
        def send_message(self, msg: Any) -> None:
            sent.append(("mail", msg["To"], msg["Subject"]))

    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    posts: list[httpx.Request] = []
    http = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: posts.append(r) or httpx.Response(200)))
    d = ws["deps"](Model())
    async with d.session() as s:
        await notify(s, d.secret, ws["ann"]["org"], event="run_failed", subject="Real run failed", body="x",
                     to=["ann@example.test"], http=http)  # fmt: skip
    await http.aclose()
    assert sent == [("connect", "smtp.example.test", 587), ("mail", "ann@example.test", "Real run failed")]
    assert [p.url.host for p in posts] == ["hooks.slack.example.test"]
    assert await recorded(ws, "Real run failed") == [("email", "sent", ""), ("slack", "sent", "")]


# --- the app in drill mode --------------------------------------------------------------------------


@needs_db
async def test_a_drill_app_invites_without_sending_anything_and_disarms_when_it_stops(
    client_for, seed, tmp_path: Path, no_real_sends
):
    ann = await seed.person("Ann", owns="Drill Co")
    await seed.sql(
        """insert into connections (org_id, name, kind, config, secret_enc) values
             (cast(:o as uuid), 'Mail', 'smtp', cast(:c as jsonb), :pw),
             (cast(:o as uuid), 'Alerts', 'slack', '{}', :hook)""",
        o=ann["org"],
        c=json.dumps(SMTP),
        pw=encrypt("pw", SECRET),
        hook=encrypt("https://hooks.slack.example.test/T/B/X", SECRET),
    )
    await seed.sql(
        """update orgs set notify = '{"invitation": ["email", "slack"]}' where id = cast(:o as uuid)""", o=ann["org"]
    )
    storage = tmp_path / "storage"
    async with client_for(database_url=TEST_DATABASE_URL, staging_drills_enabled=True, storage_dir=str(storage)) as c:
        assert sink.armed()
        assert (await c.post("/api/auth/login", json={"email": ann["email"], "password": PASSWORD})).status_code == 200
        r = await c.post("/api/members", json={"email": "new.person@example.test", "role": "builder"})
        assert r.status_code == 200, r.text
    assert not sink.armed(), "disarmed when the drill app stops"
    root = storage / "drill"
    [mail] = kept(root, "email")
    assert mail["to"] == ["new.person@example.test"] and "invited you" in mail["subject"]
    # The invitation's Slack notice went through the app's client: the drill transport kept it.
    receipts = [json.loads(p.read_text(encoding="utf-8")) for p in (root / "receipts").rglob("*.json")]
    assert [x["host"] for x in receipts] == ["hooks.slack.example.test"]


# --- every notify caller hands over the app's client -----------------------------------------------

# record_usage is called from every model call; its spend-cap notice relies on the sink instead.
NO_CLIENT_TO_HAND = {"app/llm/metering.py"}


def test_every_notify_caller_passes_the_apps_client():
    missing = []
    for path in APP.rglob("*.py"):
        rel = path.relative_to(APP.parent).as_posix()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "notify"
                and not any(k.arg == "http" for k in node.keywords)
                and rel not in NO_CLIENT_TO_HAND
            ):
                missing.append(f"{rel}:{node.lineno}")
    assert missing == []
