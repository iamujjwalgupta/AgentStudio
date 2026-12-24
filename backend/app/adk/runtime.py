"""Runs an agent whose spec says `runtime: "adk"`, with the same guarantees as classic.

The same run as classic's `advance` (app/engine/orchestrator.py), on ADK's Runner:
- the same setup: model access, tool context, system prompt, granted and runtime tools;
- ADK drives the model and its tool calls (PlatformLlm, PlatformTool);
- between ADK turns, classic's end-of-run checks, in classic's order and words: a reply
  that only announces work, actions it never tried, a missing deliverable, figures no
  query returned. Each sends the agent back to work as a user message, as classic does;
- the run ends through classic's `finish` (files built, review, cost).

The session is kept in the platform's Postgres (PlatformSessionService) and the app is
resumable, so every entry carries the run on from what is stored, whoever calls it:
- a run with no events yet starts with its first message;
- a run paused for approvals carries on once they are decided (resume_after_approvals):
  the decisions go to ADK as confirmation answers, or under the fallback the platform
  answers the held calls itself;
- a run whose process died, that was handed back, or whose outcome check was answered
  (recovery, resume_after_outcome_check) resumes the interrupted invocation where it
  stopped: ADK runs the unanswered calls again under the same call ids, and the action log
  answers each (app/adk/actions.py), so nothing already done is done again.

The run is held by a lease, as in classic: the caller has claimed it (runs.lease_owner) and
the claim is checked before every model call, every tool call, every event saved and every
save. A worker that lost the run to another stops (LeaseLost) without writing anything more;
a run someone cancelled ends cancelled at its next step boundary (RunCancelled); a process
being stopped hands its runs back to recovery (hand_back_all). A call that may have happened
and cannot be repeated waits for an outcome check, or fails the run closed (Uncertain). A run
waiting for one it started (an agent it delegated to, a teammate) pauses until that one has ended
(Held; app/engine/delegation.py carries it on).

A team's run is driven here as well, with its own agents and its own ending (app/adk/teams.py).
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

from app.adk import actions, compile, project, teams
from app.adk.governance import GovernancePlugin
from app.adk.llm import to_messages, with_notes
from app.adk.sessions import PlatformSessionService, dump
from app.adk.state import AdkRun, Held, PutDown, RunStopped, Uncertain
from app.adk.tools import OwnTool, PlatformTool
from app.domain.output import contract_of, missing_parts
from app.domain.output import instruction as contract_instruction
from app.domain.skills import skill_tools
from app.engine import delegation
from app.engine.context import Deps, message_of
from app.engine.figures import refusal, run_known, untraced
from app.engine.orchestrator import (
    FIGURES_RULE,
    NO_FINAL_ANSWER,
    NO_USAGE,
    LeaseLost,
    RunCancelled,
    _hand_back,
    _heartbeat,
    _held,
    _max_steps,
    _on_uncertain,
    _put_down,
    _save_state,
    announces_work,
    apply_dlp,
    dispatch,
    engine_of,
    finish,
    finish_cancelled,
    is_follow_up,
    load_context,
    result_view,
    resume_after_approvals,
    stopped_at_step,
    unused_actions,
)
from app.engine.run_input import effective_gate
from app.engine.runtime_choice import team_of
from app.export.js import stringify, text
from app.export.prompt import build_system_prompt, normalise_inputs
from app.llm import transport
from app.llm.access import engine_access
from app.llm.metering import LimitError
from app.notify import approver_emails, notify
from app.security import untrusted
from app.tools.registry import model_tools, tool_by_id

CLOSED_EARLY: str | None
try:
    # How ADK's own synchronous runner stops an invocation without marking it aborted. Private
    # to ADK (pinned at 2.15.1): a later ADK without it is stopped by a plain cancel, and its
    # abort events are refused by the session store either way (sessions.ABORTED).
    from google.adk.utils._runner_utils import _CALLER_CLOSED_EARLY_MSG as CLOSED_EARLY
except ImportError:  # pragma: no cover - a later ADK
    CLOSED_EARLY = None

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


async def _setup(
    deps: Deps, run: dict[str, Any], user: dict[str, Any], owner: str | None
) -> tuple[AdkRun, list[OwnTool], teams.Team | None]:
    """Classic's setup (advance, up to its loop), for an ADK run: the run, its actions, and its
    team when it is one's."""
    spec: dict[str, Any] = run["spec"] or {}
    org_id, agent_id, run_id = run["org_id"], run["agent_id"], run["id"]
    team = team_of(spec)
    if team:
        spec = await teams.as_run(deps, org_id, spec, team)
    state = run["state"] if isinstance(run["state"], dict) else {}
    engine = engine_of(spec)
    async with deps.session() as s:
        access = await engine_access(s, org_id, deps.keys, engine, spec.get("model"), spec.get("providerConnectionId"))
    ctx = await load_context(deps, org_id, run["started_by"] or user["id"], spec, run_id, agent_id)
    asked = await deps.one("select message from runs where id = cast(:r as uuid)", r=run_id)
    view = result_view(spec, text((asked or {}).get("message") or ""))
    ctx.extra["result_view"] = view
    names = {c["id"]: c["name"] for c in ctx.connections.values()}
    system = ""  # a team's own is its supervisor's (Team.system)
    if not team:
        follow_up = await is_follow_up(deps, run)
        system = build_system_prompt(spec, names, ctx.skills, present_result=True, follow_up=follow_up, view=view)
        if ctx.extra.get("queries_data"):
            system += FIGURES_RULE
        if untrusted.marks(spec):
            system += untrusted.RULE
        system += contract_instruction(contract_of(spec))

    spec_tools = [t for t in spec.get("tools") or [] if isinstance(t, dict)]
    takes_file = any(i["type"] == "file" for i in normalise_inputs(spec.get("inputs")))
    granted = {t.get("id") for t in spec_tools}
    runtime_tools = [
        "present_result",
        *skill_tools(ctx.skills or []),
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
        owner=owner,
        # Always logged: a resumed ADK run carries its calls on under the same ids, and only
        # the log tells it which of them already happened.
        log_actions=True,
    )
    # A run handing work to another agent waits for it (app/tools/actions_agents.py).
    ctx.extra.update(waits_for_runs=True, dry_run=r.dry_run)
    if team:
        acts_for = {"id": run["started_by"] or user["id"], "name": user["name"]}
        mates = await teams.of(r, team, text(run["input"]), acts_for)
        assert mates is not None
        r.system = mates.system()
        if mates.routed:
            r.max_steps = min(teams.ROUTER_STEPS, r.max_steps if r.max_steps > 0 else teams.ROUTER_STEPS)
        return r, mates.tools(), mates
    tools: list[OwnTool] = []
    for t in model_tools(spec_tools, runtime_tools):
        d = tool_by_id(t["name"])
        assert d is not None
        spec_gate = next((x.get("gate") for x in spec_tools if x.get("id") == d.id), None)
        gate = effective_gate(d.risk, d.implicit, spec_gate, d.id in runtime_tools)
        tools.append(PlatformTool(d, r, gated=gate == "approval", spec_gate=spec_gate))
    return r, tools, None


