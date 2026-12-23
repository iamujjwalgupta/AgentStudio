"""A team of agents on ADK: the supervisor's run drives its teammates, each a governed run of its
own (app/engine/delegation.py), and carries on after a pause, a crash or a takeover.

The same three ways to work as on classic (app/engine/swarm.py), with its prompts and steps, on
ADK's own building blocks:

    sequential  a Workflow: START -> stage 1 -> stage 2 -> …
    parallel    a Workflow: START -> every specialist -> JoinNode -> the request -> an LlmAgent
                that writes one result
    router      an LlmAgent that decides whom to ask (ask_teammate), and an action for each
                outside agent

Beyond classic, a team here:
- waits for its teammates. One held for a person (an approval, "Did this happen?") pauses the
  team; when it ends, the team goes on. Nobody has to run the team again.
- can be carried on. Every hand-over goes through the action log under a call id of its own
  ("team:0", or the model's call id), so a repeated one finds the run it had started. A stage that
  ended is in the session and is not asked again.
- keeps outside agents to the rules of every other action: approved by an admin, held for a person
  where they change something, at most once, masked, marked as data (app/tools/mcp_tools.py).

Teammates at work at the same time are let finish before the run pauses for one of them
(Team.beside): what one of them needs from a person is no reason to cut the others short.
"""

import asyncio
import dataclasses
import json
from collections.abc import AsyncGenerator, Awaitable, Callable
from typing import Any

from google.adk.agents import LlmAgent
from google.adk.events import Event
from google.adk.tools.tool_context import ToolContext as AdkToolContext
from google.adk.workflow import START, BaseNode, JoinNode, Workflow
from google.genai import types
from pydantic import PrivateAttr

from app.adk import actions, project
from app.adk.llm import PlatformLlm
from app.adk.state import AdkRun, Held, Interrupted, PutDown, RunStopped, Uncertain
from app.adk.tools import OwnTool, PlatformTool
from app.domain.mcp import is_mcp
from app.engine import delegation, swarm
from app.engine.actions import NotYet, idempotency_key, perform
from app.engine.context import Deps
from app.engine.orchestrator import apply_dlp
from app.engine.run_input import effective_gate
from app.engine.runtime_choice import team_of
from app.export.js import stringify, text, trim, truthy
from app.repositories import mcp as mcp_store
from app.security import untrusted
from app.tools.registry import tool_by_id

ASK = "ask_teammate"
#: How many teammates of one team work at the same time.
AT_ONCE = 5
#: How often the supervisor may think before it has to answer, as on classic (swarm.ROUTER_STEPS).
#: The budget allows four more, the last without actions (PlatformLlm).
ROUTER_STEPS = swarm.ROUTER_STEPS - 4


def outside_tools(team: dict[str, Any] | None) -> list[dict[str, Any]]:
    """What a team's outside agents are to its run: granted actions, each with its gate."""
    return [
        {"id": w["toolId"], "gate": "auto" if w.get("gate") == "auto" else "approval"}
        for w in (team or {}).get("workers") or []
        if is_mcp(w.get("toolId"))
    ]


async def as_run(deps: Deps, org_id: str, spec: dict[str, Any], team: dict[str, Any]) -> dict[str, Any]:
    """What the team's own run works with: the supervisor's spec, holding only what a team uses.
    Its model, limits and masking stand; its own actions, sources, skills and procedure are for
    when it works alone, as on classic. The outside agents are its actions."""
    for w in team["workers"]:
        if truthy(w.get("endpointUrl")) and not is_mcp(w.get("toolId")):
            raise RuntimeError(delegation.ADDRESS_ONLY.format(name=text(w.get("name"))))
    tools = outside_tools(team)
    async with deps.session() as s:
        rows = await mcp_store.tools_by_id(s, org_id, [t["id"] for t in tools])
    sources = [{"connectionId": c} for c in dict.fromkeys(r["connection_id"] for r in rows.values())]
    drop = ("steps", "skills", "skillIds", "output", "swarm", "inputs")
    return {**{k: v for k, v in spec.items() if k not in drop}, "tools": tools, "sources": sources}


