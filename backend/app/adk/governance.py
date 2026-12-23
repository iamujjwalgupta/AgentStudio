"""The platform's governance on ADK: classic's own controls, each enforced at the matching ADK
hook, with no rule of ADK's own.

    control                           where, on ADK                 the shared code
    approval gates, the risk floor    PlatformTool._gate            run_input.effective_gate, raised_by_floor
    nobody asked to approve a refusal PlatformTool._gate            ToolDef.check
    rehearsals carry out no action    PlatformTool._gate            (classic's rule and words)
    personal-data masking             actions.told_of, finish       orchestrator.told_of, apply_dlp, finish
    usage limits, before every call   PlatformLlm                   metering.assert_within_limits
    rate limits, before a run starts  start_run                     guardrails.check_rate_limit
    token and cost metering           PlatformLlm                   metering.record_usage (charge_run)
    the step budget                   PlatformLlm                   orchestrator.budget_warning, BUDGET_SPENT
    a failing call repeated           PlatformTool.run_async        (classic's counts and words)
    an action that does not exist     GovernancePlugin (here)       (classic's counts and words)
    the lease, cancelling             every step boundary           orchestrator._hold, _heartbeat
    workspace permissions             the API, before any run       (the same routes for both runtimes)

ADK answers a call to a tool that does not exist itself, and would let the model call made-up
tools until the step budget ran out. Classic records the call as a step, tells the model the
real list, and ends the run at the third: this plugin does the same.
"""

from typing import Any

from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext

from app.adk import project
from app.adk.state import AdkRun
from app.adk.tools import PlatformTool
from app.export.js import text

#: The third made-up action ends the run, as in classic.
UNKNOWN_CALLS_LIMIT = 3


class GovernancePlugin(BasePlugin):
    def __init__(self, run: AdkRun, tool_names: list[str]) -> None:
        super().__init__(name="platform_governance")
        self._run = run
        self._names = tool_names

    async def on_tool_error_callback(
        self, *, tool: BaseTool, tool_args: dict[str, Any], tool_context: ToolContext, error: Exception
    ) -> dict[str, Any] | None:
        if isinstance(tool, PlatformTool):
            return None  # one of the run's actions: its own handling stands (PlatformTool)
        r, name = self._run, text(tool.name)
        r.unknown_calls += 1
        await project.write(
            r.deps,
            r.run_id,
            {
                "kind": "tool",
                "tool": name,
                "title": "Asked for an action that does not exist",
                "input": tool_args,
                "output": {"error": f"No action called {name}"},
                "status": "error",
            },
        )
        if r.unknown_calls >= UNKNOWN_CALLS_LIMIT:
            # Stopped at the next step boundary (AdkRun.hold), before any other call or model
            # call: ADK would report an error raised here as its plugin's, not in these words.
            r.stopping = (
                f"The model kept asking for an action that does not exist ({name}), so the run was stopped. "
                "Run it again; if it repeats, choose a stronger model for this agent."
            )
            return {"error": r.stopping}
        return {
            "error": f"There is no action called {name}. Use only these: {', '.join(self._names)}. Each takes all "
            "of its arguments in one call — present_result takes the title, kpis, charts, tables, findings and "
            "actions together."
        }