def _usage(r: AdkRun) -> dict[str, Any]:
    """For classic's pause and finish statements: the model only. Each call's tokens and cost
    were charged to the run as it was metered (Meter.charge_run), so none are left to add."""
    return {**NO_USAGE, "model": r.access.model}


def _state(r: AdkRun, drv: Driver, events: list[Event]) -> dict[str, Any]:
    return {
        "messages": [{"role": "user", "content": drv.first}],
        "steps": r.steps,
        "runtime": "adk",
        **({"budgetExhausted": True} if r.budget_exhausted else {}),
        **drv.extra,
        # The runs this one waits for (app/engine/delegation.py), while it does.
        **({"waitingOn": list(dict.fromkeys(r.waiting_on))} if r.waiting_on else {}),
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
        # Set from the start for a later message of a conversation (start_run).
        checked=bool(kept.get("checked", state.get("checked", False))),
        figures_checked=bool(kept.get("figures_checked", False)),
        reminded=bool(kept.get("reminded", False)),
        extra=dict(kept.get("extra") or {}),
    )


def _runner(r: AdkRun, tools: list[OwnTool], service: PlatformSessionService, team: teams.Team | None) -> Runner:
    app = App(
        name=APP,
        root_agent=team.root() if team else compile.agent(r, tools),
        # The platform's governance at ADK's own hooks (app/adk/governance.py).
        plugins=[GovernancePlugin(r, [t.name for t in tools])],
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


async def _pause(r: AdkRun, drv: Driver, events: list[Event], user: dict[str, Any]) -> None:
    """As classic at a gate: waiting, the lease released, and the approvers told. The run's
    usage so far is already stored: each call was charged to it as it was metered. A run that
    waits only for others it started (AdkRun.waiting_on) tells nobody: whoever they wait for has
    been told by them."""
    why = ", ".join(r.held) or ("" if r.waiting_on else "an action")
    deps = r.deps
    paused = await deps.one(
        """update runs set status = 'awaiting_approval', locked_at = null, state = cast(:s as jsonb),
                  model = coalesce(:model, model)
            where id = cast(:r as uuid) and status = 'running'
              and (cast(:owner as uuid) is null or lease_owner = cast(:owner as uuid))
        returning cancel_requested_at is not null as cancelled""",
        r=r.run_id,
        owner=r.owner,
        s=stringify(_state(r, drv, events)),
        model=r.model_used or None,
    )
    if not paused:
        raise LeaseLost(r.run_id)
    # Cancelled while this turn was being carried out: it ends here, nobody is asked.
    if paused["cancelled"]:
        await finish_cancelled(deps, r.run_id, NO_USAGE, from_status=("awaiting_approval",))
        return
    log.info("adk run %s paused (%s)", r.run_id, why or f"for {', '.join(r.waiting_on)}")
    # The last of them may have ended while this one was still on its way to waiting.
    if r.waiting_on and await delegation.ready(deps, r.run_id):
        dispatch(resume_after_approvals(deps, r.run_id, user), r.run_id)
    if not why:
        return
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


class _StillHeld(Exception):  # noqa: N818 - not an error: the run waits for a person
    """A run carried on (after a crash) while a call it holds still waits for a decision."""


async def _continuation(r: AdkRun, events: list[Event]) -> tuple[types.Content | None, str | None]:
    """How a stopped run carries on: the decisions as ADK's confirmation answers; under the
    fallback, the held calls answered by the platform; otherwise the interrupted
    invocation, resumed where it stopped (a crash). Raises _StillHeld when a held call has
    no decision yet (the process died after asking and before pausing): the run pauses
    again, and nobody is asked twice."""
    waiting = _waiting(events)
    if not waiting:
        return None, events[-1].invocation_id if events else None
    for c in waiting:
        original = dict((c.args or {}).get("originalFunctionCall") or {}) if c.name == project.CONFIRMATION else {}
        decided = await actions.decision(r, str(original.get("id") if original else c.id))
        if decided is None:
            raise RunStopped("A call the run held for approval has no approval recorded.")
        if decided["status"] == "pending":
            r.held.append(text(original.get("name") if original else c.name))
            raise _StillHeld
    parts = []
    for c in waiting:
        if c.name == project.CONFIRMATION:
            original = dict((c.args or {}).get("originalFunctionCall") or {})
            decided = await actions.decision(r, str(original.get("id")))
            assert decided is not None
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
        await r.hold()  # a step boundary, as before every call
        response = await actions.complete(r, d, c.id or "", args)
        await project.write(r.deps, r.run_id, project.tool_row(d.id, args, response))
        parts.append(types.Part(function_response=types.FunctionResponse(id=c.id, name=c.name, response=response)))
    return types.Content(role="user", parts=parts), None


async def _turn(runner: Runner, r: AdkRun, message: types.Content | None, invocation: str | None) -> Event | None:
    """One pass of ADK's runner, to its end or its next pause: the model's last answer
    without calls (None if there was none).

    The runner works in a task of its own. Stopped from outside (the process is being
    stopped, or the heartbeat found the run taken over), it is closed as a caller that
    stopped early: ADK then leaves the calls under way open, as a crash would, rather than
    sealing them with "aborted" answers the model would read and could act on (a call
    that may have happened, answered as aborted, would be asked for again). The session
    store refuses those answers too (sessions.ABORTED), so this holds even on an ADK that
    seals. Recovery resumes the invocation, and the action log answers those calls."""

    async def run() -> Event | None:
        last: Event | None = None
        async for ev in runner.run_async(
            user_id=USER, session_id=r.run_id, new_message=message, invocation_id=invocation
        ):
            if not (ev.content and ev.content.role == "model"):
                continue
            if project.calls(ev):
                # Its reasoning is recorded before its actions run, as in classic.
                await project.write(r.deps, r.run_id, project.model_row(ev, final=False))
            else:
                last = ev
        return last

    inner = asyncio.get_running_loop().create_task(run())
    try:
        return await asyncio.shield(inner)
    except asyncio.CancelledError:
        if not inner.done():
            inner.cancel(CLOSED_EARLY)
            with contextlib.suppress(BaseException):
                await inner
        raise


async def _drive(
    r: AdkRun,
    tools: list[OwnTool],
    service: PlatformSessionService,
    user: dict[str, Any],
    drv: Driver,
    run: dict[str, Any],
    message: types.Content | None,
    team: teams.Team | None = None,
) -> None:
    """Drives the run to its end or its next pause. `message`: the first message of a run with
    no events yet; None carries on from the stored session (_continuation)."""
    deps, run_id, spec = r.deps, r.run_id, r.spec
    contract = contract_of(spec)
    total_steps = len(spec.get("steps") or [])
    runner = _runner(r, tools, service, team)
    work = asyncio.current_task()
    assert work is not None
    lost = asyncio.Event()
    heartbeat = asyncio.get_running_loop().create_task(_heartbeat(deps, run_id, r.owner, lost, work))
    if run.get("resumable") and r.owner:
        _held[run_id] = work
    put_down = False
    invocation: str | None = None
    try:
        if message is None:
            try:
                message, invocation = await _continuation(r, await _events(service, run_id))
            except _StillHeld:
                await _pause(r, drv, await _events(service, run_id), user)
                return
        if team:
            await team.opened()
        while True:
            await r.hold()
            last = await _turn(runner, r, message, invocation)
            message = invocation = None
            history = await _events(service, run_id)
            if _waiting(history):
                await _pause(r, drv, history, user)
                return
            if team and not team.routed:
                await r.hold()  # cancelled while its last teammate was at work: that is how it ends
                status, result, why = await team.conclude(history)
                await _save_state(deps, run_id, _state(r, drv, history), r.owner)
                # As a team's run ends on classic: masked, and with no files of its own to build.
                result, why = (apply_dlp(x, spec) if x else x for x in (result, why))
                await finish(deps, run_id, status, result, why, _usage(r))
                if status == "completed":
                    await deps.audit(r.org_id, user, "Run completed", "run", run_id, {})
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
            # Whom to ask is a supervisor's own choice: it is not reminded of those it did not.
            untried = unused_actions(spec, messages) if looks_final and not team else []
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
                await _save_state(deps, run_id, _state(r, drv, await _events(service, run_id)), r.owner)
                await finish(deps, run_id, "completed", reply, None, _usage(r), spec)
                await deps.audit(r.org_id, user, "Run completed", "run", run_id, {})
                return
            message = types.Content(role="user", parts=[types.Part(text=note)])
            await _save_state(deps, run_id, _state(r, drv, history), r.owner)
    except Uncertain as u:
        # It may have happened, and cannot safely be repeated: a person is asked, or the run
        # fails closed (Decision 2), as in classic. The session already holds the call. Only
        # by the run's holder: a worker that lost it writes nothing more.
        heartbeat.cancel()
        try:
            await _save_state(deps, run_id, _state(r, drv, await _events(service, run_id)), r.owner)
            await _on_uncertain(
                deps, run, u.tool, u.call_id, u.args, u.error, _usage(r), approval=u.approval, owner=r.owner
            )
        except LeaseLost:
            log.warning("adk run %s: another worker took it over; this one stops", run_id)
    except Held:
        heartbeat.cancel()
        try:
            await _pause(r, drv, await _events(service, run_id), user)
        except LeaseLost:
            log.warning("adk run %s: another worker took it over; this one stops", run_id)
    except PutDown:
        put_down = True
    except LeaseLost:
        log.warning("adk run %s: another worker took it over; this one stops", run_id)
    except RunCancelled:
        # Stopped first: the lease is let go as the run ends, which the heartbeat would read as
        # the run taken over.
        heartbeat.cancel()
        await finish_cancelled(deps, run_id, _usage(r))
    except asyncio.CancelledError:
        if lost.is_set():
            # Stopped by its own heartbeat: the run is another worker's now. Nothing to undo.
            work.uncancel()
            log.warning("adk run %s: another worker took it over; this one stopped", run_id)
            return
        # Stopped from outside (the process is shutting down): handed back for recovery.
        if run.get("resumable") and r.owner:
            heartbeat.cancel()
            await _hand_back(deps, run_id, r.owner)
        raise
    except (RunStopped, LimitError) as e:
        with contextlib.suppress(LeaseLost):
            await _save_state(deps, run_id, _state(r, drv, await _events(service, run_id)), r.owner)
        await finish(deps, run_id, "failed", None, str(e), _usage(r))
    except Exception as e:  # noqa: BLE001
        log.exception("adk run failed run=%s", run_id)
        with contextlib.suppress(Exception):
            await _save_state(deps, run_id, _state(r, drv, await _events(service, run_id)), r.owner)
        await finish(deps, run_id, "failed", None, message_of(e), _usage(r))
    finally:
        heartbeat.cancel()
        if _held.get(run_id) is work:
            del _held[run_id]
        if put_down:
            with contextlib.suppress(asyncio.CancelledError):
                await heartbeat
            await _put_down(deps, run_id, _usage(r))


async def _carry_on(deps: Deps, run: dict[str, Any], user: dict[str, Any], owner: str | None) -> None:
    """Carries a claimed run on from its stored session (see the module's docstring)."""
    run_id = run["id"]
    transport.bind_run(run_id)
    try:
        r, tools, team = await _setup(deps, run, user, owner)
    except Exception as e:  # noqa: BLE001 - as classic: setup failures fail the run rather than strand it
        await finish(deps, run_id, "failed", None, message_of(e), NO_USAGE)
        return
    state = run["state"] if isinstance(run["state"], dict) else {}
    drv = _restore(r, state)
    service = PlatformSessionService(deps, owner)
    if await _events(service, run_id):
        await _drive(r, tools, service, user, drv, run, None, team)
        return
    await service.create_session(app_name=APP, user_id=USER, session_id=run_id)
    first = types.Content(role="user", parts=[types.Part(text=drv.first)])
    await _drive(r, tools, service, user, drv, run, first, team)


async def execute(deps: Deps, run: dict[str, Any], user: dict[str, Any], owner: str | None = None) -> None:
    """Drives a run advance() has claimed: a new run, or one carried on (recovery, an
    answered outcome check), from its stored session."""
    await _carry_on(deps, run, user, owner)


async def resume(deps: Deps, run: dict[str, Any], user: dict[str, Any], owner: str | None = None) -> None:
    """Carries on a run resume_after_approvals has claimed, once every approval is decided."""
    await _carry_on(deps, run, user, owner)
