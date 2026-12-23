"""What makes a run an evaluation, and why it cannot change anything outside.

An EvalSession is bound (a context variable) to the task that runs a case, so everything the
run starts inherits it: ADK's own tasks, a team's workers, a delegated agent. While one is
bound:

- an action that changes something outside the platform (app/tools/classes.py: effect
  "external", or an unrated tool) is never carried out. `handle` answers it on both runtimes,
  before any gate, preflight or runner; and `ToolDef.run` refuses it again underneath, so a
  path that forgot to ask still cannot do it (`refuse_external`);
- an action that waits for approval follows the case's decision, and nobody is asked;
- an outside agent (A2A) is not contacted (app/engine/swarm.py, app/tools/mcp_tools.py);
- each model call and each read of outside data is recorded (live) or served from the
  recording (recorded: nothing is contacted, and nothing is spent);
- a live model call is made only if it fits what is left of the spending limit.

The files an evaluation writes and the results it presents are real platform rows, marked as
the evaluation's (runs.eval_result_id). A run so marked refuses to advance without its session
(orchestrator.advance), so nothing (recovery, a later resume) can carry it on unguarded.
"""

import contextvars
import hashlib
import json
import re
from collections import defaultdict, deque
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from app.domain.mcp import AGENT_PREFIX
from app.domain.pricing import cost_of
from app.export.js import stringify
from app.tools.classes import class_of

#: The most a reply can use, and so what a live call sets aside before it is made.
REPLY_TOKENS = 8192
#: Set aside for one web search (it calls a model of its own).
SEARCH_USD = 0.05
FORMAT = 1

# As a person's rejection is told on both runtimes (orchestrator, app/adk/actions.py).
REJECTED = (
    "A reviewer rejected this action. Reason: {reason}. Do not retry it. Continue with the rest of the procedure "
    "and note in your deliverable that this step was not carried out."
)
SIMULATED = (
    "This is an evaluation, so the action was not carried out. Treat it as having succeeded and continue with the "
    "rest of the procedure."
)


class EvalStopped(Exception):
    """The evaluation cannot go on. `kind`: budget | outdated | cancelled."""

    kind = "stopped"


class OverBudget(EvalStopped):
    kind = "budget"


class Outdated(EvalStopped):
    """The agent asked for something its recording does not hold."""

    kind = "outdated"


class Unsafe(RuntimeError):
    """An action that reaches outside was about to be carried out in an evaluation."""


class Budget:
    """What a batch may spend, shared by its cases. Money is set aside before a call and
    settled after it, so calls made at the same time cannot spend the same dollar. One event
    loop and no await in between, so no lock."""

    def __init__(self, limit: float) -> None:
        self.limit = limit
        self.spent = 0.0
        self._held = 0.0

    @property
    def left(self) -> float:
        return self.limit - self.spent - self._held

    def hold(self, usd: float) -> float:
        if usd > self.left:
            raise OverBudget(
                f"The spending limit of ${self.limit:.2f} was reached: ${self.spent:.2f} is spent, and the next call "
                f"could cost up to ${usd:.2f}."
            )
        self._held += usd
        return usd

    def settle(self, held: float, spent: float) -> None:
        self._held = max(0.0, self._held - held)
        self.spent += spent


_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)


def _digest(tool: str, args: Any) -> str:
    """The same for the same read in another run or workspace: ids are masked, as in a model
    request's canonical form (app/llm/transport.py)."""
    body = json.dumps([tool, json.loads(stringify(args) or "null")], sort_keys=True, ensure_ascii=False)
    body = _UUID.sub("<uuid>", body)
    return "sha256:" + hashlib.sha256(body.encode()).hexdigest()


def plain(v: Any) -> Any:
    """A value as its recording keeps it, so a live run and its replay read the same thing."""
    return json.loads(stringify(v) or "null")


