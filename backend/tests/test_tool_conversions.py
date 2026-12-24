# ruff: noqa: F811 - pytest fixtures imported from the action-log tests
"""External tools made safe to repeat (Phase 1b stage 7, app/tools/call_class.py).

- github_create_issue and jira_create_issue (C): the issue carries the call's key; a repeat
  after a run stopped looks for it first, and asks a person when it cannot tell;
- http_request: reads (A); PUT/DELETE where the API follows HTTP semantics (A); POST/PATCH with
  an Idempotency-Key where the API honours one (B); otherwise D;
- sql_execute with marked changes (C): the statement and its marker commit together;
- a call whose first attempt could not be repeated is never repeated because its connection
  was changed since;
- Slack, Teams and email stay D.

The engine tests stop a run where the process could die, as tests/test_recovery.py does, and
count what reached the outside system."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from app.engine import actions
from app.engine.orchestrator import resume_after_approvals
from app.tools.actions_outbound import marker
from app.tools.call_class import HTTP_KEYED, HTTP_READ, HTTP_REPEATABLE, SQL_MARKED, call_class, http_class
from app.tools.classes import CLASSES
from tests.conftest import TEST_DATABASE_URL, needs_db
from tests.test_engine_action_log import MARK, Crash, Model, crash_at, ledger, ws  # noqa: F401 - fixtures
from tests.test_figures import call, say
from tests.test_held_actions import PURPOSE, no_waiting, scratch  # noqa: F401 - fixtures
from tests.test_outbound_actions import ctx_with, run
from tests.test_recovery import CHECKS, ONCE, recover, stale

KEY = "0123456789abcdef0123456789abcdef"


def retrying(since: str | None) -> Any:
    """As actions.perform sets it around a repeat."""
    return actions._RETRY_SINCE.set(since)


# --- the class of a call --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "retries", "expected"),
    [
        ("GET", None, HTTP_READ),
        ("head", "none", HTTP_READ),
        ("POST", None, CLASSES["http_request"]),
        ("PUT", None, CLASSES["http_request"]),
        ("PUT", "http", HTTP_REPEATABLE),
        ("DELETE", "http", HTTP_REPEATABLE),
        ("POST", "http", CLASSES["http_request"]),
        ("POST", "idempotency-key", HTTP_KEYED),
        ("PATCH", "idempotency-key", HTTP_KEYED),
        ("POST", "always", CLASSES["http_request"]),  # an unknown setting is none
    ],
)
def test_an_http_call_is_as_safe_to_repeat_as_its_method_and_connection_say(method, retries, expected):
    assert http_class(method, {"retries": retries} if retries else {}) == expected


def test_a_sql_call_is_repeatable_only_where_its_connection_marks_changes():
    ctx = ctx_with({"kind": "postgres", "name": "Ledger", "config": {"markChanges": True}})
    assert call_class("sql_execute", {"connection": "Ledger"}, ctx) == SQL_MARKED
    # The connection the tool will use, as it finds it (the only one of its kind, if unnamed).
    assert call_class("sql_execute", {}, ctx) == SQL_MARKED
    assert call_class("sql_execute", {"connection": "Ledger"}, ctx_with()) == CLASSES["sql_execute"]
    unmarked = ctx_with({"kind": "postgres", "name": "Ledger", "config": {"allowWrites": True}})
    assert call_class("sql_execute", {"connection": "Ledger"}, unmarked) == CLASSES["sql_execute"]
    assert call_class("http_request", {"connection": "x", "method": "GET"}, ctx) == CLASSES["http_request"]


def test_webhooks_and_email_still_ask_a_person():
    for tool in ("post_message", "post_teams_message", "send_email"):
        assert CLASSES[tool].idempotency == "none" and CLASSES[tool].verify_hint, tool
    for tool in ("github_create_issue", "jira_create_issue"):
        assert CLASSES[tool].idempotency == "lookup" and CLASSES[tool].verify_hint, tool


# --- GitHub -------------------------------------------------------------------------------------


class FakeGitHub:
    """api.github.com for one repository: issues are made by POST and listed newest first."""

    def __init__(self, older: int = 0) -> None:
        self.issues: list[dict[str, Any]] = []
        self.posts = 0
        for _ in range(older):
            self._add("Earlier", "", datetime.now(UTC) - timedelta(days=1))

    def _add(self, title: str, body: str, at: datetime) -> dict[str, Any]:
        n = len(self.issues) + 1
        issue = {
            "number": n,
            "title": title,
            "body": body,
            "state": "open",
            "html_url": f"https://github.com/acme/ops/issues/{n}",
            "created_at": at.isoformat().replace("+00:00", "Z"),
        }
        self.issues.append(issue)
        return issue

    def __call__(self, req: httpx.Request) -> httpx.Response:
        if req.method == "POST":
            self.posts += 1
            b = json.loads(req.content)
            return httpx.Response(201, json=self._add(b["title"], b.get("body") or "", datetime.now(UTC)))
        per_page = int(req.url.params.get("per_page", "30"))
        return httpx.Response(200, json=list(reversed(self.issues))[:per_page])


def github_ctx(gh: FakeGitHub, key: str | None = KEY) -> Any:
    ctx = ctx_with(
        {"kind": "github", "name": "GitHub", "config": {"repo": "acme/ops"}, "secret": "ghp_x"},
        http=httpx.AsyncClient(transport=httpx.MockTransport(gh)),
    )
    if key:
        ctx.extra["action_key"] = key
    return ctx


ISSUE = {"title": "Duplicate payment run", "body": "Two runs on the 3rd."}


async def test_a_github_issue_carries_its_calls_key_out_of_sight():
    gh = FakeGitHub()
    out = await run("github_create_issue", ISSUE, github_ctx(gh))
    assert out["number"] == 1 and gh.posts == 1
    assert gh.issues[0]["body"] == f"Two runs on the 3rd.\n\n<!-- {marker(KEY)} -->"


async def test_a_repeated_github_create_finds_its_issue_instead_of_making_another():
    gh = FakeGitHub(older=3)
    await run("github_create_issue", ISSUE, github_ctx(gh))
    token = retrying((datetime.now(UTC) - timedelta(minutes=10)).isoformat())
    try:
        out = await run("github_create_issue", ISSUE, github_ctx(gh))
    finally:
        actions._RETRY_SINCE.reset(token)
    assert gh.posts == 1
    assert (out["number"], out["alreadyCreated"]) == (4, True)


async def test_a_repeated_github_create_that_finds_nothing_makes_the_issue_once():
    gh = FakeGitHub(older=3)
    token = retrying((datetime.now(UTC) - timedelta(minutes=10)).isoformat())
    try:
        out = await run("github_create_issue", ISSUE, github_ctx(gh))
    finally:
        actions._RETRY_SINCE.reset(token)
    assert gh.posts == 1 and "alreadyCreated" not in out


async def test_a_github_create_that_cannot_look_far_enough_back_cannot_tell():
    gh = FakeGitHub()
    for _ in range(100):  # a busy repository: 100 issues since the attempt
        gh._add("Busy", "", datetime.now(UTC))
    token = retrying((datetime.now(UTC) - timedelta(minutes=10)).isoformat())
    try:
        with pytest.raises(actions.CannotTell, match="too many"):
            await run("github_create_issue", ISSUE, github_ctx(gh))
    finally:
        actions._RETRY_SINCE.reset(token)
    assert gh.posts == 0


# --- Jira ---------------------------------------------------------------------------------------


class FakeJira:
    """Jira Cloud's enhanced search (/rest/api/3/search/jql: pages by token, no total, the
    newest first) and issue creation. The retired /rest/api/3/search answers 410, as it does."""

    def __init__(self, busy: int = 0, page: int = 100, last_flag: bool = True) -> None:
        self.issues: list[dict[str, Any]] = []
        self.posts = 0
        self.searches: list[str] = []
        self.paths: list[str] = []
        self.counted: list[str] = []
        self.page = page
        self.last_flag = last_flag  # False: a page that never says it is the last (a known Jira fault)
        self.fail_search: Exception | int | None = None
        self.fail_post: Exception | None = None
        for _ in range(busy):
            self._add("Busy", "nothing to see")

    def _add(self, summary: str, description: Any) -> dict[str, Any]:
        n = len(self.issues) + 1
        issue = {"id": str(n), "key": f"OPS-{n}", "fields": {"summary": summary, "description": description}}
        self.issues.append(issue)
        return issue

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.paths.append(req.url.path)
        if req.url.path == "/rest/api/3/search":
            return httpx.Response(410, json={"errorMessages": ["The requested API has been removed."]})
        if req.url.path == "/rest/api/3/search/approximate-count":
            self.counted.append(json.loads(req.content)["jql"])
            return httpx.Response(200, json={"count": len(self.issues)})
        if req.method == "POST":
            if self.fail_post is not None:
                raise self.fail_post
            self.posts += 1
            fields = json.loads(req.content)["fields"]
            issue = self._add(fields["summary"], fields["description"])
            return httpx.Response(201, json={"id": issue["id"], "key": issue["key"]})
        assert req.url.path == "/rest/api/3/search/jql", req.url.path
        if isinstance(self.fail_search, Exception):
            raise self.fail_search
        if isinstance(self.fail_search, int):
            return httpx.Response(self.fail_search, json={"errorMessages": ["broken"]})
        self.searches.append(req.url.params["jql"])
        newest = list(reversed(self.issues))
        at = int(req.url.params.get("nextPageToken") or 0)
        size = min(self.page, int(req.url.params["maxResults"]))
        chunk = newest[at : at + size]
        more = at + size < len(newest)
        body: dict[str, Any] = {"issues": chunk, "isLast": not more if self.last_flag else False}
        if more:
            body["nextPageToken"] = str(at + size)
        return httpx.Response(200, json=body)


def jira_ctx(jira: FakeJira) -> Any:
    ctx = ctx_with(
        {
            "kind": "jira",
            "name": "Jira",
            "config": {"host": "https://acme.atlassian.net", "email": "bot@acme.test", "project": "OPS"},
            "secret": "tok",
        },
        http=httpx.AsyncClient(transport=httpx.MockTransport(jira)),
    )
    ctx.extra["action_key"] = KEY
    return ctx


TICKET = {"summary": "Check the payment run", "description": "Two runs on the 3rd."}


async def create_again(jira: FakeJira, ago: timedelta = timedelta(minutes=10)) -> Any:
    """jira_create_issue repeated, its first attempt `ago`."""
    token = retrying((datetime.now(UTC) - ago).isoformat())
    try:
        return await run("jira_create_issue", TICKET, jira_ctx(jira))
    finally:
        actions._RETRY_SINCE.reset(token)


async def test_a_repeated_jira_create_finds_its_issue_by_the_marker_in_its_description():
    jira = FakeJira()
    first = await run("jira_create_issue", TICKET, jira_ctx(jira))
    assert first["key"] == "OPS-1"
    assert marker(KEY) in json.dumps(jira.issues[0]["fields"]["description"])

    again = await create_again(jira)
    assert (again["key"], again["alreadyCreated"], jira.posts) == ("OPS-1", True, 1)
    # Searched back to the attempt, with a margin for clocks, on the enhanced search.
    assert (
        jira.searches[0].startswith('project = "OPS" AND created >= "-1')
        and "ORDER BY created DESC" in jira.searches[0]
    )
    assert "/rest/api/3/search" not in jira.paths and "/rest/api/3/search/jql" in jira.paths


async def test_a_repeated_jira_create_follows_the_pages_to_its_issue():
    jira = FakeJira(page=30)
    await run("jira_create_issue", TICKET, jira_ctx(jira))
    for _ in range(70):  # 70 newer issues: the attempt's is on the third page of 30
        jira._add("Busy", "")
    again = await create_again(jira)
    assert (again["key"], again["alreadyCreated"], jira.posts) == ("OPS-1", True, 1)
    assert len(jira.searches) == 3


async def test_a_repeated_jira_create_that_finds_nothing_makes_the_issue_once():
    jira = FakeJira(busy=3, page=2)
    out = await create_again(jira)
    assert jira.posts == 1 and "alreadyCreated" not in out and out["key"] == "OPS-4"


async def test_a_jira_create_with_more_candidates_than_it_can_read_cannot_tell():
    jira = FakeJira(busy=500)
    with pytest.raises(actions.CannotTell, match="too many"):
        await create_again(jira)
    assert jira.posts == 0


@pytest.mark.parametrize(
    ("fault", "says"),
    [
        (httpx.ConnectError("refused"), "could not be read"),
        (httpx.ReadTimeout("timed out"), "could not be read"),
        (500, "answered HTTP 500"),
        (410, "answered HTTP 410"),
    ],
)
async def test_a_jira_create_whose_search_fails_cannot_tell(fault, says):
    jira = FakeJira()
    jira.fail_search = fault
    with pytest.raises(actions.CannotTell, match=says):
        await create_again(jira)
    assert jira.posts == 0, "never made blind"


async def test_a_search_that_never_says_it_listed_everything_cannot_tell():
    jira = FakeJira(busy=3, last_flag=False)
    with pytest.raises(actions.CannotTell, match="did not say whether it listed every issue"):
        await create_again(jira)
    assert jira.posts == 0


async def test_a_moments_old_attempt_not_found_cannot_tell_as_the_search_may_lag():
    """An issue made seconds ago may not be listed yet: not finding it proves nothing."""
    jira = FakeJira(busy=2)
    with pytest.raises(actions.CannotTell, match="too recent"):
        await create_again(jira, ago=timedelta(seconds=20))
    assert jira.posts == 0
    # Found, it is found however recent.
    await run("jira_create_issue", TICKET, jira_ctx(jira))
    again = await create_again(jira, ago=timedelta(seconds=20))
    assert again["alreadyCreated"] and jira.posts == 1


async def test_a_jira_create_whose_answer_is_lost_is_not_made_again_at_once():
    """Item 4 with Item 5: the create's answer is lost (OutcomeUnknown); the action log carries
    it out once more at once, and the search, too soon to be sure, cannot tell -> asked about."""
    jira = FakeJira()
    jira.fail_post = httpx.ReadTimeout("timed out")
    with pytest.raises(actions.OutcomeUnknown):
        await run("jira_create_issue", TICKET, jira_ctx(jira))
    jira.fail_post = None
    with pytest.raises(actions.CannotTell, match="too recent"):
        await create_again(jira, ago=timedelta(seconds=1))
    assert jira.posts == 0


async def test_jira_search_uses_the_enhanced_search_and_still_says_how_many_matched():
    jira = FakeJira(busy=3)
    jql = 'project = OPS AND status = "To Do"'
    out = await run("jira_search_issues", {"jql": jql, "limit": 10}, jira_ctx(jira))
    assert (out["total"], out["count"]) == (3, 3) and jira.counted == []
    assert jira.paths == ["/rest/api/3/search/jql"] and jira.searches == [jql]
    assert out["issues"][0]["key"] == "OPS-3"

    # More than a page: the count is Jira's approximate one.
    jira = FakeJira(busy=30)
    out = await run("jira_search_issues", {"jql": jql, "limit": 5}, jira_ctx(jira))
    assert (out["total"], out["count"]) == (30, 5) and jira.counted == [jql]


async def test_jira_search_without_a_count_says_none_rather_than_a_wrong_number():
    class NoCount(FakeJira):
        def __call__(self, req: httpx.Request) -> httpx.Response:
            if req.url.path.endswith("/approximate-count"):
                return httpx.Response(403, json={"errorMessages": ["no"]})
            return super().__call__(req)

    out = await run("jira_search_issues", {"jql": "project = OPS", "limit": 5}, jira_ctx(NoCount(busy=30)))
    assert (out["total"], out["count"]) == (None, 5)


async def test_jira_search_failures_read_as_before():
    jira = FakeJira()
    jira.fail_search = 400
    with pytest.raises(RuntimeError, match="^Jira search failed: broken$"):
        await run("jira_search_issues", {"jql": "nonsense ="}, jira_ctx(jira))


# --- HTTP ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "retries", "sent"),
    [("POST", "idempotency-key", True), ("POST", None, False), ("GET", "idempotency-key", False)],
)
async def test_an_idempotency_key_is_sent_only_where_the_api_honours_it(monkeypatch, method, retries, sent):
    async def public(url: str) -> None:
        return None

    monkeypatch.setattr("app.tools.actions_outbound.assert_safe_url", public)
    seen: list[httpx.Request] = []

    def api(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json={"ok": True})

    config: dict[str, Any] = {"baseUrl": "https://api.example.com"}
    if retries:
        config["retries"] = retries
    ctx = ctx_with(
        {"kind": "http", "name": "Pay", "config": config}, http=httpx.AsyncClient(transport=httpx.MockTransport(api))
    )
    ctx.extra["action_key"] = KEY
    await run("http_request", {"connection": "Pay", "method": method, "path": "/holds", "body": {"id": 1}}, ctx)
    assert seen[0].headers.get("idempotency-key") == (KEY if sent else None)


# --- through the engine: a run stopped while carrying the action out -------------------------------


def routed(model: Model, outside: Any) -> Any:
    def handle(req: httpx.Request) -> httpx.Response:
        return model(req) if "generativelanguage" in req.url.host else outside(req)

    return handle


async def github_agent(ws: dict) -> dict:
    from app.security.crypto import encrypt
    from tests.conftest import make_settings

    [(conn,)] = await ws["seed"].sql(
        """insert into connections (org_id, name, kind, config, secret_enc)
           values (cast(:o as uuid), 'GitHub', 'github', '{"repo": "acme/ops"}', :s) returning id::text""",
        o=ws["ann"]["org"],
        s=encrypt("ghp_x", make_settings().auth_secret.get_secret_value()),
    )
    return {
        "name": "Issue raiser",
        "steps": ["Raise the issue."],
        "sources": [{"connectionId": conn, "scope": "Issues."}],
        "tools": [{"id": "github_create_issue", "gate": "approval"}],
        "inputs": [],
        "output": {"format": "Short answer", "instructions": ""},
        "guardrails": {"maxSteps": 10},
    }


@pytest.mark.parametrize("point", ["after_intended", "after_execute"])
@needs_db
async def test_a_github_issue_is_raised_once_whatever_point_the_run_stopped_at(ws, point):
    spec = await github_agent(ws)
    gh = FakeGitHub(older=2)
    model = Model(call(("github_create_issue", ISSUE)), say("Raised."), say("Raised."))
    run_id = await ws["start"](spec, routed(model, gh))
    assert (await ws["row"](run_id))["status"] == "awaiting_approval"
    await ws["decide"](run_id)
    with pytest.raises(Crash):
        await resume_after_approvals(ws["deps"](routed(model, gh), fault=crash_at(point)), run_id, ws["user"])
    assert gh.posts == (1 if point == "after_execute" else 0)

    await stale(ws, run_id)
    assert await recover(ws, routed(model, gh)) == {run_id: "resumed"}
    r = await ws["row"](run_id)
    assert (r["status"], r["output"]) == ("completed", "Raised."), r["error"]
    assert gh.posts == 1, "raised once"
    assert [s for t, c, k, s in await ws["log"](run_id)] == ["done"]


@needs_db
async def test_a_github_create_that_cannot_tell_asks_a_person(ws):
    spec = await github_agent(ws)
    gh = FakeGitHub()
    model = Model(call(("github_create_issue", ISSUE)), say("Raised."), say("Raised."))
    run_id = await ws["start"](spec, routed(model, gh))
    await ws["decide"](run_id)
    with pytest.raises(Crash):
        await resume_after_approvals(
            ws["deps"](routed(model, gh), fault=crash_at("after_intended")), run_id, ws["user"]
        )
    for _ in range(100):
        gh._add("Busy", "", datetime.now(UTC))

    await stale(ws, run_id)
    await recover(ws, routed(model, gh), **CHECKS)
    assert (await ws["row"](run_id))["status"] == "awaiting_outcome_check"
    assert gh.posts == 0
    assert [s for t, c, k, s in await ws["log"](run_id)] == ["uncertain"]


# --- SQL with marked changes --------------------------------------------------------------------


@pytest.fixture
async def marks():
    """The marker table sql_execute keeps in a database whose connection marks changes: here the
    test database itself, so it is dropped before and after."""
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    engine = create_async_engine(TEST_DATABASE_URL)  # type: ignore[arg-type]

    async def drop() -> None:
        async with engine.begin() as c:
            await c.execute(text("drop table if exists agent_studio_changes"))

    await drop()

    async def rows() -> list[tuple]:
        async with engine.connect() as c:
            return [
                tuple(r) for r in (await c.execute(text("select command, row_count from agent_studio_changes"))).all()
            ]

    yield rows
    await drop()
    await engine.dispose()


async def mark_changes(ws: dict, spec: dict, on: bool = True) -> None:
    [conn] = [s["connectionId"] for s in spec["sources"]]
    await ws["seed"].sql(
        "update connections set config = cast(:c as jsonb) where id = cast(:i as uuid)",
        c=json.dumps({"allowWrites": True, "markChanges": on}),
        i=conn,
    )


async def held_mark(ws: dict, ledger: dict, model: Model) -> str:
    run_id = await ws["start"](ledger, model)
    assert (await ws["row"](run_id))["status"] == "awaiting_approval"
    await ws["decide"](run_id)
    return run_id


def mark_model() -> Model:
    return Model(call(("sql_execute", {"sql": MARK, "purpose": PURPOSE})), say("Marked."), say("Marked."))


@pytest.mark.parametrize("point", ["after_intended", "after_execute"])
@needs_db
async def test_a_marked_change_is_made_once_whatever_point_the_run_stopped_at(ws, ledger, scratch, marks, point):
    await mark_changes(ws, ledger)
    model = mark_model()
    run_id = await held_mark(ws, ledger, model)
    with pytest.raises(Crash):
        await resume_after_approvals(ws["deps"](model, fault=crash_at(point)), run_id, ws["user"])

    await stale(ws, run_id)
    assert await recover(ws, model) == {run_id: "resumed"}
    r = await ws["row"](run_id)
    assert (r["status"], r["output"]) == ("completed", "Marked."), r["error"]
    assert await scratch() == ONCE, "changed once"
    assert await marks() == [("UPDATE", 2)]
    assert [s for t, c, k, s in await ws["log"](run_id)] == ["done"]


@needs_db
async def test_a_change_made_before_its_connection_marked_changes_is_never_repeated(ws, ledger, scratch, marks):
    model = mark_model()
    run_id = await held_mark(ws, ledger, model)
    with pytest.raises(Crash):
        await resume_after_approvals(ws["deps"](model, fault=crash_at("after_execute")), run_id, ws["user"])
    assert await scratch() == ONCE
    await mark_changes(ws, ledger)  # an admin turns marking on while the change's outcome is unknown

    await stale(ws, run_id)
    await recover(ws, model, **CHECKS)
    assert (await ws["row"](run_id))["status"] == "awaiting_outcome_check"
    assert await scratch() == ONCE, "not repeated: its first attempt left no marker to find"


@needs_db
async def test_two_attempts_of_a_marked_change_at_once_make_it_once(ws, ledger, scratch, marks):
    from app.tools.actions_data import sql_execute

    await mark_changes(ws, ledger)
    [conn_id] = [s["connectionId"] for s in ledger["sources"]]
    [(name, config, secret)] = await ws["seed"].sql(
        "select name, config, secret_enc from connections where id = cast(:i as uuid)", i=conn_id
    )
    deps = ws["deps"](Model())

    def ctx() -> Any:
        from app.engine.context import ToolContext

        c = ToolContext(
            deps=deps,
            org_id=ws["ann"]["org"],
            user_id=ws["ann"]["id"],
            connections={
                conn_id: {"id": conn_id, "name": name, "kind": "postgres", "config": config, "secret_enc": secret}
            },
            skills=[],
        )
        c.extra["action_key"] = KEY
        return c

    outs = await asyncio.gather(*(sql_execute({"sql": MARK, "connection": name}, ctx()) for _ in range(3)))
    assert await scratch() == ONCE
    assert sorted(bool(o.get("alreadyMade")) for o in outs) == [False, True, True]


@needs_db
@pytest.mark.parametrize("error", ["UniqueViolationError", "DuplicateTableError", "DuplicateObjectError"])
async def test_losing_the_race_to_make_the_marker_table_is_no_failure(ws, ledger, scratch, marks, monkeypatch, error):
    """Postgres says it in three ways, by how far the other session has got."""
    import asyncpg

    from app.tools.actions_data import MARKS_TABLE

    real = asyncpg.Connection.execute

    async def beaten_to_it(self, query, *args, **kwargs):
        done = await real(self, query, *args, **kwargs)
        if query == MARKS_TABLE:
            raise getattr(asyncpg, error)("already exists")
        return done

    model = mark_model()
    run_id = await held_mark(ws, ledger, model)
    await mark_changes(ws, ledger)
    monkeypatch.setattr(asyncpg.Connection, "execute", beaten_to_it)
    await resume_after_approvals(ws["deps"](model), run_id, ws["user"])
    r = await ws["row"](run_id)
    assert (r["status"], r["output"]) == ("completed", "Marked."), r["error"]
    assert await scratch() == ONCE and await marks() == [("UPDATE", 2)]
