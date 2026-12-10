"""Runs an agent whose spec says `runtime: "adk"` (Phase 0, Spikes 1 and 2).

The same run as classic's `advance` (app/engine/orchestrator.py), on ADK's Runner:
- the same setup: model access, tool context, system prompt, granted and runtime tools;
- ADK drives the model and its tool calls (PlatformLlm, PlatformTool);
- between ADK turns, classic's end-of-run checks, in classic's order and words: a reply
  that only announces work, actions it never tried, a missing deliverable, figures no
  query returned. Each sends the agent back to work as a user message, as classic does;
- the run ends through classic's `finish` (files built, review, cost).

Spike 2: the session is kept in the platform's Postgres (PlatformSessionService) and the
app is resumable, so a run can stop and carry on in another process:
- `execute` starts a run; a gated call pauses it (status awaiting_approval, the usage so
  far stored, approvers told), as classic does;
- `resume` carries on once every approval is decided (called by resume_after_approvals,
  which has claimed the run): the decisions go to ADK as confirmation answers, or under
  the fallback the platform answers the held calls itself; an interrupted invocation is
  resumed where it stopped;
- `recover` is what a sweeper would call for a run whose process died (ADR-005 §2.6): it
  claims the run once its lease has expired, then resumes it the same way.
Approved actions run at most once (app/adk/actions.py); an uncertain one waits for a
person's answer.
"""

import asyncio
import contextlib
import logging
import os
from dataclasses import asdict, dataclass, field
from typing import Any

from google.adk.apps import App, ResumabilityConfig
from google.adk.events import Event
from google.adk.runners import Runner
from google.genai import types

from app.adk import actions, compile, project
from app.adk.llm import to_messages, with_notes
from app.adk.sessions import PlatformSessionService, dump
from app.adk.state import AdkRun, RunStopped
from app.adk.tools import PlatformTool
from app.domain.output import contract_of, missing_parts
from app.domain.output import instruction as contract_instruction
from app.domain.pricing import cost_of
from app.engine.context import Deps, message_of
from app.engine.figures import refusal, run_known, untraced
from app.engine.orchestrator import (
    FIGURES_RULE,
    LEASE,
    NO_FINAL_ANSWER,
    NO_USAGE,
    RUN_COLUMNS,
    _heartbeat,
    _max_steps,
    _save_state,
    announces_work,
    engine_of,
    finish,
    load_context,
    result_view,
    stopped_at_step,
    unused_actions,
)
from app.engine.run_input import effective_gate
from app.export.js import num_str, stringify, text
from app.export.prompt import build_system_prompt, normalise_inputs
from app.llm import transport
from app.llm.access import engine_access
from app.llm.metering import LimitError
from app.notify import approver_emails, notify
from app.tools.registry import model_tools, tool_by_id

log = logging.getLogger(__name__)
APP = "agent_studio"
USER = "run"


@dataclass
class Driver:
    """Classic's end-of-run flags (advance), kept with the run across a pause."""

    first: str
    nudges: int = 0
    checked: bool = False
    figures_checked: bool = False
    reminded: bool = False
    extra: dict[str, Any] = field(default_factory=dict)


def _approval_mechanism(state: dict[str, Any]) -> str:
    kept = (state.get("adk") or {}).get("approval")
    m = kept or os.environ.get("ADK_APPROVAL") or "confirmation"
    if m not in ("confirmation", "long_running"):
        raise RuntimeError(f"ADK_APPROVAL must be confirmation or long_running, not {m!r}.")
    return m


