"""What one ADK run shares between its model adapter, its tools and its driver."""

import asyncio
import math
from dataclasses import dataclass, field
from typing import Any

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
    tok: dict[str, int] = field(default_factory=lambda: {"in": 0, "out": 0, "cache_read": 0, "cache_write": 0})
    model_used: str = ""
    # Tools run one at a time, in the order the model asked for them, as in classic: a
    # later call (write_file's figures check) reads the steps of the earlier ones.
    tool_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    last_failure: str = ""
    same_failures: int = 0
    # The ADK system instruction differed from the platform's (recorded, for the report).
    instruction_drift: str | None = None
    # Spike 2. How a gated call pauses the run: ADK's tool confirmation, or the fallback (a
    # long-running call the platform answers). Fixed for a run at its first pause.
    approval: str = "confirmation"
    dry_run: bool = False
    # Gated actions held in this pass (for the approvers' notice).
    held: list[str] = field(default_factory=list)


class RunStopped(Exception):
    """Ends an ADK run as failed, with classic's message."""
