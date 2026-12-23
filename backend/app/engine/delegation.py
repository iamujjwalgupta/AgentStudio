"""One agent handing work to another agent of the workspace, as a governed run of its own.

The other agent runs as a child run (runs.parent_run_id): its own published version, tools,
gates, step limit, usage limits, action log and audit trail. What is seen to here is what holds
between the two:

- **Once.** The call that started a child is its key (runs.parent_action_key). A call repeated
  after its worker stopped finds the child it started and carries that one on.
- **Waiting.** A child that has not ended (it is held for a person, or another worker is on it)
  has no answer yet. A parent that can wait is told so (WaitingOnChild) and pauses; when the
  child ends, the parent is carried on (carry_on_parent) and the same call finds its answer.
- **Bounds.** Never an agent that is already at work further up, never more than MAX_DEPTH
  levels, and never more runs, or more money, under one first run than the installation allows
  (DELEGATION_MAX_RUNS, DELEGATION_MAX_USD).

Used on ADK, by invoke_agent and by teams (app/adk/teams.py). Classic keeps its own way of working:
its invoke_agent answers "awaiting approval" rather than wait, and its teams (swarm.py) take only
the bounds on depth, runs and money from here.
"""

import logging
from typing import Any

from app.engine.actions import NotYet
from app.engine.context import Deps
from app.export.js import text

log = logging.getLogger(__name__)

#: An agent, the one it asks, and the one that one asks.
MAX_DEPTH = 3
TOO_DEEP = (
    "Maximum delegation depth of 3 levels exceeded (Parent -> Child -> Grandchild). Halting to prevent "
    "runaway recursion."
)
#: A team member typed in as an address: it was never approved by anyone, and its calls are neither
#: held for a person nor logged as actions. Teams on ADK take only outside agents from Connections.
ADDRESS_ONLY = (
    "{name} is reached by an address typed into the team, which teams on ADK do not use. Add it under Connections as "
    "an outside agent, then choose it in the team."
)
#: And the other way round: classic has no gate to hold a member's call at.
ON_ADK_ONLY = "{name} is an outside agent from Connections, which a team can use only when it runs on ADK."
NO_TEXT = "Task completed with no output text."


class WaitingOnChild(NotYet):
    """The child has not ended (it waits for a person, or another worker is on it), so its answer
    is not known yet and the parent waits too."""

    def __init__(self, child_id: str, agent: str) -> None:
        super().__init__(f"{agent} has not finished.")
        self.child_id = child_id
        self.agent = agent


class Refused(RuntimeError):
    """A delegation that may not be made: the agent that asked is told why."""


async def ancestors(deps: Deps, run_id: str) -> list[dict[str, Any]]:
    """The run and those above it, nearest first."""
    return await deps.q(
        """with recursive up as (
             select id, parent_run_id, agent_id, 0 as level from runs where id = cast(:r as uuid)
             union all
             select r.id, r.parent_run_id, r.agent_id, up.level + 1 from runs r join up on r.id = up.parent_run_id
              where up.level < 20)
           select id::text as id, agent_id::text as agent_id from up order by level""",
        r=run_id,
    )


async def _below(deps: Deps, root: str) -> dict[str, Any]:
    """How many runs were started under a first run, and what all of them have cost so far."""
    row = await deps.one(
        """with recursive tree as (
             select id, cost_usd, 0 as level from runs where id = cast(:r as uuid)
             union all
             select r.id, r.cost_usd, tree.level + 1 from runs r join tree on r.parent_run_id = tree.id
              where tree.level < 20)
           select count(*)::int - 1 as runs, coalesce(sum(cost_usd), 0)::float8 as usd from tree""",
        r=root,
    )
    return row or {"runs": 0, "usd": 0.0}


async def too_deep(deps: Deps, run_id: str) -> bool:
    """Whether a run started by this one would be the fourth level or deeper."""
    return len(await ancestors(deps, run_id)) > MAX_DEPTH


async def check(deps: Deps, run_id: str, target: dict[str, Any], *, repeats: bool = False) -> None:
    """Raises Refused when this run may not hand work to `target`. `repeats`: an agent already at
    work further up may be asked again (invoke_agent on classic, where depth alone bounds it)."""
    above = await ancestors(deps, run_id)
    if len(above) > MAX_DEPTH:
        raise Refused(TOO_DEEP)
    if not repeats and any(a["agent_id"] == target["id"] for a in above):
        raise Refused(
            f'"{target["name"]}" is already working on this further up, so it was not asked again: the two would '
            "hand the work back and forth."
        )
    if not above:
        return
    most_runs, most_usd = deps.settings.delegation_max_runs, deps.settings.delegation_max_usd
    spent = await _below(deps, above[-1]["id"])
    if most_runs and spent["runs"] >= most_runs:
        raise Refused(
            f"The work already started {spent['runs']} other runs, the most this installation allows, so "
            f'"{target["name"]}" was not asked.'
        )
    if most_usd and spent["usd"] >= most_usd:
        raise Refused(
            f"The work has already cost ${spent['usd']:.2f} across its agents, the most this installation allows "
            f'(${most_usd:.2f}), so "{target["name"]}" was not asked.'
        )


