"""Which runtime an agent version runs on, and whether that runtime may run here.

A published spec may say `"runtime": "adk"` (ADR-002 §2.2); absent or "classic" means the
platform's own engine. What a stored spec means never changes: an agent that exists moves to ADK
only when someone moves it (app/repositories/runtime_move.py).

ADK runs only where ADK_RUNTIME_ENABLED is set, off by default. Where it is on, it is what new
agents start on (DEFAULT_RUNTIME, starting_runtime). The same setting is the kill switch. Turned off:
- a new run of an agent set to ADK runs on Classic instead, and says so (`fallen_back`), unless
  only ADK can run it;
- a run that had begun on ADK is not carried on: its session is ADK's, so it ends with the reason.
"""

from typing import Any

from app.domain.mcp import is_mcp
from app.export.js import text, truthy

CLASSIC = "classic"
ADK = "adk"
RUNTIMES = (CLASSIC, ADK)

#: What a spec that names no runtime runs on. Never ADK: an agent moves only when its own spec
#: says so. The tests set it, to run every test on ADK
#: (TEST_RUNTIME=adk, tests/conftest.py).
UNNAMED = CLASSIC

ADK_OFF = (
    "This agent is set to run on ADK, which is not enabled here. Publish it again without the ADK runtime to run it."
)


def runtime_of(spec: Any) -> str:
    """The runtime a spec asks for: "classic" when it names none."""
    value = spec.get("runtime") if isinstance(spec, dict) else None
    return UNNAMED if value in (None, "") else str(value)


ON_ADK_ONLY = "{name} is an outside agent from Connections, which a team can use only when it runs on ADK."

ADK_NOT_HERE = (
    "ADK is not enabled in this installation, so an agent cannot be switched to it here. Keep it on the classic "
    "runtime."
)


def team_of(spec: Any) -> dict[str, Any] | None:
    """The team a spec asks for, when it is switched on and has anyone in it: its workers, and how
    they work together ("parallel", "sequential" or "router")."""
    swarm = spec.get("swarm") if isinstance(spec, dict) else None
    workers = swarm.get("workers") if isinstance(swarm, dict) else None
    if not isinstance(swarm, dict) or not truthy(swarm.get("enabled")) or not isinstance(workers, list):
        return None
    workers = [w for w in workers if isinstance(w, dict)]
    how = swarm.get("strategy")
    return (
        {**swarm, "workers": workers, "strategy": how if how in ("parallel", "sequential") else "router"}
        if workers
        else None
    )


def switch_problem(spec: Any, before: Any, adk_enabled: bool) -> str | None:
    """Why a draft may not be saved with the runtime it names, or None when it may. A runtime
    that does not exist is refused; ADK only where it is enabled, unless the draft already ran
    on ADK (it can still be edited, or switched back to classic)."""
    runtime = runtime_of(spec)
    if runtime == CLASSIC:
        return None
    if runtime not in RUNTIMES:
        return f'The runtime "{runtime}" does not exist. Use "classic", or leave it out.'
    if not adk_enabled and runtime_of(before) != ADK:
        return ADK_NOT_HERE
    return None


def classic_problem(spec: Any) -> str | None:
    """Why Classic cannot run a spec, or None when it can. The one thing only ADK does is ask an
    outside agent an admin approved as a member of a team."""
    for w in (team_of(spec) or {}).get("workers") or []:
        if is_mcp(w.get("toolId")):
            return ON_ADK_ONLY.format(name=text(w.get("name")))
    return None


def starting_runtime(settings: Any) -> str:
    """The runtime a new agent starts on: ADK where it is enabled, unless DEFAULT_RUNTIME says
    otherwise."""
    return ADK if settings.adk_runtime_enabled and settings.default_runtime == ADK else CLASSIC


def started(spec: Any, settings: Any) -> Any:
    """A new agent's spec, on the runtime new agents start on when it names none."""
    if starting_runtime(settings) != ADK or not isinstance(spec, dict) or spec.get("runtime"):
        return spec
    return {**spec, "runtime": ADK}


def fallen_back(spec: dict[str, Any], adk_enabled: bool) -> dict[str, Any]:
    """What a run starting now works from: its agent's spec, or, for an agent on ADK while ADK is
    switched off, the same spec on Classic, marked. The run keeps to it to its end."""
    if adk_enabled or runtime_of(spec) != ADK or classic_problem(spec):
        return spec
    return {**spec, "runtime": CLASSIC, "runtimeFallback": True}


def runtime_problem(spec: Any, adk_enabled: bool) -> str | None:
    """Why a spec cannot run here, or None when it can."""
    runtime = runtime_of(spec)
    if runtime == CLASSIC:
        return None
    if runtime not in RUNTIMES:
        return f'The runtime "{runtime}" does not exist. Use "classic", or leave it out.'
    if not adk_enabled:
        return ADK_OFF
    return None
