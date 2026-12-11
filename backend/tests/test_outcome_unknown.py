# ruff: noqa: F811 - pytest fixtures imported from other test modules
"""A request that may have reached its target, whose answer never came back (Phase 1b item 4).

A read timeout, a connection dropped mid-response, a gateway's 502/504 for a write, an SMTP
server lost mid-message, a database connection lost while committing: the change may or may not
have been made. The tool says so (actions.OutcomeUnknown, in the words it used before), and
under the action log the call is never recorded as a plain failure the model could retry, under
a new call id, into a duplicate:

    safe to repeat (A, B, C, C-int)   carried out once more at once, under the same key, looking
                                      for the first attempt first; unknown again -> asked about
    D                                 never repeated: uncertain, then an outcome check (or the run
                                      fails closed with checks off)

A definite failure (no connection made, an error the target answered with) stays a failure.
Without the action log nothing changes: the model is told what it was told before."""

import smtplib
from typing import Any

import httpx
import pytest

from app.engine.actions import (
    GATEWAY_UNKNOWN,
    ActionUncertain,
    OutcomeUnknown,
    idempotency_key,
    may_have_landed,
    perform,
    retry_since,
)
from app.engine.context import Deps, ToolContext
from app.engine.orchestrator import resume_after_approvals
from app.security.crypto import encrypt
from app.tools import actions_outbound
from app.tools.actions_basic import fetch_error
from app.tools.classes import ToolClass
from tests.conftest import make_settings, needs_db
from tests.test_engine_action_log import WRITER, Model, ws  # noqa: F401 - fixtures
from tests.test_figures import call, say
from tests.test_held_actions import no_waiting  # noqa: F401 - fixtures

REQ = httpx.Request("POST", "https://api.example.test/things")

# --- what may have landed ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("error", "landed"),
    [
        (httpx.ReadTimeout("t", request=REQ), True),
        (httpx.WriteTimeout("t", request=REQ), True),
        (httpx.ReadError("reset", request=REQ), True),
        (httpx.WriteError("broken pipe", request=REQ), True),
        (httpx.RemoteProtocolError("server disconnected", request=REQ), True),
        (httpx.ConnectError("refused", request=REQ), False),
        (httpx.ConnectTimeout("t", request=REQ), False),
        (httpx.PoolTimeout("t", request=REQ), False),
        (httpx.UnsupportedProtocol("ftp", request=REQ), False),
        (httpx.LocalProtocolError("bad header", request=REQ), False),
        (ValueError("not a request error"), False),
    ],
)
def test_which_request_errors_may_have_landed(error, landed):
    assert may_have_landed(error) is landed
    said = fetch_error(error)
    # The same words as before either way: only the kind tells the action log.
    assert str(said) in ("The operation was aborted due to timeout", "fetch failed")
    assert isinstance(said, OutcomeUnknown) is landed


def tool_ctx(handler: Any, kind: str, secret: str, config: dict | None = None, key: str | None = None) -> ToolContext:
    settings = make_settings()
    deps = Deps(None, httpx.AsyncClient(transport=httpx.MockTransport(handler)), settings)  # type: ignore[arg-type]
    conn = {
        "id": "c1",
        "name": "Ops",
        "kind": kind,
        "config": config or {},
        "secret_enc": encrypt(secret, settings.auth_secret.get_secret_value()),
    }
    return ToolContext(deps, "org", "user", {"c1": conn}, [], extra={"action_key": key} if key else {})


@pytest.mark.parametrize(("status", "unknown"), [(504, True), (502, True), (500, False), (400, False), (503, False)])
async def test_a_gateways_answer_to_a_post_is_an_unknown_outcome(status, unknown):
    assert (status in GATEWAY_UNKNOWN) is unknown
    ctx = tool_ctx(lambda r: httpx.Response(status, text="upstream"), "slack", "https://hooks.slack.test/x")
    with pytest.raises(RuntimeError) as e:
        await actions_outbound.post_message({"text": "hi"}, ctx)
    assert str(e.value) == "Slack rejected the message: upstream"
    assert isinstance(e.value, OutcomeUnknown) is unknown


async def test_http_request_a_gateway_timeout_on_a_write_is_unknown_only_under_the_log(monkeypatch):
    async def safe(url: str) -> None:
        return None

    monkeypatch.setattr(actions_outbound, "assert_safe_url", safe)
    answer = lambda r: httpx.Response(504, text="gateway timeout")  # noqa: E731
    cfg = {"baseUrl": "https://api.example.test"}
    post = {"method": "POST", "path": "/payments", "body": {"amount": 1}}

    # Without the log the model is shown the status, as before.
    out = await actions_outbound.http_request(post, tool_ctx(answer, "http", "", cfg))
    assert out["status"] == 504
    # Under the log, a write: the change may have been made.
    with pytest.raises(OutcomeUnknown, match="HTTP 504 from a gateway"):
        await actions_outbound.http_request(post, tool_ctx(answer, "http", "", cfg, key="k1"))
    # A read is only a read.
    get = {"method": "GET", "path": "/payments"}
    assert (await actions_outbound.http_request(get, tool_ctx(answer, "http", "", cfg, key="k2")))["status"] == 504


