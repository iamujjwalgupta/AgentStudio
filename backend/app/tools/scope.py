"""The tools one run has beside the platform's own: the MCP tools an admin approved and its agent
was given. Kept in a context variable, so everything the run starts (ADK's own tasks included)
sees them, and nothing outside the run does. A delegated agent's run has a scope of its own.

Imports nothing of the platform, so the classes and the registry can both read it.
"""

import functools
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any


@dataclass
class RunTools:
    # By tool id: its definition (registry.ToolDef) and its class (classes.ToolClass).
    defs: dict[str, Any] = field(default_factory=dict)
    classes: dict[str, Any] = field(default_factory=dict)
    # MCP servers this run has spoken to, by connection id.
    servers: dict[str, Any] = field(default_factory=dict)


_current: ContextVar[RunTools | None] = ContextVar("run_tools", default=None)


def current() -> RunTools | None:
    return _current.get()


def with_own_tools[**P, R](work: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
    """For whatever drives a run: its own tools from here to its end, and no other run's."""

    @functools.wraps(work)
    async def scoped(*args: P.args, **kwargs: P.kwargs) -> R:
        mine = RunTools()
        token = _current.set(mine)
        try:
            return await work(*args, **kwargs)
        finally:
            _current.reset(token)
            for server in mine.servers.values():
                await server.close()

    return scoped