@dataclasses.dataclass
class Mate:
    at: int
    worker: dict[str, Any]
    #: An outside agent, as an action of this run. None: an agent of the workspace.
    tool: PlatformTool | None = None

    @property
    def name(self) -> str:
        return text(self.worker.get("name")) or f"Teammate {self.at + 1}"

    @property
    def role(self) -> str:
        return text(self.worker.get("role"))

    @property
    def call_id(self) -> str:
        """The one call a stage is, the same however often the run is carried on."""
        return f"team:{self.at}"


class _Call:
    """What an action reads of ADK's tool context, for a call the workflow makes and no model."""

    tool_confirmation = None

    def __init__(self, call_id: str) -> None:
        self.function_call_id = call_id

    def request_confirmation(self, **_: Any) -> None:
        """Nothing to tell ADK: the run pauses here, and the approval is the platform's record."""


class Team:
    def __init__(self, r: AdkRun, team: dict[str, Any], supervisor: str, task: str, user: dict[str, Any]) -> None:
        self.r = r
        self.user = user
        self.supervisor = supervisor
        self.task = task
        self.role = text(team.get("supervisorRole")) or "Triage & Delegate"
        self.strategy = team["strategy"]
        self.mates = [Mate(i, w) for i, w in enumerate(team["workers"])]
        self._room = asyncio.Semaphore(AT_ONCE)
        self._open: set[str] = set()
        self._idle = asyncio.Event()
        self._stopped: list[Interrupted] = []
        for m in self.mates:
            if is_mcp(m.worker.get("toolId")):
                m.tool = self._outside_tool(m)

    @property
    def routed(self) -> bool:
        return self.strategy == "router"

    def _outside_tool(self, m: Mate) -> PlatformTool:
        d = tool_by_id(m.worker["toolId"])
        assert d is not None  # granted when the run was set up (mcp_tools.grant), or the run ended
        gate = next(t["gate"] for t in self.r.spec["tools"] if t["id"] == d.id)
        # A context of its own: its calls may run beside another outside agent's.
        own = dataclasses.replace(
            self.r, ctx=dataclasses.replace(self.r.ctx, extra=dict(self.r.ctx.extra)), tool_lock=asyncio.Lock()
        )
        gated = effective_gate(d.risk, d.implicit, gate, False) == "approval"
        if self.routed:
            return OutsideTeammate(self, d, own, gated=gated, spec_gate=gate)
        return PlatformTool(d, own, gated=gated, spec_gate=gate)

    # ── one piece of work ──

    async def beside[T](self, call_id: str, work: Callable[[], Awaitable[T]]) -> T:
        """Does one piece of work beside the others. If it cannot go on, the others are let
        finish first; then the run stops where it is, for the most pressing reason of all."""
        self._open.add(call_id)
        self._idle.clear()
        try:
            async with self._room:
                return await work()
        except Interrupted as e:
            self._stopped.append(e)
        finally:
            self._open.discard(call_id)
            if not self._open:
                self._idle.set()
        await self._idle.wait()
        raise max(self._stopped, key=lambda e: 2 if isinstance(e, Uncertain) else 1 if isinstance(e, Held) else 0)

    async def ask(self, m: Mate, call_id: str, task: str) -> dict[str, Any]:
        """Hands `task` to a teammate and gives its outcome: {stage, status, deliverable | error, …}."""
        await self.r.hold()  # a step boundary: a run cancelled or taken over hands out nothing more
        out = await (self._outside(m, call_id, task) if m.tool else self._inside(m, call_id, task))
        return {"stage": m.at, **out}

    async def _inside(self, m: Mate, call_id: str, task: str) -> dict[str, Any]:
        r = self.r

        async def execute(key: str) -> str:
            child = await delegation.delegate(
                r.deps,
                org_id=r.org_id,
                run_id=r.run_id,
                key=key,
                agent_id=m.worker.get("agentId"),
                name=m.name,
                input=task,
                user=self.user,
                trigger=f"swarm:{r.agent_id}",
                dry_run=r.dry_run,
            )
            return delegation.answer(child)

        args = {"agent": m.name, "input": task}
        try:
            done = await perform(
                r.deps,
                run_id=r.run_id,
                org_id=r.org_id,
                tool_id="invoke_agent",
                label=m.name,
                call_id=call_id,
                args=args,
                execute=execute,
                told_of=actions.told_of(r, None, "invoke_agent"),
                redact=lambda s: apply_dlp(s, r.spec),
            )
        except delegation.WaitingOnChild as w:
            r.waiting_on.append(w.child_id)
            raise Held from None
        except NotYet:
            raise PutDown from None
        # Read from its own run, whether it ended just now or before this run was carried on.
        child = await delegation.child_of(r.deps, r.org_id, idempotency_key(r.run_id, call_id)) or {}
        about: dict[str, Any] = {"childRunId": child["id"]} if child else {}
        if child:
            about["metadata"] = {
                "durationMs": child["ms"],
                "agentName": child["agent"],
                "model": child["model"],
                "tokensUsed": child["tokens"],
            }
        if done.error is not None:
            return {"status": "failed", "error": done.error, **about}
        return {"status": "completed", "deliverable": child.get("output") or delegation.NO_TEXT, **about}

    async def _outside(self, m: Mate, call_id: str, task: str) -> dict[str, Any]:
        assert m.tool is not None
        response = await m.tool.run_async(args={"message": task}, tool_context=_Call(call_id))  # type: ignore[arg-type]
        if response is None or "_pending" in response:
            raise Held
        if "error" in response:
            return {"status": "failed", "error": text(response.get("_message") or response["error"])}
        said = _said(response.get("result"))
        if isinstance(said, dict):
            if said.get("status") == "input-required":
                return {"status": "failed", "error": f"It asked for more information: {text(said.get('question'))}"}
            if said.get("ok") is False:
                return {"status": "failed", "error": text(said.get("error"))}
        return {"status": "completed", "deliverable": said if isinstance(said, str) else stringify(said, indent=2)}

    def brought(self, m: Mate, out: dict[str, Any], key: str = "deliverable") -> str:
        """A teammate's answer (or its error) as the others read it (swarm._brought)."""
        return text(swarm._brought({"spec": self.r.spec}, _worker(m), out, key) or "")

    # ── the run's steps, each written once ──

    async def step(self, tool: str | None, **row: Any) -> None:
        """Writes a step unless it is there: a run carried on comes by here again."""
        same = "tool = :t" if tool else "kind = 'output'"
        out = row.get("output") or {}
        mark = next((k for k in ("childRunId", "call") if out.get(k)), None)
        if mark:
            same += f" and output ->> '{mark}' = :v"
        there = await self.r.deps.one(
            f"select 1 as yes from run_steps where run_id = cast(:r as uuid) and {same} limit 1",
            r=self.r.run_id,
            **({"t": tool} if tool else {}),
            **({"v": out[mark]} if mark else {}),
        )
        if not there:
            await project.write(self.r.deps, self.r.run_id, {**row, **({"tool": tool} if tool else {})})

    async def record(
        self, m: Mate, call_id: str, title: str, tool: str, asked: dict[str, Any], out: dict[str, Any]
    ) -> None:
        """The step of a teammate's work, as classic records it. An outside agent's is its action's own."""
        if m.tool is not None:
            return
        flags = swarm._flags(out)
        await self.step(
            tool,
            kind="tool",
            title=title,
            input=asked,
            output={k: v for k, v in out.items() if k != "stage"}
            | ({} if out.get("childRunId") else {"call": call_id}),
            status="ok" if out["status"] == "completed" else "error",
            duration_ms=(out.get("metadata") or {}).get("durationMs") or 0,
            **({"flags": flags} if flags else {}),
        )

    async def opened(self) -> None:
        """The step a team's run begins with."""
        n = len(self.mates)
        if self.strategy == "parallel":
            await self.step(
                "swarm:parallel_dispatch",
                kind="tool",
                title=f"Parallel Swarm Dispatched: {n} Workers",
                input={
                    "strategy": "parallel",
                    "supervisorRole": self.role,
                    "workers": [{"name": m.name, "role": m.role, "type": _kind(m)} for m in self.mates],
                },
                output={"message": f"Fanning out tasks concurrently to {n} specialist agents."},
                status="ok",
            )
        elif self.strategy == "sequential":
            await self.step(
                "swarm:sequential_pipeline",
                kind="tool",
                title=f"Sequential Swarm Pipeline: {n} Stages",
                input={
                    "strategy": "sequential",
                    "stages": [{"step": m.at + 1, "name": m.name, "role": m.role} for m in self.mates],
                },
                output={"message": f"Initiating sequential pipeline across {n} ordered stages."},
                status="ok",
            )

    # ── what ADK runs ──

    def system(self) -> str:
        """The supervisor's instruction: classic's, for the way this team works."""
        outside = untrusted.marks(self.r.spec) and any(m.tool for m in self.mates)
        if not self.routed:
            return swarm.MERGE_SYSTEM + (untrusted.RULE if outside else "")
        roster = []
        for m in self.mates:
            how = f'by the action "{m.tool.name}"' if m.tool else f'by the action "{ASK}"'
            guide = f" Guidelines: {text(m.worker['taskPrompt'])}" if truthy(m.worker.get("taskPrompt")) else ""
            roster.append(f'{m.at + 1}. "{m.name}" [Type: {_kind(m)}, asked {how}] — Role: {m.role}.{guide}')
        return swarm.router_system(self.supervisor, "\n".join(roster), "the action named beside each specialist") + (
            untrusted.RULE if outside else ""
        )

    def tools(self) -> list[OwnTool]:
        """What the supervisor of a routed team can do."""
        inside = [m for m in self.mates if m.tool is None]
        outside = {m.tool.name: m.tool for m in self.mates if m.tool}
        return [*([AskTeammate(self, inside)] if inside else []), *outside.values()] if self.routed else []

    def root(self) -> Workflow | LlmAgent:
        model = PlatformLlm.for_run(self.r)

        def instruction(_ctx: Any) -> str:
            return self.r.system

        if self.routed:
            return LlmAgent(name="agent", model=model, instruction=instruction, tools=list(self.tools()))
        stages = [_Stage.of(self, m) for m in self.mates]
        if self.strategy == "sequential":
            return Workflow(name="team", edges=[(START, *stages)])
        together, request = JoinNode(name="together"), _Request.of(self)
        merge = LlmAgent(name="merge", model=model, instruction=instruction, include_contents="none")
        return Workflow(
            name="team",
            edges=[*((START, s) for s in stages), *((s, together) for s in stages), (together, request, merge)],
        )

    # ── a stage ──

    async def stage(self, m: Mate, before: Any) -> dict[str, Any]:
        """One specialist's part: all of its own in parallel; in a pipeline, on what the one
        before made, and passed by when one before it failed."""
        worker = m.worker
        asked: dict[str, Any]
        if self.strategy == "parallel":
            task = swarm.parallel_task(worker, self.task)
            title, tool = f"{m.name} (Specialist)", "swarm:child_agent"
            asked = {
                "workerName": m.name,
                "role": m.role,
                "type": _kind(m),
                "endpoint": "workspace_agent",
                "prompt": task,
            }
        else:
            last = before if isinstance(before, dict) else None
            if last and last["status"] != "completed":
                return last
            told = self.brought(self.mates[last["stage"]], last) if last else self.task
            task = swarm.stage_task(m.at, worker, self.task, told)
            title, tool = f"Stage {m.at + 1}: {m.name} (Specialist)", "swarm:pipeline_stage"
            asked = {"stage": m.at + 1, "workerName": m.name, "role": m.role, "prompt": task}
        out = await self.beside(m.call_id, lambda: self.ask(m, m.call_id, task))
        await self.record(m, m.call_id, title, tool, asked, out)
        return out

    def outcomes(self, events: list[Event]) -> dict[int, dict[str, Any]]:
        """How each stage ended, from the stored session."""
        return {
            e.output["stage"]: e.output
            for e in events
            if isinstance(e.output, dict) and isinstance(e.output.get("stage"), int) and "status" in e.output
        }

    def request(self, outcomes: dict[int, dict[str, Any]]) -> str:
        """What the supervisor is asked to write one result from."""
        if not any(_made(o) for o in outcomes.values()):
            raise RunStopped(self.nobody(outcomes))
        found = []
        for m in self.mates:
            out = outcomes.get(m.at) or {"status": "failed", "error": "No deliverable returned"}
            made = _made(out)
            found.append(swarm.contribution(m.worker, self.brought(m, out, "deliverable" if made else "error"), made))
        return swarm.merge_request(self.supervisor, self.task, found)

    def nobody(self, outcomes: dict[int, dict[str, Any]]) -> str:
        why = "; ".join(f"{m.name}: {text((outcomes.get(m.at) or {}).get('error'))}" for m in self.mates)
        return f"None of the specialists finished, so there is nothing to put together. {why}"

    async def conclude(self, events: list[Event]) -> tuple[str, str | None, str | None]:
        """How the team's run ends: (status, output, error). Read from the stored session, so it
        is the same for a run that was carried on."""
        outcomes = self.outcomes(events)
        if self.strategy == "sequential":
            made: str | None = None
            for m in self.mates:
                out = outcomes.get(m.at)
                if out is None or not _made(out):
                    why = text((out or {}).get("error") or "Stage failed")
                    return "failed", made, f"Pipeline halted at Stage {m.at + 1} ({m.name}): {why}"
                made = out["deliverable"]
            await self._delivered(f"Pipeline Complete: {len(self.mates)} Stages Finished", made)
            return "completed", made, None
        if not any(_made(o) for o in outcomes.values()):
            return "failed", None, self.nobody(outcomes)
        written = next((x for e in reversed(events) if project._is_model(e) and (x := project.reply_text(e))), "")
        if not written:
            raise RunStopped("The model gave no answer.")
        await self._delivered(f"Consolidated Swarm Deliverable ({self.supervisor})", written)
        return "completed", written, None

    async def _delivered(self, title: str, made: Any) -> None:
        await self.step(None, kind="output", title=title, output={"deliverable": made}, status="ok", duration_ms=0)