async def published(deps: Deps, org_id: str, agent_id: Any, name: str) -> tuple[dict[str, Any], dict[str, Any], int]:
    """An agent of this workspace, its published spec and that version. Only what was published is
    ever run for another agent: a draft has been through none of the checks."""
    row = await deps.one(
        """select a.id::text as id, a.name, a.status, a.published_ver, v.spec from agents a
             left join agent_versions v on v.agent_id = a.id and v.version = a.published_ver
            where a.id::text = :a and a.org_id = cast(:o as uuid)""",
        a=text(agent_id or "").lower(),
        o=org_id,
    )
    if row is None:
        raise Refused(f'"{name}" is not an agent of this workspace any more. Take it off the team, or add it again.')
    if row["status"] != "published" or not row["spec"]:
        raise Refused(f'"{row["name"]}" is not published, so no other agent can use it. Publish it first.')
    return row, row["spec"], row["published_ver"]


async def child_of(deps: Deps, org_id: str, key: str) -> dict[str, Any] | None:
    """The run a call started, if it started one."""
    return await deps.one(
        """select r.id::text as id, r.status, r.output, r.error, r.model, r.version, a.name as agent,
                  r.input_tokens + r.output_tokens as tokens,
                  (extract(epoch from coalesce(r.ended_at, now()) - r.started_at) * 1000)::int as ms
             from runs r join agents a on a.id = r.agent_id
            where r.org_id = cast(:o as uuid) and r.parent_action_key = :k""",
        o=org_id,
        k=key,
    )


async def delegate(
    deps: Deps,
    *,
    org_id: str,
    run_id: str,
    key: str,
    agent_id: Any,
    name: str,
    input: str,
    user: dict[str, Any],
    trigger: str,
    dry_run: bool = False,
) -> dict[str, Any]:
    """The child run of one call, ended: started now, or found and carried on. Raises
    WaitingOnChild while it has not ended, and Refused when it may not be started. The agent is
    looked up only to start one: a run that is under way goes on with the version it began with."""
    from app.engine.orchestrator import advance, start_run

    child = await child_of(deps, org_id, key)
    if child is None:
        target, spec, version = await published(deps, org_id, agent_id, name)
        await check(deps, run_id, target)
        await start_run(
            deps,
            org_id=org_id,
            agent_id=target["id"],
            spec=spec,
            version=version,
            input=input,
            user=user,
            trigger=trigger,
            dry_run=dry_run,
            parent_run_id=run_id,
            wait_for_completion=True,
            parent_action_key=key,
        )
    elif child["status"] == "running":
        # Nothing happens if a worker holds it: that one ends it, and the parent goes on then.
        await advance(deps, child["id"], user)
    child = await child_of(deps, org_id, key)
    assert child is not None
    if child["status"] in OPEN:
        raise WaitingOnChild(child["id"], child["agent"])
    return child


def answer(child: dict[str, Any]) -> str:
    """What an ended child made. Raises, in words for the agent that asked, when it made nothing."""
    if child["status"] == "completed":
        return child["output"] or NO_TEXT
    if child["status"] == "cancelled":
        raise RuntimeError(f'Delegated agent "{child["agent"]}" was cancelled before it finished.')
    raise RuntimeError(
        f'Delegated agent "{child["agent"]}" failed: {child["error"] or "Execution terminated unexpectedly"}'
    )


# ── the parent, once its child has ended ───────────────────────────────────────

#: A child that has not ended.
OPEN = ("running", "awaiting_approval", "awaiting_outcome_check")
#: A run (r) that waits for its children, and whether one of them has not ended.
WAITS = "jsonb_typeof(r.state -> 'waitingOn') = 'array'"
CHILD_OPEN = f"""exists (select 1 from runs c where c.parent_run_id = r.id
                       and c.status in ({", ".join(f"'{s}'" for s in OPEN)}))"""
#: A parent that waited only for its children, and need not any more: they have all ended, and
#: nobody has been asked anything about the parent itself.
READY = f"""r.status = 'awaiting_approval' and {WAITS} and not {CHILD_OPEN}
   and not exists (select 1 from approvals a where a.run_id = r.id and a.status = 'pending')"""


async def ready(deps: Deps, run_id: str) -> bool:
    return (
        await deps.one(f"select 1 as yes from runs r where r.id = cast(:r as uuid) and {READY}", r=run_id) is not None
    )


async def carry_on_parent(deps: Deps, child_id: str) -> None:
    """Called when a run has ended: a parent that was only waiting for it goes on, in the
    background. Exactly one caller gets it (resume_after_approvals takes the run), and recovery
    looks for any that was missed."""
    from app.engine.orchestrator import dispatch, resume_after_approvals

    row = await deps.one(
        f"""select r.id::text as id, r.started_by::text as started_by, u.name from runs c
              join runs r on r.id = c.parent_run_id left join users u on u.id = r.started_by
             where c.id = cast(:c as uuid) and {READY}""",
        c=child_id,
    )
    if row:
        user = {"id": row["started_by"] or "", "name": row["name"] or "agent"}
        dispatch(resume_after_approvals(deps, row["id"], user), row["id"])
