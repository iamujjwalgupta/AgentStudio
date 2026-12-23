# ruff: noqa: F811 - pytest fixtures imported from the action-log tests
"""The platform's governance holds the same on ADK as on classic (workstream B), on a real
database: the same scenario run on each runtime ends the same way, with the same steps, the
same audit entries and the same words. No control has a rule of ADK's own: each is classic's
code at the matching ADK hook (app/adk/governance.py)."""

from typing import Any

import pytest

from app.engine.orchestrator import start_run
from tests.conftest import needs_db
from tests.test_engine_action_log import NOTE, WRITER, Model, ws  # noqa: F401 - fixtures
from tests.test_figures import call, say

pytestmark = needs_db

ADK = {"adk_runtime_enabled": True}
RUNTIMES = ("classic", "adk")
EMAIL = {"to": "ap@x.test", "subject": "Hold", "body": "b"}


def on(runtime: str, spec: dict[str, Any]) -> dict[str, Any]:
    return {**spec, "runtime": "adk"} if runtime == "adk" else spec


async def run(ws: dict, runtime: str, spec: dict, model: Model, dry_run: bool = False, **opts: Any) -> str:
    s = on(runtime, spec)
    agent = await ws["seed"].agent(ws["ann"]["org"], s["name"], spec=s)
    return await start_run(
        ws["deps"](model, **ADK, **opts),
        org_id=ws["ann"]["org"],
        agent_id=agent,
        spec=s,
        version=1,
        input="Go.",
        user=ws["user"],
        dry_run=dry_run,
        wait_for_completion=True,
    )


async def both(ws: dict, spec: dict, model: Any, **kw: Any) -> dict[str, dict[str, Any]]:
    """The scenario on each runtime: how the run ended, its steps, its audit entries."""
    out = {}
    for rt in RUNTIMES:
        run_id = await run(ws, rt, spec, model(), **kw)
        audit = await ws["seed"].sql(
            """select action, detail from audit_events
                where entity_id = :r and action = 'Requested approval' order by id""",
            r=run_id,
        )
        out[rt] = {**await ws["row"](run_id), "steps": await ws["steps"](run_id), "audit": audit, "id": run_id}
    return out


def same(got: dict[str, dict[str, Any]], *keys: str) -> None:
    for k in keys:
        assert got["adk"][k] == got["classic"][k], k


# --- an action that does not exist --------------------------------------------------------------


async def test_a_made_up_action_is_answered_with_the_real_list_and_the_run_carries_on(ws):
    fax, write, done = call(("send_fax", {"to": "x"})), call(("write_file", NOTE)), say("Wrote the note.")
    got = await both(ws, WRITER, lambda: Model(fax, write, done, done))
    same(got, "status", "steps", "error")
    assert got["adk"]["status"] == "completed", got["adk"]["error"]
    assert ("tool", "send_fax", "Asked for an action that does not exist", "error") in got["adk"]["steps"]


async def test_the_third_made_up_action_ends_the_run(ws):
    fax = call(("send_fax", {"to": "x"}))
    got = await both(ws, WRITER, lambda: Model(fax, fax, fax, say("Done.")))
    same(got, "status", "steps", "error")
    assert got["adk"]["status"] == "failed"
    assert got["adk"]["error"].startswith("The model kept asking for an action that does not exist (send_fax)")


# --- approval gates and the risk floor ----------------------------------------------------------


async def test_a_risky_action_the_spec_lets_run_on_its_own_still_waits_for_a_person(ws):
    spec = {**WRITER, "tools": [{"id": "send_email", "gate": "auto"}]}
    got = await both(ws, spec, lambda: Model(call(("send_email", EMAIL)), say("Sent.")))
    same(got, "status", "steps", "audit")
    assert got["adk"]["status"] == "awaiting_approval"
    assert got["adk"]["audit"] == [("Requested approval", {"tool": "send_email", "enforcedByFloor": True})]


async def test_a_rehearsal_carries_out_no_gated_action(ws):
    spec = {**WRITER, "tools": [{"id": "send_email", "gate": "approval"}]}
    got = await both(ws, spec, lambda: Model(call(("send_email", EMAIL)), say("Sent."), say("Sent.")), dry_run=True)
    same(got, "status", "steps", "audit")
    assert got["adk"]["status"] == "completed"
    assert ("tool", "send_email", "Send an email — not carried out (rehearsal)", "skipped") in got["adk"]["steps"]
    assert got["adk"]["audit"] == []


# --- masking ------------------------------------------------------------------------------------


async def test_the_answer_is_masked_when_the_agent_masks_personal_data(ws):
    spec = {**WRITER, "guardrails": {"maxSteps": 10, "dlpEnabled": True, "redactEmails": True}}
    got = await both(ws, spec, lambda: Model(call(("write_file", NOTE)), *[say("Done. Ask jane.doe@example.com.")] * 2))
    same(got, "status", "output", "steps")
    assert "jane.doe@example.com" not in got["adk"]["output"]


# --- usage limits, before every model call ------------------------------------------------------


async def test_a_usage_limit_reached_mid_run_stops_it_before_the_next_call(ws):
    seed, org = ws["seed"], ws["ann"]["org"]
    try:
        got = {}
        for rt in RUNTIMES:
            # A limit the first call (15 tokens) crosses: the second is refused.
            await seed.sql("delete from usage_limits where org_id = cast(:o as uuid)", o=org)
            await seed.sql("delete from usage_events where org_id = cast(:o as uuid)", o=org)
            await seed.sql(
                """insert into usage_limits (org_id, scope, target, period, max_tokens)
                   values (cast(:o as uuid), 'provider', 'gemini', 'month', 12)""",
                o=org,
            )
            model = Model(call(("write_file", NOTE)), say("Wrote the note."))
            run_id = await run(ws, rt, WRITER, model)
            got[rt] = {**await ws["row"](run_id), "steps": await ws["steps"](run_id), "asked": len(model.sent)}
        same(got, "status", "error", "steps", "asked")
        assert got["adk"]["status"] == "failed" and got["adk"]["asked"] == 1
        assert "usage limit" in got["adk"]["error"]
    finally:
        await seed.sql("delete from usage_limits where org_id = cast(:o as uuid)", o=org)
        await seed.sql("delete from usage_alerts where org_id = cast(:o as uuid)", o=org)


# --- rate limits, before a run starts -----------------------------------------------------------


@pytest.mark.parametrize("runtime", RUNTIMES)
async def test_a_rate_limited_agent_refuses_the_run_over_its_limit(ws, runtime):
    from app.engine.orchestrator import RunRefused

    spec = {**WRITER, "name": f"Rate limited {runtime}", "guardrails": {"maxSteps": 10, "rateLimitRpm": 1}}
    s = on(runtime, spec)
    agent = await ws["seed"].agent(ws["ann"]["org"], s["name"], spec=s)

    async def start() -> str:
        return await start_run(
            ws["deps"](Model(call(("write_file", NOTE)), say("Wrote it."), say("Wrote it.")), **ADK),
            org_id=ws["ann"]["org"],
            agent_id=agent,
            spec=s,
            version=1,
            input="Go.",
            user=ws["user"],
            wait_for_completion=True,
        )

    assert (await ws["row"](await start()))["status"] == "completed"
    with pytest.raises(RunRefused, match=r"Rate limit exceeded for agent \(1 RPM\)"):
        await start()