async def _setup(deps: Deps, run: dict[str, Any], user: dict[str, Any]) -> tuple[AdkRun, list[PlatformTool]]:
    """Classic's setup (advance, up to its loop), for an ADK run."""
    spec: dict[str, Any] = run["spec"] or {}
    org_id, agent_id, run_id = run["org_id"], run["agent_id"], run["id"]
    state = run["state"] if isinstance(run["state"], dict) else {}
    engine = engine_of(spec)
    async with deps.session() as s:
        access = await engine_access(s, org_id, deps.keys, engine, spec.get("model"), spec.get("providerConnectionId"))
    ctx = await load_context(deps, org_id, run["started_by"] or user["id"], spec, run_id, agent_id)
    asked = await deps.one("select message from runs where id = cast(:r as uuid)", r=run_id)
    view = result_view(spec, text((asked or {}).get("message") or ""))
    ctx.extra["result_view"] = view
    names = {c["id"]: c["name"] for c in ctx.connections.values()}
    system = build_system_prompt(spec, names, ctx.skills, present_result=True, follow_up=False, view=view)
    if ctx.extra.get("queries_data"):
        system += FIGURES_RULE
    system += contract_instruction(contract_of(spec))

    spec_tools = [t for t in spec.get("tools") or [] if isinstance(t, dict)]
    takes_file = any(i["type"] == "file" for i in normalise_inputs(spec.get("inputs")))
    granted = {t.get("id") for t in spec_tools}
    runtime_tools = [
        "present_result",
        *(["load_skill"] if ctx.skills else []),
        *(["read_document"] if takes_file and "read_document" not in granted else []),
        *(["query_files"] if takes_file and "sql_query" not in granted else []),
    ]
    r = AdkRun(
        deps=deps,
        run_id=run_id,
        org_id=org_id,
        agent_id=agent_id,
        started_by=run["started_by"],
        spec=spec,
        engine=engine,
        access=access,
        ctx=ctx,
        system=system,
        max_steps=_max_steps(spec),
        approval=_approval_mechanism(state),
        dry_run=bool(run.get("dry_run")),
    )
    tools = []
    for t in model_tools(spec_tools, runtime_tools):
        d = tool_by_id(t["name"])
        assert d is not None
        spec_gate = next((x.get("gate") for x in spec_tools if x.get("id") == d.id), None)
        gate = effective_gate(d.risk, d.implicit, spec_gate, d.id in runtime_tools)
        tools.append(PlatformTool(d, r, gated=gate == "approval", spec_gate=spec_gate))
    return r, tools


def _usage(r: AdkRun) -> dict[str, Any]:
    return {"model": r.access.model, **r.tok}


def _state(r: AdkRun, drv: Driver, events: list[Event]) -> dict[str, Any]:
    return {
        "messages": [{"role": "user", "content": drv.first}],
        "steps": r.steps,
        "runtime": "adk",
        **({"budgetExhausted": True} if r.budget_exhausted else {}),
        **drv.extra,
        "adk": {
            "events": [dump(e) for e in events],
            "approval": r.approval,
            "driver": {
                **asdict(drv),
                "budgetWarned": r.budget_warned,
                "budgetExhausted": r.budget_exhausted,
                "notes": [list(n) for n in r.notes],
                "sameFailures": r.same_failures,
                "lastFailure": r.last_failure,
            },
            **({"instructionDrift": r.instruction_drift} if r.instruction_drift else {}),
        },
    }


def _restore(r: AdkRun, state: dict[str, Any]) -> Driver:
    """The run's counters and flags as they were when it paused."""
    kept = dict((state.get("adk") or {}).get("driver") or {})
    r.steps = int(state.get("steps") or 0)
    r.budget_warned = bool(kept.pop("budgetWarned", False))
    r.budget_exhausted = bool(kept.pop("budgetExhausted", False))
    r.notes = [(int(n[0]), str(n[1])) for n in kept.pop("notes", [])]
    r.same_failures = int(kept.pop("sameFailures", 0))
    r.last_failure = str(kept.pop("lastFailure", ""))
    r.instruction_drift = (state.get("adk") or {}).get("instructionDrift")
    return Driver(
        first=text((state.get("messages") or [{}])[0].get("content") or "Begin."),
        nudges=int(kept.get("nudges", 0)),
        checked=bool(kept.get("checked", False)),
        figures_checked=bool(kept.get("figures_checked", False)),
        reminded=bool(kept.get("reminded", False)),
        extra=dict(kept.get("extra") or {}),
    )