class FakeSMTP:
    """smtplib.SMTP standing in for a server, failing at `fails` as it is told."""

    fails: BaseException | None = None

    def __init__(self, *a: Any, **kw: Any) -> None: ...
    def __enter__(self) -> "FakeSMTP":
        return self

    def __exit__(self, *exc: Any) -> None: ...
    def ehlo(self) -> None: ...
    def has_extn(self, name: str) -> bool:
        return False

    def login(self, *a: Any) -> None: ...
    def send_message(self, msg: Any) -> dict:
        if FakeSMTP.fails is not None:
            raise FakeSMTP.fails
        return {}


@pytest.mark.parametrize(
    ("fails", "unknown"),
    [
        (smtplib.SMTPServerDisconnected("Connection unexpectedly closed"), True),
        (TimeoutError("timed out"), True),
        (ConnectionResetError("reset by peer"), True),
        (smtplib.SMTPRecipientsRefused({"x@y.test": (550, b"no such user")}), False),
        (smtplib.SMTPDataError(554, b"rejected as spam"), False),
        (smtplib.SMTPSenderRefused(553, b"not allowed", "a@b.test"), False),
    ],
)
def test_an_email_lost_mid_message_is_unknown_and_a_refusal_is_not(monkeypatch, fails, unknown):
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(FakeSMTP, "fails", fails)
    with pytest.raises(Exception) as e:
        actions_outbound._send_mail({"host": "smtp.test", "port": 587}, "", "x@y.test", "Hello", "Body", "k1")
    assert isinstance(e.value, OutcomeUnknown) is unknown
    if not unknown:
        assert e.value is fails, "a refusal reaches the caller as it was raised"


# --- what the action log does with it -----------------------------------------------------------

D = ToolClass("external", "none", "X", True, "Look in {channel} around {time}.")
C = ToolClass("external", "lookup", "X", True, "Search for it.")
B = ToolClass("external", "keyed", "X", True)


class Target:
    """A tool's target, answering each attempt as scripted; what each attempt was given."""

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.attempts: list[dict[str, Any]] = []

    async def __call__(self, key: str) -> Any:
        self.attempts.append({"key": key, "since": retry_since()})
        a = self.answers.pop(0)
        if isinstance(a, BaseException):
            raise a
        return a


async def performed(ws: dict, target: Target, klass: ToolClass, call_id: str = "call-1") -> tuple[Any, str, str]:
    _, run_id = await ws["seed"].agent_with_run(ws["ann"]["org"])
    out = await perform(
        ws["deps"](Model()),
        run_id=run_id,
        org_id=ws["ann"]["org"],
        tool_id="post_message",
        label="Post to Slack",
        call_id=call_id,
        args={"channel": "#ap", "text": "Paid."},
        execute=target,
        klass=klass,
    )
    return out, run_id, idempotency_key(run_id, call_id)


async def state(ws: dict, key: str) -> tuple:
    [(s, err)] = await ws["seed"].sql("select state, error from action_log where idempotency_key = :k", k=key)
    return s, err


@needs_db
async def test_d_an_unknown_outcome_is_never_repeated_and_is_asked_about(ws):
    target = Target(OutcomeUnknown("The operation was aborted due to timeout"), {"posted": True})
    _, run_id = await ws["seed"].agent_with_run(ws["ann"]["org"])
    with pytest.raises(ActionUncertain) as e:
        await perform(
            ws["deps"](Model()), run_id=run_id, org_id=ws["ann"]["org"], tool_id="post_message",
            label="Post to Slack", call_id="call-1", args={"channel": "#ap", "text": "Paid."}, execute=target, klass=D,
        )  # fmt: skip
    assert len(target.attempts) == 1, "not repeated"
    assert str(e.value).startswith(
        "Post to Slack may have been carried out: its request was sent but no answer came back "
        "(The operation was aborted due to timeout), so it was not run again."
    )
    assert e.value.hint.startswith("Look in #ap around ") and e.value.attempted_at
    assert await state(ws, idempotency_key(run_id, "call-1")) == ("uncertain", None)