@dataclass
class Handled:
    """What an evaluation decided about a call. `approval`: a step to record first. `text`:
    the answer the model is given instead of carrying the call out; None carries it out."""

    approval: dict[str, Any] | None = None
    text: Any = None
    error: bool = False
    step: dict[str, Any] | None = None
    answered: bool = False


@dataclass
class EvalSession:
    result_id: str
    live: bool
    budget: Budget
    on_approval: str = "approve"
    approval_note: str = ""
    # The answers the case gives in place of an action's own: {tool id: text or JSON text}.
    answers: dict[str, Any] = field(default_factory=dict)
    recording: dict[str, Any] | None = None
    # Why the evaluation cannot go on: every later model call is refused for the same reason.
    stopped: EvalStopped | None = None
    spent: float = 0.0
    # What the run costs when live, also when it is replayed at no cost.
    run_cost: float = 0.0
    model_calls: int = 0
    models: list[dict[str, Any]] = field(default_factory=list)
    reads: list[dict[str, Any]] = field(default_factory=list)
    _model_queue: dict[str, deque[dict[str, Any]]] = field(default_factory=lambda: defaultdict(deque))
    _read_queue: dict[str, deque[dict[str, Any]]] = field(default_factory=lambda: defaultdict(deque))

    def __post_init__(self) -> None:
        if self.recording:
            for c in self.recording.get("models") or []:
                self._model_queue[c["request"]["canonical"]].append(c)
            for r in self.recording.get("reads") or []:
                self._read_queue[r["key"]].append(r)

    # ── stopping ──

    def stop(self, why: EvalStopped) -> EvalStopped:
        if self.stopped is None:
            self.stopped = why
        return self.stopped

    def go(self) -> None:
        """Raises if the evaluation was stopped: no later call may carry on past the reason."""
        if self.stopped is not None:
            raise self.stopped

    # ── the model ──

    def recorded_model(self, request: dict[str, Any]) -> dict[str, Any]:
        """The recorded answer to exactly this request, whatever order calls are made in."""
        self.go()
        queue = self._model_queue.get(request["canonical"])
        if not queue:
            raise self.stop(
                Outdated(
                    "The agent no longer asks its model what was recorded, so the recording cannot answer it. "
                    "Something it is told has changed since (its instructions, tools, skills, files or this case). "
                    f"Run the case live once to record it again. (Unrecorded request: {request.get('summary')}.)"
                )
            )
        call = queue.popleft()
        self.model_calls += 1
        self.run_cost += float(call.get("usd") or 0)
        return call

    def hold_for(self, model: str, system: str, messages: Any, tools: Any) -> float:
        """Sets aside the most a live model call should cost: its size at 3 bytes a token
        (more than English takes; bytes, as other scripts take more) and the longest reply."""
        self.go()
        size = len((system + (stringify(messages) or "") + (stringify(tools) or "")).encode("utf-8", "replace"))
        try:
            return self.budget.hold(cost_of(model, size // 3, REPLY_TOKENS, 0, 0))
        except OverBudget as e:
            raise self.stop(e) from None

    def spend(self, held: float, usd: float) -> None:
        self.budget.settle(held, usd)
        self.spent += usd
        self.run_cost += usd

    def keep_model(self, request: dict[str, Any], reply: Any, error: Any, usd: float) -> None:
        self.model_calls += 1
        # Copied now: an action may fill in the arguments of the reply it came from.
        self.models.append(plain({"request": request, "reply": reply, "error": error, "usd": usd}))

    # ── data read from outside ──

    async def read(self, tool: str, args: Any, live: Callable[[], Awaitable[Any]]) -> Any:
        """A read (effect "none"): the case's own answer, the recorded one, or the real one."""
        if tool in self.answers:
            return _given(self.answers[tool])
        key = _digest(tool, args)
        if not self.live:
            queue = self._read_queue.get(key)
            if not queue:
                raise self.stop(
                    Outdated(
                        f"The recording holds no answer for this use of {tool}. Run the case live once to record it "
                        "again."
                    )
                )
            r = queue.popleft()
            self.run_cost += float(r.get("usd") or 0)
            if r.get("error") is not None:
                raise RuntimeError(r["error"])
            return r["result"]
        self.go()
        held = 0.0
        if tool == "web_search":
            try:
                held = self.budget.hold(SEARCH_USD)
            except OverBudget as e:
                raise self.stop(e) from None
        before = self.spent
        entry: dict[str, Any] = {"tool": tool, "key": key, "result": None, "error": None}
        try:
            entry["result"] = plain(await live())
            return entry["result"]
        except Exception as e:
            from app.engine.context import message_of

            entry["error"] = message_of(e)
            raise
        finally:
            self.budget.settle(held, 0)
            self.reads.append({**entry, "usd": self.spent - before if tool == "web_search" else 0})

    def data(self) -> dict[str, Any]:
        """The recording of a live run."""
        return {"format": FORMAT, "models": self.models, "reads": self.reads}

    # ── actions ──

    def handle(self, d: Any, args: Any, gated: bool) -> Handled:
        """What happens to a call, decided before any gate, preflight or runner sees it."""
        out = Handled()
        if gated:
            rejected = self.on_approval == "reject"
            out.approval = {
                "kind": "approval",
                "tool": d.id,
                "title": f"{d.label} — {'rejected' if rejected else 'approved'} by the evaluation",
                "input": args,
                "output": {"evaluation": True, "comment": self.approval_note or None},
                "status": "rejected" if rejected else "approved",
            }
            if rejected:
                out.answered, out.error = True, True
                out.text = REJECTED.format(reason=self.approval_note or "not given")
                return out
        if _reaches_out(d.id):
            given = d.id in self.answers
            out.answered = True
            unasked = self.outside_agent(d.label) if d.id.startswith(AGENT_PREFIX) else SIMULATED
            out.text = _given(self.answers[d.id]) if given else unasked
            out.step = {
                "title": f"{d.label} — simulated, not carried out (evaluation)",
                # Only what the model was told: what it asked for must not vouch for its own figures.
                "output": {"evaluation": True, "simulated": True, "answer": out.text},
                "status": "skipped",
            }
        return out

    def outside_agent(self, name: str) -> str:
        """The answer given for an outside agent (A2A), which is not contacted."""
        for key in (f"a2a:{name}", "a2a"):
            if key in self.answers:
                v = self.answers[key]
                return v if isinstance(v, str) else stringify(v) or ""
        return f'This is an evaluation, so the outside agent "{name}" was not contacted.'


def _reaches_out(tool_id: str) -> bool:
    """Whether a call is never carried out in an evaluation: a change outside the platform, and
    any task for an outside agent, whatever it is said to do with it."""
    return class_of(tool_id).effect == "external" or tool_id.startswith(AGENT_PREFIX)


def _given(v: Any) -> Any:
    """An answer as the case gives it: JSON when it is written as an object or a list."""
    if isinstance(v, str) and v.strip()[:1] in ("{", "["):
        try:
            return json.loads(v)
        except ValueError:
            return v
    return v


_session: contextvars.ContextVar[EvalSession | None] = contextvars.ContextVar("eval_session", default=None)


def current() -> EvalSession | None:
    """The evaluation this task belongs to, or None (every ordinary run)."""
    return _session.get()


@contextmanager
def bound(s: EvalSession) -> Iterator[EvalSession]:
    token = _session.set(s)
    try:
        yield s
    finally:
        _session.reset(token)


def replaying() -> bool:
    s = _session.get()
    return s is not None and not s.live


def refuse_external(tool_id: str) -> None:
    """The backstop under every action: raises if one that reaches outside is about to be
    carried out in an evaluation, however it got here."""
    if _session.get() is not None and _reaches_out(tool_id):
        raise Unsafe(f"{tool_id} reaches outside the platform and is never carried out in an evaluation.")