def _runner(r: AdkRun, tools: list[PlatformTool], service: PlatformSessionService) -> Runner:
    app = App(
        name=APP,
        root_agent=compile.agent(r, tools),
        # Needed for a run to stop at a gated call and carry on later (both mechanisms).
        resumability_config=ResumabilityConfig(is_resumable=True),
    )
    return Runner(app=app, session_service=service)


def _waiting(events: list[Event]) -> list[Any]:
    """Calls a person must decide before the run can go on: ADK's confirmation requests,
    or (fallback) gated calls held as long-running, with no answer yet."""
    answered = {
        p.function_response.id for e in events if e.content for p in e.content.parts or [] if p.function_response
    }
    return [
        c
        for e in events
        for c in project.calls(e)
        if c.id in (e.long_running_tool_ids or set()) and c.id not in answered
    ]


async def _events(service: PlatformSessionService, run_id: str) -> list[Event]:
    s = await service.get_session(app_name=APP, user_id=USER, session_id=run_id)
    return list(s.events) if s else []


async def _pause(r: AdkRun, drv: Driver, events: list[Event], why: str) -> None:
    """As classic at a gate: waiting, the lease released, the usage so far stored with the
    pause (the run resumes in a new call that counts from zero), and the approvers told."""
    deps, t = r.deps, r.tok
    await deps.q(
        """update runs set status = 'awaiting_approval', locked_at = null, state = cast(:s as jsonb),
                  model = coalesce(:model, model),
                  input_tokens = input_tokens + :i, output_tokens = output_tokens + :o,
                  cache_read_tokens = cache_read_tokens + :cr, cache_write_tokens = cache_write_tokens + :cw,
                  cost_usd = cost_usd + cast(:cost as numeric)
            where id = cast(:r as uuid)""",
        r=r.run_id,
        s=stringify(_state(r, drv, events)),
        model=r.model_used or None,
        i=t["in"],
        o=t["out"],
        cr=t["cache_read"],
        cw=t["cache_write"],
        cost=num_str(
            0.0
            if t.get("replayed")
            else cost_of(r.model_used or r.access.model, t["in"], t["out"], t["cache_read"], t["cache_write"])
        ),
    )
    for k in t:
        t[k] = 0
    name = text(r.spec.get("name"))
    async with deps.session() as s:
        to = await approver_emails(s, r.org_id)
        await notify(
            s,
            deps.secret,
            r.org_id,
            event="approval_waiting",
            http=deps.http,
            entity_id=r.run_id,
            to=to,
            subject=f"{name} is waiting for approval",
            body=f'The agent "{name}" stopped before {why} and is holding until someone decides.\n\nReview it under '
            "Approvals. The run stays paused until then.",
        )
    log.info("adk run %s paused (%s)", r.run_id, why)


async def _continuation(r: AdkRun, events: list[Event]) -> tuple[types.Content | None, str | None]:
    """How a stopped run carries on: the decisions as ADK's confirmation answers; under the
    fallback, the held calls answered by the platform; otherwise the interrupted
    invocation, resumed where it stopped (a crash)."""
    waiting = _waiting(events)
    if not waiting:
        return None, events[-1].invocation_id if events else None
    parts = []
    for c in waiting:
        if c.name == project.CONFIRMATION:
            original = dict((c.args or {}).get("originalFunctionCall") or {})
            decided = await actions.decision(r, str(original.get("id")))
            if decided is None or decided["status"] == "pending":
                raise RunStopped("The run was resumed before its approvals were decided.")
            parts.append(
                types.Part(
                    function_response=types.FunctionResponse(
                        id=c.id, name=project.CONFIRMATION, response={"confirmed": decided["status"] == "approved"}
                    )
                )
            )
            continue
        d = tool_by_id(c.name or "")
        assert d is not None
        args = dict(c.args or {})
        response = await actions.complete(r, d, c.id or "", args)
        await project.write(r.deps, r.run_id, project.tool_row(d.id, args, response))
        parts.append(types.Part(function_response=types.FunctionResponse(id=c.id, name=c.name, response=response)))
    return types.Content(role="user", parts=parts), None


