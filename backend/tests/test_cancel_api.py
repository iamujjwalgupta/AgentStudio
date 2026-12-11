# ruff: noqa: F811 - pytest fixtures imported from other test modules
"""POST /api/runs/{id}/cancel (ADR-005 §2.7): who may cancel, what a cancelled run looks like
on its page and in Approvals, and the runs it started cancelled with it."""

import pytest

from app.api.runs import CANNOT_CANCEL, ENDED
from tests.conftest import needs_db
from tests.test_approvals import paused, ws  # noqa: F401 - fixtures

pytestmark = needs_db


async def run_row(seed, run_id: str) -> tuple:
    [row] = await seed.sql(
        "select status, error, cancel_requested_at is not null from runs where id = cast(:r as uuid)", r=run_id
    )
    return tuple(row)


async def test_the_starter_cancels_a_paused_run_and_its_approval_is_withdrawn(ws, paused, seed):
    approval, run = paused  # Bob started it; it holds an email for approval
    async with ws["as"](ws["bob"]) as c:
        r = await c.post(f"/api/runs/{run}/cancel")
        assert r.status_code == 200, r.text
        assert r.json() == {"status": "cancelled"}
        body = (await c.get(f"/api/runs/{run}")).json()
        listed = (await c.get("/api/runs/list?summary=1")).json()

    assert (body["run"]["status"], body["run"]["error"]) == (
        "cancelled",
        "Cancelled. Anything the run had already carried out was not undone.",
    )
    assert body["run"]["cancel_requested_at"]
    [held] = body["approvals"]
    assert (held["status"], held["comment"], held["decided_by"]) == ("rejected", "cancelled", None)
    titles = [(s["title"], s["status"]) for s in body["steps"]]
    assert ("Send an email — waiting for approval", "rejected") in titles, "nobody is left waiting on it"
    assert titles[-2:] == [("Cancel requested by Bob", "rejected"), ("Run cancelled", "ok")]
    assert listed["summary"]["cancelled"] == 1

    trail = [a for (a,) in await seed.sql("select action from audit_events where entity_id = :r order by at", r=run)]
    assert "Run cancelled" in trail and trail[-1] == "Cancelled run"

    # Withdrawn: it can no longer be decided, and the run does not carry on.
    async with ws["as"](ws["ava"]) as c:
        r = await c.post(f"/api/approvals/{approval}", json={"decision": "approved"})
        assert r.status_code == 409
        again = await c.post(f"/api/runs/{run}/cancel")
    assert again.status_code == 409 and again.json() == {"error": ENDED, "status": "cancelled"}
    assert (await run_row(seed, run))[0] == "cancelled"


@pytest.mark.parametrize(("who", "allowed"), [("bob", False), ("ava", True), ("ann", True)])
async def test_who_may_cancel_someone_elses_run(ws, seed, who, allowed):
    # Started by someone else in the workspace (Ann's colleague): Bob builds, Ava approves, Ann owns.
    other = await seed.person("Cy")
    await seed.join(other["id"], ws["ann"]["org"], "builder")
    _, run = await ws["held"](started_by=other["id"])
    async with ws["as"](ws[who]) as c:
        r = await c.post(f"/api/runs/{run}/cancel")
    if allowed:
        assert r.status_code == 200 and r.json() == {"status": "cancelled"}
    else:
        assert r.status_code == 403 and r.json() == {"error": CANNOT_CANCEL}
        assert (await run_row(seed, run))[0] == "awaiting_approval"
        [(n,)] = await seed.sql(
            "select count(*) from audit_events where entity_id = :r and action = 'Run cancel refused'", r=run
        )
        assert n == 1


async def test_unknown_and_other_workspaces_runs_are_not_found(ws, seed):
    stranger = await seed.person("Zed")
    _, theirs = await ws["held"](org=stranger["org"], started_by=stranger["id"])
    async with ws["as"](ws["ann"]) as c:
        assert (await c.post(f"/api/runs/{theirs}/cancel")).status_code == 404
        assert (await c.post("/api/runs/not-a-run/cancel")).status_code == 404
        assert (await c.post("/api/runs/00000000-0000-0000-0000-000000000000/cancel")).status_code == 404
    assert (await run_row(seed, theirs))[0] == "awaiting_approval"


async def test_a_finished_run_cannot_be_cancelled(ws, seed):
    _, run = await ws["held"](started_by=ws["ann"]["id"])
    await seed.sql("update runs set status = 'completed', ended_at = now() where id = cast(:r as uuid)", r=run)
    async with ws["as"](ws["ann"]) as c:
        r = await c.post(f"/api/runs/{run}/cancel")
    assert r.status_code == 409 and r.json() == {"error": ENDED, "status": "completed"}
    assert await run_row(seed, run) == ("completed", None, False)


async def test_the_runs_a_run_started_are_cancelled_with_it(ws, seed):
    _, parent = await ws["held"](started_by=ws["ann"]["id"])
    child_approval, child = await ws["held"](started_by=ws["ann"]["id"], parent=parent)
    async with ws["as"](ws["ann"]) as c:
        assert (await c.post(f"/api/runs/{parent}/cancel")).json() == {"status": "cancelled"}
    assert (await run_row(seed, child))[0] == "cancelled"
    [(status, comment)] = await seed.sql(
        "select status, comment from approvals where id = cast(:a as uuid)", a=child_approval
    )
    assert (status, comment) == ("rejected", "cancelled")
