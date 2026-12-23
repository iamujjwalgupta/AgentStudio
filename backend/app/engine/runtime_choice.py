"""Which runtime an agent version runs on, and whether that runtime may run here.

A published spec may say `"runtime": "adk"` (ADR-002 §2.2); absent or "classic" means the
platform's own engine. ADK runs only where ADK_RUNTIME_ENABLED is set: off by default, so
installing ADK (Phase 1a) puts no agent on it. The same setting is the kill switch for
later phases: turned off, no new ADK run starts and no paused one resumes
(docs/adr/evidence/phase-1a-plan.md, WS3).
"""

from typing import Any

from app.export.js import truthy

CLASSIC = "classic"
ADK = "adk"
RUNTIMES = (CLASSIC, ADK)

ADK_OFF = (
    "This agent is set to run on ADK, which is not enabled here. Publish it again without the ADK runtime to run it."
)


def runtime_of(spec: Any) -> str:
    """The runtime a spec asks for: "classic" when it names none."""
    value = spec.get("runtime") if isinstance(spec, dict) else None
    return CLASSIC if value in (None, "", CLASSIC) else str(value)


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