async def _drive(
    r: AdkRun,
    tools: list[PlatformTool],
    service: PlatformSessionService,
    user: dict[str, Any],
    drv: Driver,
    message: types.Content | None,
    invocation: str | None,
) -> None:
    deps, run_id, spec = r.deps, r.run_id, r.spec
    contract = contract_of(spec)
    total_steps = len(spec.get("steps") or [])
    runner = _runner(r, tools, service)
    heartbeat = asyncio.get_running_loop().create_task(_heartbeat(deps, run_id))
    try:
        while True:
            await deps.q("update runs set locked_at = now() where id = cast(:r as uuid)", r=run_id)
            last: Event | None = None
            try:
                async for ev in runner.run_async(
                    user_id=USER, session_id=run_id, new_message=message, invocation_id=invocation
                ):
                    if not (ev.content and ev.content.role == "model"):
                        continue
                    if project.calls(ev):
                        # Its reasoning is recorded before its actions run, as in classic.
                        await project.write(deps, run_id, project.model_row(ev, final=False))
                    else:
                        last = ev
            except actions.AwaitingOutcome as e:
                await _pause(r, drv, await _events(service, run_id), str(e))
                return
            message = invocation = None
            history = await _events(service, run_id)
            if _waiting(history):
                await _pause(r, drv, history, ", ".join(r.held) or "an action")
                return
            if last is None:
                raise RunStopped("The model gave no answer.")

            reply = project.reply_text(last)
            in_grace = bool(project.meta(last).get("grace"))
            messages = with_notes(to_messages([e.content for e in history if e.content], spec), r.notes)

            # Classic's end-of-turn checks (advance), in its order.
            reached = stopped_at_step(reply, total_steps)
            announcing = (
                not in_grace
                and drv.nudges < 3
                and r.steps < r.max_steps + 2
                and (announces_work(reply) or reached is not None)
            )
            looks_final = not announcing and not drv.checked and not in_grace
            untried = unused_actions(spec, messages) if looks_final else []
            unmade: list[str] = []
            if not announcing and not untried and not in_grace and contract.required and not drv.reminded:
                done = await deps.q(
                    "select kind, tool, status, output from run_steps where run_id = cast(:r as uuid)", r=run_id
                )
                unmade = missing_parts(contract, done, reply)
            stated: list[str] = []
            if not announcing and not untried and reply and r.ctx.extra.get("queries_data"):
                stated = untraced(reply, await run_known(deps, run_id))
            retry_figures = bool(stated) and not drv.figures_checked and r.steps < r.max_steps + 2 and not in_grace
            back_to_work = bool(announcing or untried or retry_figures or unmade)

            await project.write(deps, run_id, project.model_row(last, final=not back_to_work))

            note = ""
            if unmade:
                drv.reminded = True
                note = (
                    f"Before you finish: your deliverable is not complete. Still missing: {'; '.join(unmade)}. "
                    "Produce it now with your tools, then give your final answer."
                )
            elif untried:
                drv.checked = True
                note = (
                    "Before you finish, check your procedure against what you have actually done. You have "
                    f"not used: {', '.join(untried)}. If a step of the procedure calls for one of these, do "
                    "it now with the tool. If none is needed, reply with your final answer written for the "
                    "user — what you found and what needs doing — noting in a sentence any action you did "
                    "not take and why. Do not mention this check, and do not describe anything as done "
                    "(held, sent, saved) that you did not do with a tool."
                )
            elif announcing:
                drv.nudges += 1
                note = (
                    f"The procedure is not finished: steps {reached + 1} to {total_steps} remain. Carry on "
                    "with them now, using your tools, and write the deliverable only once they are done."
                    if reached is not None
                    else "Carry on and do that now, using your tools. Write the deliverable only once the work is done."
                )
            elif retry_figures:
                drv.figures_checked = True
                note = refusal(stated, "Your answer") + " Then answer again."
            else:
                if stated:
                    drv.extra["untracedFigures"] = stated
                if in_grace and not reply:
                    made = await deps.q(
                        """select 1 from run_steps where run_id = cast(:r as uuid) and kind = 'tool'
                              and tool in ('write_file', 'present_result') and coalesce(status, '') <> 'error'
                            limit 1""",
                        r=run_id,
                    )
                    if not made:
                        raise RunStopped("The run exceeded its step budget.")
                    reply = NO_FINAL_ANSWER
                    drv.extra["noFinalAnswer"] = True
                    await project.write(deps, run_id, project.no_answer_row())
                await _save_state(deps, run_id, _state(r, drv, await _events(service, run_id)))
                await finish(deps, run_id, "completed", reply, None, _usage(r), spec)
                await deps.audit(r.org_id, user, "Run completed", "run", run_id, {})
                return
            message = types.Content(role="user", parts=[types.Part(text=note)])
            await _save_state(deps, run_id, _state(r, drv, history))
    except (RunStopped, LimitError) as e:
        await _save_state(deps, run_id, _state(r, drv, await _events(service, run_id)))
        await finish(deps, run_id, "failed", None, str(e), _usage(r))
    except Exception as e:  # noqa: BLE001
        log.exception("adk run failed run=%s", run_id)
        with contextlib.suppress(Exception):
            await _save_state(deps, run_id, _state(r, drv, await _events(service, run_id)))
        await finish(deps, run_id, "failed", None, message_of(e), _usage(r))
    finally:
        heartbeat.cancel()