def _worker(m: Mate) -> dict[str, Any]:
    return {**m.worker, "type": "external" if m.tool else "internal", "endpointUrl": None}


def _kind(m: Mate) -> str:
    return "external" if m.tool else "internal"


def _made(out: dict[str, Any]) -> bool:
    return out.get("status") == "completed" and truthy(out.get("deliverable"))


def _said(result: Any) -> Any:
    """What an outside agent answered, also when only the action log's copy is left: that one is
    marked as data, and written as JSON when a person had approved the call."""
    if not isinstance(result, str):
        return result
    bare = untrusted.unwrap(result)
    if bare == result:
        return result
    try:
        return json.loads(bare)
    except ValueError:
        return bare


class _Stage(BaseNode):
    """A specialist's part of the work. Run again when the run is carried on, until it has ended."""

    rerun_on_resume: bool = True
    _team: Team = PrivateAttr()
    _mate: Mate = PrivateAttr()

    @classmethod
    def of(cls, team: Team, m: Mate) -> "_Stage":
        node = cls(name=f"stage_{m.at + 1}")
        node._team, node._mate = team, m
        return node

    async def _run_impl(self, *, ctx: Any, node_input: Any) -> AsyncGenerator[Any, None]:
        yield await self._team.stage(self._mate, node_input)


