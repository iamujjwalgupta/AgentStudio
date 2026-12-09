"""PlatformTool: a granted action as an ADK tool.

The declaration is the platform's (definitions.json, via the registry); the call runs the
same action code as classic (`ToolDef.run`), with the run's ToolContext. The response ADK
keeps is the action's whole output ({"result": ...}) or its error ({"error": ...}), plus
what the projector needs to record the step ("_step"). The model never reads "_step", and
reads the output trimmed and masked as in classic (PlatformLlm, tool_result_content).

Classic's handling is kept: an action that fails is answered with its error; the same
failing call a second time is told to change course; a fourth time ends the run.
Approval gates are Spike 2 (docs/adr/phase-0-plan.md): a gated action is refused here.
"""

import time
from copy import deepcopy
from typing import Any

from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext as AdkToolContext
from google.genai import types

from app.adk import project
from app.adk.state import AdkRun, RunStopped
from app.engine.context import message_of
from app.export.js import slice16, stringify
from app.tools.registry import ToolDef


class PlatformTool(BaseTool):
    def __init__(self, d: ToolDef, run: AdkRun, gated: bool = False):
        super().__init__(name=d.id, description=d.description)
        self._d = d
        self._run = run
        self._gated = gated

    def _get_declaration(self) -> types.FunctionDeclaration:
        return types.FunctionDeclaration(
            name=self._d.id, description=self._d.description, parameters_json_schema=self._d.schema
        )

    async def run_async(self, *, args: dict[str, Any], tool_context: AdkToolContext) -> Any:
        r, d = self._run, self._d
        async with r.tool_lock:
            if self._gated:
                raise RunStopped(f"{d.label} needs approval, which ADK runs do not support yet (Phase 0, Spike 2).")
            t0 = time.monotonic()
            asked = deepcopy(args)
            try:
                out = await d.run(args, r.ctx)
                response: dict[str, Any] = {"result": out}
                status = "ok"
                failed = ""
            except Exception as e:  # noqa: BLE001 - the model is told, and can recover
                failed = message_of(e)
                signature = f"{d.id}\u0000{stringify(args)}\u0000{failed}"
                r.same_failures = r.same_failures + 1 if signature == r.last_failure else 1
                r.last_failure = signature
                told = (
                    f"{failed}\n\nThis is exactly the call that already failed {r.same_failures} times. Do not send "
                    "it again: write it differently (simplify it, or split the work into smaller saved steps), or move "
                    "on without it."
                    if r.same_failures >= 2
                    else failed
                )
                response = {"error": told, "_message": failed}
                status = "error"
            response["_step"] = {"title": d.label, "ms": int((time.monotonic() - t0) * 1000), "status": status}
            # Some actions fill in their own arguments (present_result adds each figure's value
            # and each table's rows). Classic records the arguments as they are afterwards; ADK's
            # event keeps them as the model sent them. The step's own copy goes with the response,
            # so the events alone give the same step (G3).
            if args != asked:
                response["_step"]["input"] = deepcopy(args)
            await project.write(r.deps, r.run_id, project.tool_row(d.id, args, response))
            if status == "error" and r.same_failures >= 4:
                raise RunStopped(
                    f"The model kept sending the same failing request to {d.label} ({slice16(failed, 160)}), so the "
                    "run was stopped. Run it again; if it repeats, choose a stronger model for this agent."
                )
            return response
