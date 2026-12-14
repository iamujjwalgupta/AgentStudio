"""The Runs list on a real database: filters, paging, the stuck flag and the summary,
as the Next.js app's src/lib/run-list.ts."""

import contextlib

import pytest

from tests.conftest import PASSWORD, needs_db

pytestmark = needs_db


@pytest.fixture
async def ws(api, seed):
    ann = await seed.person("Ann", owns="Acme Finance")
    other = await seed.person("Zed", owns="Elsewhere")
    matcher = await seed.agent(ann["org"], "Invoice matcher")
    closer = await seed.agent(ann["org"], "Close checker")

    async def run(agent, *, status="completed", trigger="manual", minutes_ago=10, took=None, input_text="Check it",
                  cost=0.0, tokens=(0, 0, 0, 0), dry_run=False, parent=None, started_by=None, org=None):  # fmt: skip
        rows = await seed.sql(
            "insert into runs (org_id, agent_id, spec, status, trigger, input, started_at, ended_at, cost_usd,"
            " input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, dry_run, parent_run_id, started_by,"
            " version)"
            " values (cast(:o as uuid), cast(:a as uuid), '{}', :s, :t, :i, now() - make_interval(mins => :m),"
            " case when cast(:took as int) is null then null"
            "      else now() - make_interval(mins => :m) + make_interval(secs => cast(:took as int)) end,"
            " :c, :t1, :t2, :t3, :t4, :d, cast(:p as uuid), cast(:u as uuid), 3) returning id::text",
            o=org or ann["org"], a=agent, s=status, t=trigger, i=input_text, m=minutes_ago, took=took, c=cost,
            t1=tokens[0], t2=tokens[1], t3=tokens[2], t4=tokens[3], d=dry_run, p=parent, u=started_by,
        )  # fmt: skip
        return rows[0][0]

    def as_ann(**settings):
        class _C:
            async def __aenter__(self):
                self.ctx = api(**settings)
                client = await self.ctx.__aenter__()
                assert (
                    await client.post("/api/auth/login", json={"email": ann["email"], "password": PASSWORD})
                ).status_code == 200
                return client

            async def __aexit__(self, *exc):
                await self.ctx.__aexit__(*exc)

        return _C()

    return {"ann": ann, "other": other, "matcher": matcher, "closer": closer, "run": run, "as": as_ann}


async def test_a_run_row_says_what_happened(ws, seed):
    ann = ws["ann"]
    rid = await ws["run"](ws["matcher"], took=90, cost=0.0123, tokens=(1000, 200, 30, 4), started_by=ann["id"],
                          input_text="x" * 300)  # fmt: skip
    await seed.sql(
        "insert into run_steps (run_id, idx, kind, title, status)"
        " values (cast(:r as uuid), 0, 'tool', 'A', 'ok'), (cast(:r as uuid), 1, 'tool', 'B', 'ok')",
        r=rid,
    )
    await seed.sql(
        "insert into approvals (run_id, org_id, tool, tool_use_id, payload, status)"
        " values (cast(:r as uuid), cast(:o as uuid), 'send_email', 't', '{}', 'pending')",
        r=rid,
        o=ann["org"],
    )
    async with ws["as"]() as client:
        body = (await client.get("/api/runs/list")).json()
    assert (body["total"], body["page"], body["pageSize"], body["summary"], body["timezone"]) == (1, 1, 25, None, "UTC")
    (r,) = body["runs"]
    assert (r["id"], r["status"], r["trigger"], r["trigger_kind"], r["agent_name"], r["version"]) == (
        rid, "completed", "manual", "manual", "Invoice matcher", 3
    )  # fmt: skip
    assert (r["started_by_name"], r["cost_usd"], r["tokens"], r["steps"], r["waiting"], r["stuck"]) == (
        "Ann", 0.0123, 1234, 2, 1, False
    )  # fmt: skip
    assert len(r["input"]) == 240 and r["dry_run"] is False and r["parent_run_id"] is None
    # Timestamps as JavaScript writes them.
    assert r["started_at"].endswith("Z") and len(r["started_at"]) == 24 and r["ended_at"].endswith("Z")