class _Request(BaseNode):
    """What the specialists made, as the supervisor is asked to put it together."""

    rerun_on_resume: bool = True
    _team: Team = PrivateAttr()

    @classmethod
    def of(cls, team: Team) -> "_Request":
        node = cls(name="request")
        node._team = team
        return node

    async def _run_impl(self, *, ctx: Any, node_input: Any) -> AsyncGenerator[Any, None]:
        await self._team.r.hold()
        found = node_input.values() if isinstance(node_input, dict) else []
        yield self._team.request({o["stage"]: o for o in found if isinstance(o, dict) and "stage" in o})


class AskTeammate(OwnTool):
    """The supervisor's way to hand work to an agent of the workspace."""

    def __init__(self, team: Team, mates: list[Mate]) -> None:
        super().__init__(
            name=ASK,
            description="Hands a task to a specialist of your team and waits for the answer. Ask several in one go "
            "when their tasks do not depend on each other.",
        )
        self._team = team
        self._mates = mates

    def _get_declaration(self) -> types.FunctionDeclaration:
        names = [m.name for m in self._mates]
        return types.FunctionDeclaration(
            name=self.name,
            description=self.description,
            parameters_json_schema={
                "type": "object",
                "properties": {
                    "teammate": {
                        "type": "string",
                        "description": f"Exact name of the specialist. Options: {', '.join(names)}",
                    },
                    "task": {
                        "type": "string",
                        "description": "Detailed instructions and context: the specialist sees nothing else.",
                    },
                },
                "required": ["teammate", "task"],
            },
        )

    async def run_async(self, *, args: dict[str, Any], tool_context: AdkToolContext) -> Any:
        team, call_id = self._team, tool_context.function_call_id or ""
        wanted, task = trim(text(args.get("teammate") or "")), trim(text(args.get("task") or ""))
        m = next((m for m in self._mates if m.name.strip().lower() == wanted.lower()), None)
        if m is None or not task:
            names = ", ".join(x.name for x in self._mates)
            why = f'There is no specialist called "{wanted}".' if m is None else "Say what the task is."
            return {"error": f"{why} Specialists: {names}."}
        out = await team.beside(call_id, lambda: team.ask(m, call_id, task))
        asked = {"worker": m.name, "task": task, "type": _kind(m)}
        await team.record(m, call_id, f"A2A Dispatch: {m.name}", "swarm:child_agent", asked, out)
        if _made(out):
            said = team.brought(m, out)
            return {"result": said, "_told": said}
        return {"error": f"{m.name} did not finish: {team.brought(m, out, 'error') or 'no reason given'}"}


class OutsideTeammate(PlatformTool):
    """An outside agent, asked by the supervisor's model: an action like any other, but beside the
    team's other work."""

    def __init__(self, team: Team, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._team = team

    async def run_async(self, *, args: dict[str, Any], tool_context: AdkToolContext) -> Any:
        work = super().run_async
        return await self._team.beside(
            tool_context.function_call_id or "", lambda: work(args=args, tool_context=tool_context)
        )


async def of(r: AdkRun, team: dict[str, Any] | None, task: str, user: dict[str, Any]) -> Team | None:
    """The run's team, when it is one's."""
    if team is None:
        return None
    row = await r.deps.one("select name from agents where id = cast(:a as uuid)", a=r.agent_id)
    supervisor = text((row or {}).get("name") or r.spec.get("name") or "Supervisor Coordinator")
    return Team(r, team, supervisor, task, user)


__all__ = ["Team", "as_run", "of", "outside_tools", "team_of"]
