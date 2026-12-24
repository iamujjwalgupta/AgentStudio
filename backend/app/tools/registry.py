"""The actions an agent can take: what the model is told about each (word for word
the Next.js app's, from definitions.json), its risk and gate, and the code that
carries it out. A port of the registry in src/lib/tools.ts (TOOLS, toolById,
modelTools).

Each action's code lives beside the others of its kind (app/tools/actions_*.py) and
registers itself here with @action("id").
"""

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.engine.context import ToolContext
from app.evals import session as evals
from app.observability import otel
from app.tools import scope
from app.tools.catalog import TOOLS
from app.tools.classes import class_of

Runner = Callable[[dict[str, Any], ToolContext], Awaitable[Any]]

_DEFS: dict[str, dict[str, Any]] = {
    d["id"]: d for d in json.loads((Path(__file__).parent / "definitions.json").read_text(encoding="utf-8"))
}
_RUNNERS: dict[str, Runner] = {}
_PREFLIGHTS: dict[str, Runner] = {}


@dataclass(frozen=True)
class ToolDef:
    id: str
    label: str
    description: str
    risk: str
    implicit: bool
    needs: str | None
    schema: dict[str, Any]
    # For a tool that is not the platform's own (an MCP tool): the code that carries it out, and
    # the checks before a person is asked. Found by id for the platform's.
    runner: Runner | None = None
    preflight: Runner | None = None

    async def run(self, input: Any, ctx: ToolContext) -> Any:
        """Carries the action out. Both runtimes do it here, so it is traced here."""
        about = {
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.tool.name": self.id,
            "agent_studio.tool.risk": self.risk,
            "agent_studio.tool.idempotency_key": ctx.extra.get("action_key"),
        }
        with otel.span(f"execute_tool {self.id}", about):
            return await self._run(input, ctx)

    async def _run(self, input: Any, ctx: ToolContext) -> Any:
        _load()
        runner = self.runner or _RUNNERS.get(self.id)
        if runner is None:
            raise RuntimeError(f"The action {self.id} is not available in this version of Agent Studio.")
        args = input if isinstance(input, dict) else {}
        evaluation = evals.current()
        if evaluation is not None:
            # An evaluation changes nothing outside, and reads through its recording.
            evals.refuse_external(self.id)
            if class_of(self.id).effect == "none":
                return await evaluation.read(self.id, args, lambda: runner(args, ctx))
        return await runner(args, ctx)

    async def check(self, input: Any, ctx: ToolContext) -> Any:
        """Raises if the action could not be carried out as asked. Run before a held action
        is put to a person, so nobody approves what the platform would refuse. Returns
        what the action would do, where it can say (a database change's impact), or None.
        Never in an evaluation: a check may try the change out (sql_execute, rolled back)."""
        evals.refuse_external(self.id)
        _load()
        pre = self.preflight or _PREFLIGHTS.get(self.id)
        if pre is None:
            return None
        return await pre(input if isinstance(input, dict) else {}, ctx)


def action(tool_id: str) -> Callable[[Runner], Runner]:
    """Registers the code that carries out an action."""

    def register(fn: Runner) -> Runner:
        assert tool_id in TOOLS, tool_id
        _RUNNERS[tool_id] = fn
        return fn

    return register


def preflight(tool_id: str) -> Callable[[Runner], Runner]:
    """Registers the checks an action's request must pass before it is held for approval
    (the same checks the action makes when carried out)."""

    def register(fn: Runner) -> Runner:
        assert tool_id in TOOLS, tool_id
        _PREFLIGHTS[tool_id] = fn
        return fn

    return register


_loaded = False


def _load() -> None:
    """Imports the action modules, which register themselves."""
    global _loaded
    if _loaded:
        return
    _loaded = True
    from app.tools import actions_agents, actions_basic, actions_data, actions_outbound  # noqa: F401


def tool_by_id(tool_id: Any) -> ToolDef | None:
    """One of the platform's tools, or an MCP tool the run now being driven was given."""
    t = TOOLS.get(tool_id) if isinstance(tool_id, str) else None
    if t is None:
        mine = scope.current()
        own: ToolDef | None = mine.defs.get(tool_id) if mine and isinstance(tool_id, str) else None
        return own
    d = _DEFS[t.id]
    return ToolDef(t.id, t.label, d["description"], t.risk, t.implicit, t.needs, d["schema"])


def runnable_ids() -> set[str]:
    _load()
    return set(_RUNNERS)


def model_tools(granted: list[Any], also: list[str] | None = None) -> list[dict[str, Any]]:
    """The definitions ({name, description, input_schema}) for the tools an agent was
    granted, plus `also`: implicit tools the runtime adds (a spec can never grant one)."""
    extra = also or []
    ids: list[str] = []
    for g in [*granted, *extra]:
        tid = g.get("id") if isinstance(g, dict) else g
        d = tool_by_id(tid)
        if d is None or not isinstance(tid, str) or tid in ids:
            continue
        if d.implicit and tid not in extra:
            continue
        ids.append(tid)
    out = []
    for tid in ids:
        d = tool_by_id(tid)
        assert d is not None
        out.append({"name": d.id, "description": d.description, "input_schema": d.schema})
    return out
