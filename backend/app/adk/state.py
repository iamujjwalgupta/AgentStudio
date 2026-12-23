"""What one ADK run shares between its model adapter, its tools and its driver."""

import asyncio
import math
from dataclasses import dataclass, field
from typing import Any

from app.engine.actions import ActionUncertain
from app.engine.context import Deps, ToolContext
from app.llm.access import Access


@dataclass
class AdkRun:
    deps: Deps
    run_id: str
    org_id: str
    agent_id: str
    started_by: str | None
    spec: dict[str, Any]
    engine: str
    access: Access
    ctx: ToolContext
    system: str
    max_steps: float = math.nan
    # Classic's counters and flags (app/engine/orchestrator.py advance), kept the same way.
    steps: int = 0
    budget_warned: bool = False
    budget_exhausted: bool = False
    # Notes the platform added to the conversation: (number of messages when added, text).
    # Classic appends them to the message the model reads next; they stay there.
    notes: list[tuple[int, str]] = field(default_factory=list)
    model_used: str = ""
    # Tools run one at a time, in the order the model asked for them, as in classic: a
    # later call (write_file's figures check) reads the steps of the earlier ones.
    tool_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    last_failure: str = ""
    same_failures: int = 0
    # Calls to actions that do not exist (app/adk/governance.py): the third ends the run.
    unknown_calls: int = 0
    # Why the run must stop, set where ADK would not pass an error on as it is (a plugin's
    # callback): the run stops at its next step boundary with these words (RunStopped).
    stopping: str | None = None
    # The ADK system instruction differed from the platform's (recorded, for the report).
    instruction_drift: str | None = None
    # How a gated call pauses the run: ADK's tool confirmation, or the fallback (a
    # long-running call the platform answers). Fixed for a run at its first pause.
    approval: str = "confirmation"
    dry_run: bool = False
    # Gated actions held in this pass (for the approvers' notice).
    held: list[str] = field(default_factory=list)
    # Runs this one started that have not ended, when it has to wait for them (Held).
    waiting_on: list[str] = field(default_factory=list)
    # This worker's claim on the run (runs.lease_owner): checked before every model call,
    # every tool call, every saved event and every save, as in classic.
    owner: str | None = None
    # Side-effecting calls go through the action log (app/engine/actions.py).
    log_actions: bool = True

    async def hold(self) -> None:
        """A step boundary: renews the lease while this worker still holds the run (else
        LeaseLost), and stops a run someone cancelled (RunCancelled)."""
        if self.owner:
            from app.engine.orchestrator import _hold

            await _hold(self.deps, self.run_id, self.owner)
        if self.stopping:
            raise RunStopped(self.stopping)


class RunStopped(Exception):
    """Ends an ADK run as failed, with classic's message."""


class Interrupted(BaseException):  # noqa: N818 - not an error: the run stops where it is
    """Stops an ADK run where it is, to be carried on later from its stored session. A
    BaseException, as a crash is: ADK records an Exception raised by a tool as the
    invocation's failure (an error event), after which the invocation cannot be resumed."""


class PutDown(Interrupted):
    """A call that cannot finish yet (actions.NotYet: a child run held by another worker):
    the run is put down for recovery to take up again."""


class Held(Interrupted):
    """A call whose answer waits for a person: a run it started has not ended (AdkRun.waiting_on),
    or a team's own hand-over waits for approval (AdkRun.held). The run pauses, and makes the call
    again when it is carried on."""


class Uncertain(Interrupted):
    """A call that may already have happened and cannot safely be repeated (ActionUncertain),
    with what the run needs to ask about it: the run is held for an outcome check, or fails
    closed, as in classic (orchestrator._on_uncertain)."""

    def __init__(
        self, e: ActionUncertain, tool: str, call_id: str, args: Any, approval: dict[str, Any] | None = None
    ) -> None:
        super().__init__(str(e))
        self.error = e
        self.tool = tool
        self.call_id = call_id
        self.args = args
        self.approval = approval