async def execute(deps: Deps, run: dict[str, Any], user: dict[str, Any]) -> None:
    run_id = run["id"]
    transport.bind_run(run_id)
    try:
        r, tools = await _setup(deps, run, user)
    except Exception as e:  # noqa: BLE001 - as classic: setup failures fail the run
        await finish(deps, run_id, "failed", None, message_of(e), NO_USAGE)
        return
    state = run["state"] if isinstance(run["state"], dict) else {}
    drv = Driver(first=text((state.get("messages") or [{}])[0].get("content") or "Begin."))
    service = PlatformSessionService(deps)
    await service.create_session(app_name=APP, user_id=USER, session_id=run_id)
    first = types.Content(role="user", parts=[types.Part(text=drv.first)])
    await _drive(r, tools, service, user, drv, first, None)


async def resume(deps: Deps, run: dict[str, Any], user: dict[str, Any]) -> None:
    """Carries on a claimed run (status running, lease held): after its approvals are
    decided, or after its process died."""
    run_id = run["id"]
    transport.bind_run(run_id)
    try:
        r, tools = await _setup(deps, run, user)
    except Exception as e:  # noqa: BLE001 - as classic's resume: fail the run rather than strand it
        await finish(deps, run_id, "failed", None, message_of(e), NO_USAGE)
        return
    state = run["state"] if isinstance(run["state"], dict) else {}
    drv = _restore(r, state)
    service = PlatformSessionService(deps)
    events = await _events(service, run_id)
    try:
        message, invocation = await _continuation(r, events)
    except actions.AwaitingOutcome as e:
        await _pause(r, drv, events, str(e))
        return
    except (RunStopped, LimitError) as e:
        await finish(deps, run_id, "failed", None, str(e), _usage(r))
        return
    await _drive(r, tools, service, user, drv, message, invocation)


async def recover(deps: Deps, run_id: str, user: dict[str, Any]) -> bool:
    """What a recovery sweeper would do (ADR-005 §2.6) for a run left running by a process
    that died: claim it once its lease has expired, then resume it. False if not claimable."""
    run = await deps.one(
        f"""update runs set locked_at = now()
             where id = cast(:r as uuid) and status = 'running'
               and (locked_at is null or locked_at < now() - interval '{LEASE}')
            returning {RUN_COLUMNS}""",
        r=run_id,
    )
    if not run:
        return False
    await resume(deps, run, user)
    return True
