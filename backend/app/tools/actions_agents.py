"""invoke_agent: one agent hands a piece of its work to another published agent of
the workspace, as src/lib/tools.ts carries it out. The other agent runs as a child
run, to completion (or to a held action), and its answer comes back."""

from typing import Any

from app.engine.context import ToolContext
from app.export.js import text, trim
from app.tools.registry import action


@action("invoke_agent")
async def invoke_agent(input: dict[str, Any], ctx: ToolContext) -> Any:
    from app.engine import delegation
    from app.engine.orchestrator import advance, start_run
    from app.engine.swarm import _published_spec

    agent = input.get("agent")
    if not isinstance(agent, str) or not trim(agent):
        raise RuntimeError("Specify the name of the agent to invoke.")
    deps = ctx.deps

    target = await deps.one(
        """select id::text as id, name, status, published_ver, draft_spec from agents
            where org_id = cast(:o as uuid) and (lower(name) = lower(:a) or id::text = :a) limit 1""",
        o=ctx.org_id,
        a=trim(agent),
    )
    if not target:
        available = await deps.q(
            """select name from agents where org_id = cast(:o as uuid) and status = 'published'
                order by name limit 10""",
            o=ctx.org_id,
        )
        listed = f" Available published agents: {', '.join(a['name'] for a in available)}." if available else ""
        raise RuntimeError(f'Agent "{agent}" was not found in this workspace.{listed}')

    # No agent hands work to itself.
    if ctx.agent_id and ctx.agent_id == target["id"]:
        raise RuntimeError(f'Self-delegation blocked: agent "{target["name"]}" cannot delegate to itself.')

    delegating = {"id": ctx.user_id, "name": "Delegating Agent"}
    if ctx.extra.get("waits_for_runs") and ctx.run_id:
        # On ADK: the call waits until the other agent has ended, whoever that one waits for.
        done = await delegation.delegate(
            deps,
            org_id=ctx.org_id,
            run_id=ctx.run_id,
            key=ctx.extra["action_key"],
            agent_id=target["id"],
            name=target["name"],
            input=text(input.get("input") or "Perform delegated task."),
            user=delegating,
            trigger=f"delegation:{ctx.agent_id or 'parent'}",
            dry_run=bool(ctx.extra.get("dry_run")),
        )
        return {
            "status": "completed",
            "agent": done["agent"],
            "version": done["version"],
            "childRunId": done["id"],
            "deliverable": delegation.answer(done),
        }

    spec, ver = await _published_spec(deps, target)
    # Under the action log (ACTION_LOG_ENABLED) the call carries its key: a call repeated
    # after the run stopped finds the child run it already started instead of starting
    # another, and carries that one on if it stopped too (once its lease has run out).
    key = ctx.extra.get("action_key")
    started = (
        await deps.one(
            "select id::text as id from runs where org_id = cast(:o as uuid) and parent_action_key = :k",
            o=ctx.org_id,
            k=key,
        )
        if key
        else None
    )
    if started:
        child_id = started["id"]
        await advance(deps, child_id, delegating)
        # Still running: another worker holds it (its lease has not run out), or it was put down
        # itself. Its answer is not known yet, so this call is not answered either: the parent
        # is put down too and carried on later (app/engine/recovery.py), never told "running".
        now = await deps.one("select status from runs where id = cast(:r as uuid)", r=child_id)
        if now and now["status"] == "running":
            from app.engine.actions import NotYet

            raise NotYet(f"The delegated run {child_id} is still being worked on.")
    else:
        # At most three levels, and no more runs or money than one piece of work may take.
        if ctx.run_id:
            await delegation.check(deps, ctx.run_id, target, repeats=True)
        child_id = await start_run(
            deps,
            org_id=ctx.org_id,
            agent_id=target["id"],
            spec=spec,
            version=ver or None,
            input=text(input.get("input") or "Perform delegated task."),
            user=delegating,
            trigger=f"delegation:{ctx.agent_id or 'parent'}",
            parent_run_id=ctx.run_id,
            wait_for_completion=True,
            parent_action_key=key or None,
        )
    child = await deps.one("select status, output, error from runs where id = cast(:r as uuid)", r=child_id)
    assert child is not None
    if child["status"] == "completed":
        return {
            "status": "completed",
            "agent": target["name"],
            "version": ver,
            "childRunId": child_id,
            "deliverable": child["output"] or "Task completed with no output text.",
        }
    if child["status"] == "awaiting_approval":
        return {
            "status": "awaiting_approval",
            "agent": target["name"],
            "version": ver,
            "childRunId": child_id,
            "note": f'The delegated agent "{target["name"]}" requested a gated action that requires human review. It '
            "is waiting in the workspace Approvals queue.",
        }
    if child["status"] == "cancelled":
        raise RuntimeError(f'Delegated agent "{target["name"]}" was cancelled before it finished.')
    if child["status"] == "failed":
        raise RuntimeError(
            f'Delegated agent "{target["name"]}" failed: {child["error"] or "Execution terminated unexpectedly"}'
        )
    return {
        "status": child["status"],
        "agent": target["name"],
        "version": ver,
        "childRunId": child_id,
        "output": child["output"] or f"Delegated run status: {child['status']}",
    }
