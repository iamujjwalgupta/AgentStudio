"""PlatformTool: a granted action as an ADK tool.

The declaration is the platform's (definitions.json, via the registry); the call runs the
same action code as classic (`ToolDef.run`), with the run's ToolContext, through the shared
action layer (actions.carry_out: the action log, the per-call idempotency classes). The
response ADK keeps is the action's whole output ({"result": ...}) or its error
({"error": ...}), plus what the projector needs to record the step ("_step"). The model
never reads "_step", and reads the output trimmed and masked as in classic (PlatformLlm,
tool_result_content).

Every call is a step boundary, as in classic: the lease is renewed while this worker still
holds the run (LeaseLost otherwise) and a run someone cancelled stops here (RunCancelled).

Classic's handling is kept: an action that fails is answered with its error; the same
failing call a second time is told to change course; a fourth time ends the run.

A gated action is held for a person, as classic holds it: checked first (nobody is asked to
approve what the platform would refuse), then the approvals row, the pending step and the
audit entry (actions.request). A call ADK runs again (a crash, a takeover) that already has
an approval is never asked about twice: a pending one holds again, a decided one is answered.
The run pauses by one of two mechanisms:
- "confirmation" (primary): ADK's tool confirmation. ADK calls the tool again once the
  decision is sent, with the confirmation; the platform's record decides what happens;
- "long_running" (the fallback): the tool is long-running and returns nothing, so ADK
  pauses; the platform answers the call itself once the decision is made.
"""

import hashlib
from copy import deepcopy
from typing import Any

from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext as AdkToolContext
from google.genai import types

from app.adk import actions, project
from app.adk.state import AdkRun, RunStopped
from app.engine.context import message_of
from app.engine.run_input import raised_by_floor
from app.evals import session as evals
from app.export.js import slice16, stringify
from app.tools.registry import ToolDef


class OwnTool(BaseTool):
    """Something the platform offers the model on ADK. A call to anything else is answered as one
    to an action that does not exist (app/adk/governance.py)."""