async def test_stuck_runs_are_told_apart_from_running_ones(ws):
    running = await ws["run"](ws["matcher"], status="running", minutes_ago=5)
    stuck = await ws["run"](ws["matcher"], status="running", minutes_ago=45)
    async with ws["as"]() as client:
        live = (await client.get("/api/runs/list?status=running")).json()["runs"]
        dead = (await client.get("/api/runs/list?status=stuck")).json()["runs"]
        summary = (await client.get("/api/runs/list?summary=1")).json()["summary"]
    assert [r["id"] for r in live] == [running] and live[0]["stuck"] is False
    assert [r["id"] for r in dead] == [stuck] and dead[0]["stuck"] is True
    assert (summary["running"], summary["stuck"]) == (1, 1)


@pytest.mark.parametrize(
    ("settings", "worker_looks_after_it"),
    [
        ({"recovery_enabled": True, "action_log_enabled": True}, True),
        ({"recovery_enabled": True, "action_log_enabled": False}, False),  # the worker never starts
        ({"recovery_enabled": False, "action_log_enabled": True}, False),
    ],
)
async def test_a_run_the_recovery_worker_looks_after_is_never_called_stuck(
    ws, seed, monkeypatch, settings, worker_looks_after_it
):
    # The worker itself stays off here: it would take these runs over. Only what the app says is checked.
    monkeypatch.setattr("app.main.recovery_running", lambda deps: contextlib.nullcontext())
    fresh = await ws["run"](ws["matcher"], status="running", minutes_ago=5)
    resumable = await ws["run"](ws["matcher"], status="running", minutes_ago=50)
    plain = await ws["run"](ws["matcher"], status="running", minutes_ago=45)  # started with the log off
    await seed.sql("update runs set resumable = true where id = cast(:r as uuid)", r=resumable)
    async with ws["as"](**settings) as client:
        live = [r["id"] for r in (await client.get("/api/runs/list?status=running")).json()["runs"]]
        dead = [r["id"] for r in (await client.get("/api/runs/list?status=stuck")).json()["runs"]]
        listed = {r["id"]: r["stuck"] for r in (await client.get("/api/runs/list")).json()["runs"]}
        summary = (await client.get("/api/runs/list?summary=1")).json()["summary"]
        one = {rid: (await client.get(f"/api/runs/{rid}")).json()["run"]["stuck"] for rid in (resumable, plain)}
    if worker_looks_after_it:
        # Carried on (or ended after too many interruptions) by the worker: never "will not resume".
        assert (live, dead) == ([fresh, resumable], [plain])
        assert listed == {fresh: False, resumable: False, plain: True}
        assert (summary["running"], summary["stuck"]) == (2, 1)
        assert one == {resumable: False, plain: True}
    else:
        assert (live, dead) == ([fresh], [plain, resumable])  # newest first
        assert listed == {fresh: False, resumable: True, plain: True}
        assert (summary["running"], summary["stuck"]) == (1, 2)
        assert one == {resumable: True, plain: True}


async def test_how_a_run_was_started(ws):
    w = ws["run"]
    ids = {
        "manual": await w(ws["matcher"], trigger="manual"),
        "schedule": await w(ws["matcher"], trigger="schedule"),
        "api": await w(ws["matcher"], trigger="api"),
        "rehearsal": await w(ws["matcher"], trigger="manual", dry_run=True),
        "test": await w(ws["matcher"], trigger="test"),
        "other": await w(ws["matcher"], trigger="cron-legacy"),
    }
    ids["team"] = await w(ws["closer"], trigger="manual", parent=ids["manual"])
    async with ws["as"]() as client:
        everything = (await client.get("/api/runs/list?days=0")).json()["runs"]
        kinds = {r["id"]: r["trigger_kind"] for r in everything}
        for kind, rid in ids.items():
            got = (await client.get(f"/api/runs/list?trigger={kind}")).json()["runs"]
            assert [r["id"] for r in got] == [rid], kind
    assert kinds == {rid: kind for kind, rid in ids.items()}


