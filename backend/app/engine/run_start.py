"""Starting a run of an agent for a signed-in person: a port of src/lib/run-start.ts
(startAgentRun). The published version (or the draft when asked), its required
inputs checked, usage limits checked. The run form and the chat both start runs
through here, so they follow the same rules."""

import uuid
from dataclasses import dataclass
from typing import Any

from app.engine.context import Deps
from app.engine.orchestrator import start_run
from app.engine.run_input import compose_run_input, missing_required
from app.llm.metering import LimitError, assert_within_limits


@dataclass
class Refused:
    error: str
    status: int
    missing: list[str] | None = None

    def body(self) -> dict[str, Any]:
        return {"error": self.error, **({"missing": self.missing} if self.missing else {})}


def is_uuid(v: Any) -> bool:
    if not isinstance(v, str):
        return False
    try:
        uuid.UUID(v)
    except ValueError:
        return False
    return True


async def budget_check(deps: Deps, org_id: str, agent_id: str | None) -> str | None:
    """Whether a run may start: the Gemini key's limits and the agent's own (src/lib/spend.ts).
    The engine checks again before every model call, so a run that starts under a limit
    still stops at it. Returns why not, or None."""
    try:
        async with deps.session() as s:
            await assert_within_limits(s, deps.secret, org_id, "gemini", agent_id)
    except LimitError as e:
        return str(e) or "A usage limit stops this run."
    return None


async def start_agent_run(
    deps: Deps,
    user: dict[str, Any],
    *,
    agent_id: Any,
    input: Any = None,
    use_draft: Any = False,
    dry_run: Any = False,
    values: Any = None,
    chat_id: str | None = None,
    message: str | None = None,
    follow_up: bool = False,
) -> tuple[str, dict[str, Any]] | Refused:
    """`user` holds the person's id, name and the workspace they are in (org_id).
    Returns (run id, spec), or why the run cannot start."""
    org_id = user["org_id"]
    agent = (
        await deps.one(
            """select id::text as id, status, draft_spec, published_ver from agents
                where id = cast(:a as uuid) and org_id = cast(:o as uuid)""",
            a=agent_id,
            o=org_id,
        )
        if is_uuid(agent_id)
        else None
    )
    if not agent:
        return Refused("Agent not found", 404)
    if agent["status"] == "retired":
        return Refused("That agent is retired. Restore it before running it again.", 409)

    spec = agent["draft_spec"]
    version: int | None = None
    if not use_draft and agent["published_ver"]:
        v = await deps.one(
            "select spec, version from agent_versions where agent_id = cast(:a as uuid) and version = :v",
            a=agent["id"],
            v=agent["published_ver"],
        )
        if v:
            spec, version = v["spec"], v["version"]
    if not isinstance(spec, dict) or not isinstance(spec.get("steps"), list) or not spec["steps"]:
        return Refused("Add instructions before running this agent.", 400)

    supplied = values if isinstance(values, dict) else {}
    missing = missing_required(spec, supplied)
    if missing:
        return Refused(f"Fill in {', '.join(str(m) for m in missing)} before running this agent.", 400, missing)

    why = await budget_check(deps, org_id, agent["id"])
    if why:
        return Refused(why, 402)

    run_id = await start_run(
        deps,
        org_id=org_id,
        agent_id=agent["id"],
        spec=spec,
        version=version,
        input=compose_run_input(spec, supplied, input if isinstance(input, str) else ""),
        user={"id": user["id"], "name": user["name"]},
        dry_run=bool(dry_run),
        inputs=supplied,
        chat_id=chat_id,
        message=message,
        follow_up=follow_up,
    )
    return run_id, spec