@needs_db
@pytest.mark.parametrize("klass", [C, B], ids=["lookup", "keyed"])
async def test_safe_to_repeat_it_is_resolved_once_under_the_same_key(ws, klass):
    target = Target(OutcomeUnknown("fetch failed"), {"id": "ISSUE-1", "alreadyCreated": True})
    out, _, key = await performed(ws, target, klass)
    assert out.error is None and out.result == {"id": "ISSUE-1", "alreadyCreated": True}
    assert [a["key"] for a in target.attempts] == [key, key]
    first, again = target.attempts
    assert first["since"] is None and again["since"], "the repeat looks for the first attempt first"
    assert (await state(ws, key))[0] == "done"


@needs_db
async def test_unknown_again_it_is_asked_about_not_retried_further(ws):
    target = Target(OutcomeUnknown("fetch failed"), OutcomeUnknown("fetch failed"), {"never": "reached"})
    with pytest.raises(ActionUncertain):
        await performed(ws, target, C)
    assert len(target.attempts) == 2


@needs_db
async def test_a_definite_failure_stays_a_failure(ws):
    target = Target(RuntimeError("Slack rejected the message: invalid_token"))
    out, _, key = await performed(ws, target, D)
    assert out.error == "Slack rejected the message: invalid_token" and len(target.attempts) == 1
    assert await state(ws, key) == ("failed", "Slack rejected the message: invalid_token")

    target = Target(OutcomeUnknown("fetch failed"), RuntimeError("Jira issue creation failed: no such project"))
    out, _, key = await performed(ws, target, C, call_id="call-2")
    assert out.error == "Jira issue creation failed: no such project"
    assert (await state(ws, key))[0] == "failed"


# --- end to end: a Slack post approved, whose answer never comes back -----------------------------


class SlackTimesOut(Model):
    """The model, and a Slack webhook that takes the agent's post and never answers. (Studio's
    own notices, that the post waits for approval and that the run failed, go to the same
    webhook and are answered.)"""

    posts = 0

    def __call__(self, req: httpx.Request) -> httpx.Response:
        if req.url.host == "hooks.slack.test":
            if req.content != b'{"text":"Run 42 paid."}':
                return httpx.Response(200, text="ok")
            self.posts += 1
            raise httpx.ReadTimeout("timed out", request=req)
        return super().__call__(req)


async def approved_post(ws: dict, **opts: Any) -> tuple[str, SlackTimesOut]:
    secret = make_settings().auth_secret.get_secret_value()
    [(slack,)] = await ws["seed"].sql(
        """insert into connections (org_id, name, kind, config, secret_enc)
           values (cast(:o as uuid), 'AP Slack', 'slack', '{"channel": "#ap"}', :s) returning id::text""",
        o=ws["ann"]["org"],
        s=encrypt("https://hooks.slack.test/services/T/B/X", secret),
    )
    spec = {
        **WRITER,
        "name": "Payment notifier",
        "tools": [{"id": "post_message", "gate": "approval"}],
        "sources": [{"connectionId": slack, "name": "AP Slack", "kind": "slack"}],
    }
    model = SlackTimesOut(call(("post_message", {"text": "Run 42 paid."})), *(say("Posted.") for _ in range(4)))
    run_id = await ws["start"](spec, model, **opts)
    assert (await ws["row"](run_id))["status"] == "awaiting_approval"
    await ws["decide"](run_id)
    await resume_after_approvals(ws["deps"](model, **opts), run_id, ws["user"])
    return run_id, model


@needs_db
async def test_with_the_log_on_the_post_is_not_repeated_and_the_run_does_not_carry_on_as_failed(ws):
    run_id, model = await approved_post(ws)
    r = await ws["row"](run_id)
    assert model.posts == 1
    assert r["status"] == "failed" and r["error"].startswith(
        "Post to Slack may have been carried out: its request was sent but no answer came back"
    )
    assert [s for _, _, _, s in await ws["log"](run_id)] == ["uncertain"]


@needs_db
async def test_with_outcome_checks_on_a_person_is_asked(ws):
    run_id, model = await approved_post(ws, outcome_checks_enabled=True)
    assert model.posts == 1
    assert (await ws["row"](run_id))["status"] == "awaiting_outcome_check"
    [(kind, status)] = await ws["seed"].sql(
        "select kind, status from approvals where run_id = cast(:r as uuid) and kind = 'outcome_check'", r=run_id
    )
    assert (kind, status) == ("outcome_check", "pending")


@needs_db
async def test_with_the_log_off_nothing_changes(ws):
    run_id, model = await approved_post(ws, on=False)
    r = await ws["row"](run_id)
    assert model.posts == 1 and r["status"] == "completed"
    assert await ws["log"](run_id) == []
    # The model was told what it was always told, and carried on.
    told = [p for m in model.sent for c in m["contents"] for p in c["parts"] if "functionResponse" in p]
    assert "The operation was aborted due to timeout" in str(told)
