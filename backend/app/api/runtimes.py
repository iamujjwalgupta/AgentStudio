"""Which runtime the workspace's agents run on, moving them to ADK, and moving them back
(app/repositories/runtime_move.py). For those who may publish: moving an agent publishes it."""

from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from app.api.agent_edit import _plain
from app.api.deps import CurrentUser, Session
from app.engine.context import Deps
from app.engine.runtime_choice import ADK, ADK_NOT_HERE, starting_runtime
from app.repositories import runtime_move

router = APIRouter(tags=["agent builder"])

ONLY_PUBLISHERS = "Only the workspace owner and admins can see or change where agents run."


class Move(BaseModel):
    model_config = ConfigDict(extra="forbid")
    agents: Annotated[list[UUID], Field(min_length=1, max_length=100)]
    to: Literal["adk", "classic"]


@router.get("/workspace/runtimes", operation_id="agentRuntimes")
async def get_runtimes(request: Request, user: CurrentUser, session: Session) -> dict[str, Any]:
    if not user.can_publish:
        raise HTTPException(status_code=403, detail=ONLY_PUBLISHERS)
    deps = Deps.of(request.app)
    enabled = deps.settings.adk_runtime_enabled
    agents = await runtime_move.overview(session, user.org_id, deps.keys, adk_enabled=enabled)
    # Reading the workspace's model key can record its first one, as on the New agent page.
    await session.commit()
    return {"adkEnabled": enabled, "newAgents": starting_runtime(deps.settings), "agents": _plain(agents)}


@router.post("/workspace/runtimes", operation_id="moveAgents")
async def move_agents(body: Move, request: Request, user: CurrentUser, session: Session) -> dict[str, Any]:
    """Each agent is moved on its own: one that cannot be moved keeps none of the others back."""
    if not user.can_publish:
        raise HTTPException(status_code=403, detail=ONLY_PUBLISHERS)
    deps = Deps.of(request.app)
    enabled = deps.settings.adk_runtime_enabled
    if body.to == ADK and not enabled:
        raise HTTPException(status_code=400, detail=ADK_NOT_HERE)
    who = {"id": user.id, "name": user.name}
    results = []
    for agent_id in dict.fromkeys(str(a) for a in body.agents):
        done = await runtime_move.move(session, user.org_id, who, agent_id, body.to, deps.keys, adk_enabled=enabled)
        await session.commit()
        results.append(
            {
                "id": done.id,
                "name": done.name,
                "moved": done.moved,
                "version": done.version,
                "problems": done.problems,
            }
        )
    return {"results": results}