async def test_filters_search_period_and_paging(ws):
    w = ws["run"]
    old = await w(ws["matcher"], minutes_ago=60 * 24 * 40, input_text="Quarter close")
    week = await w(ws["closer"], minutes_ago=60 * 24 * 3, input_text="50% of invoices")
    today = await w(ws["matcher"], minutes_ago=30, input_text="a_b literal", status="failed")
    async with ws["as"]() as client:

        async def ids(qs):
            return [r["id"] for r in (await client.get(f"/api/runs/list?{qs}")).json()["runs"]]

        assert await ids("") == [today, week]  # 30 days by default, newest first
        assert await ids("days=0") == [today, week, old]
        assert await ids("days=1") == [today]
        assert await ids("days=abc") == [today, week]  # nonsense means the default
        assert await ids(f"agent={ws['closer']}&days=0") == [week]
        assert await ids("agent=not-a-uuid&days=0") == [today, week, old]  # ignored, as in Next.js
        assert await ids("q=close&days=0") == [week, old]  # agent name or task text
        assert await ids("q=50%25&days=0") == [week]  # % is a character, not a wildcard
        assert await ids("q=a_b&days=0") == [today]
        assert await ids("q=axb&days=0") == []
        assert await ids("status=failed") == [today]
        assert await ids("status=bogus") == []
        # Pages hold 5 to 100 runs: asking for 2 gives 5, so a second page is empty.
        page = (await client.get("/api/runs/list?days=0&pageSize=2&page=2")).json()
        assert (page["runs"], page["total"], page["pageSize"], page["page"]) == ([], 3, 5, 2)
        clamped = (await client.get("/api/runs/list?pageSize=1000&page=0")).json()
        assert (clamped["pageSize"], clamped["page"]) == (100, 1)


async def test_the_summary_ignores_the_status_filter(ws):
    w = ws["run"]
    await w(ws["matcher"], status="completed", took=60, cost=0.5)
    await w(ws["matcher"], status="failed", took=120, cost=0.25)
    await w(ws["closer"], status="awaiting_approval")
    await w(ws["closer"], status="rejected", took=30)
    await w(ws["matcher"], status="completed", minutes_ago=60 * 24 * 60)  # outside the period
    async with ws["as"]() as client:
        s = (await client.get("/api/runs/list?summary=1&status=failed")).json()["summary"]
    assert (s["total"], s["completed"], s["failed"], s["waiting"], s["rejected"]) == (4, 1, 1, 1, 1)
    assert s["cost"] == 0.75 and s["avg_seconds"] == 70
    # Every agent that has run, whatever the period, for the agent filter.
    assert s["agents"] == [
        {"id": ws["closer"], "name": "Close checker", "n": 2},
        {"id": ws["matcher"], "name": "Invoice matcher", "n": 3},
    ]


async def test_completed_runs_that_need_review_are_counted_and_listed_apart(ws, seed):
    w = ws["run"]
    ok = await w(ws["matcher"], status="completed", took=60, input_text="Agreed")
    flagged = await w(ws["matcher"], status="completed", took=60, input_text="Disagreed")
    unreviewed = await w(ws["closer"], status="completed", took=60, input_text="Before reviews")
    await seed.sql(
        "update runs set review = cast(:v as jsonb) where id = cast(:r as uuid)",
        r=ok, v='{"status": "passed", "issues": []}',
    )  # fmt: skip
    await seed.sql(
        "update runs set review = cast(:v as jsonb) where id = cast(:r as uuid)",
        r=flagged, v='{"status": "needs_review", "issues": [{"check": "copies", "message": "x"}]}',
    )  # fmt: skip
    async with ws["as"]() as client:
        body = (await client.get("/api/runs/list?summary=1")).json()
        review = (await client.get("/api/runs/list?status=needs_review")).json()
        succeeded = (await client.get("/api/runs/list?status=completed")).json()
    # Succeeded means completed and not marked for review; runs from before reviews count.
    assert (body["summary"]["completed"], body["summary"]["needs_review"]) == (2, 1)
    assert [r["id"] for r in review["runs"]] == [flagged]
    assert review["runs"][0]["review_status"] == "needs_review"
    assert sorted(r["id"] for r in succeeded["runs"]) == sorted([ok, unreviewed])


async def test_only_this_workspace(ws, seed):
    theirs = await seed.agent(ws["other"]["org"], "Not yours")
    await ws["run"](theirs, org=ws["other"]["org"])
    async with ws["as"]() as client:
        body = (await client.get("/api/runs/list?summary=1&days=0")).json()
    assert body["runs"] == [] and body["summary"]["agents"] == [] and body["summary"]["total"] == 0