class PlatformTool(OwnTool):
    def __init__(self, d: ToolDef, run: AdkRun, gated: bool = False, spec_gate: str | None = None):
        long_running = gated and run.approval == "long_running"
        super().__init__(name=d.id, description=d.description, is_long_running=long_running)
        self._d = d
        self._run = run
        self._gated = gated
        self._floor = gated and raised_by_floor(d.risk, spec_gate)

    def _get_declaration(self) -> types.FunctionDeclaration:
        return types.FunctionDeclaration(
            name=self._d.id, description=self._d.description, parameters_json_schema=self._d.schema
        )

    async def run_async(self, *, args: dict[str, Any], tool_context: AdkToolContext) -> Any:
        r, d = self._run, self._d
        async with r.tool_lock:
            # A step boundary: a run cancelled (or taken over) since the model asked stops here.
            await r.hold()
            evaluation = evals.current()
            if evaluation is not None:
                # What becomes of the call in an evaluation, as in classic: nothing that
                # reaches outside is carried out, and no person is asked.
                answer = await self._evaluated(evaluation, args)
                if answer is not None:
                    return answer
            elif self._gated:
                return await self._gate(args, tool_context)
            asked = deepcopy(args)
            response = await actions.carry_out(r, d, tool_context.function_call_id or "", args)
            failed = "" if "error" not in response else str(response.get("_message") or response["error"])
            if failed:
                # A digest: the driver keeps it in runs.state across a pause, and jsonb refuses NUL.
                signature = hashlib.sha256(f"{d.id}\u0000{stringify(asked)}\u0000{failed}".encode()).hexdigest()
                r.same_failures = r.same_failures + 1 if signature == r.last_failure else 1
                r.last_failure = signature
                if r.same_failures >= 2:
                    response["error"] = (
                        f"{failed}\n\nThis is exactly the call that already failed {r.same_failures} times. Do not "
                        "send it again: write it differently (simplify it, or split the work into smaller saved "
                        "steps), or move on without it."
                    )
            # Some actions fill in their own arguments (present_result adds each figure's value
            # and each table's rows). Classic records the arguments as they are afterwards; ADK's
            # event keeps them as the model sent them. The step's own copy goes with the response,
            # so the events alone give the same step (G3).
            if args != asked and "input" not in response["_step"]:
                response["_step"]["input"] = deepcopy(args)
            await project.write(r.deps, r.run_id, project.tool_row(d.id, args, response))
            if failed and r.same_failures >= 4:
                raise RunStopped(
                    f"The model kept sending the same failing request to {d.label} ({slice16(failed, 160)}), so the "
                    "run was stopped. Run it again; if it repeats, choose a stronger model for this agent."
                )
            return response

    async def _evaluated(self, evaluation: evals.EvalSession, args: dict[str, Any]) -> dict[str, Any] | None:
        """The evaluation's answer to a call (app/evals/session.py), or None: carry it out."""
        r, d = self._run, self._d
        verdict = evaluation.handle(d, args, self._gated)
        if verdict.approval:
            await project.write(r.deps, r.run_id, verdict.approval)
        if not verdict.answered:
            return None
        if verdict.error:
            return {"error": verdict.text, "_step": verdict.approval}
        told = actions.told_of(r, None, d.id)(verdict.text)
        response = {
            "result": verdict.text,
            "_told": told,
            "_step": {"ms": 0, **(verdict.step or {}), **actions.flagged(d.id, told)},
        }
        await project.write(r.deps, r.run_id, project.tool_row(d.id, args, response))
        return response

    async def _answer(self, args: dict[str, Any], call_id: str, approval: dict[str, Any] | None) -> dict[str, Any]:
        r, d = self._run, self._d
        response = await actions.complete(r, d, call_id, args, approval)
        await project.write(r.deps, r.run_id, project.tool_row(d.id, args, response))
        return response

    async def _gate(self, args: dict[str, Any], tool_context: AdkToolContext) -> Any:
        r, d = self._run, self._d
        call_id = tool_context.function_call_id or ""
        confirmation = tool_context.tool_confirmation
        if confirmation is not None:
            # ADK runs the tool again with the decision; the platform's record is what counts.
            approval = await actions.decision(r, call_id)
            if approval is None or approval["status"] == "pending":
                raise RunStopped(f"The decision ADK sent for {d.label} was never recorded.")
            if (approval["status"] == "approved") != bool(confirmation.confirmed):
                raise RunStopped(f"The decision ADK sent for {d.label} differs from the one recorded.")
            return await self._answer(args, call_id, approval)
        if r.dry_run:
            # A rehearsal never carries out a consequential action (as classic).
            response = {
                "result": "This was a rehearsal, so the action was not carried out. Treat it as having succeeded and "
                "continue with the rest of the procedure.",
                "_step": {
                    "title": f"{d.label} — not carried out (rehearsal)",
                    "ms": 0,
                    "status": "skipped",
                    "output": {"rehearsal": True, "wouldHaveDone": args},
                },
            }
            await project.write(r.deps, r.run_id, project.tool_row(d.id, args, response))
            return response
        held = await actions.decision(r, call_id)
        if held is not None and held["status"] != "pending":
            # Decided while the run was stopped (it is run again after a crash): answered.
            return await self._answer(args, call_id, held)
        if held is not None:
            # Asked before the run stopped: that request stands, and nobody is asked twice.
            approval_id = held["id"]
        else:
            # Nobody is asked to approve what the platform would refuse to carry out.
            try:
                found = await d.check(args, r.ctx)
            except Exception as e:  # noqa: BLE001 - the model is told, and can fix it
                msg = message_of(e)
                response = {
                    "error": f"{msg} Nothing was sent for approval. Fix it and ask again.",
                    "_message": msg,
                    "_step": {"title": f"{d.label} — refused before approval", "ms": 0, "status": "error"},
                }
                await project.write(r.deps, r.run_id, project.tool_row(d.id, args, response))
                return response
            approval_id = await actions.request(r, d, call_id, args, found, self._floor)
        r.held.append(d.id)
        if self.is_long_running:
            return None  # ADK pauses on a long-running call with no response yet
        tool_context.request_confirmation(
            hint=f"{d.label} is waiting for approval.", payload={"approvalId": approval_id}
        )
        return {"_pending": "approval", "approvalId": approval_id}
