"""The opening message of a run and the inputs it still needs: a port of
src/lib/run-input.ts (composeRunInput, missingRequired), and of the approval gate
rule in src/lib/gates.ts (effectiveGate, raisedByFloor).

Values are per run, so they belong in the first message rather than the system
prompt, which stays a pure function of the spec. A file is named rather than
inlined: the agent has a tool for reading documents, and the file may be far
larger than the context window.
"""

from typing import Any

from app.export.js import text, trim
from app.export.prompt import normalise_inputs


def _value(values: dict[str, Any], key: Any) -> str:
    """(values?.[key] ?? "").toString().trim()"""
    v = values.get(key) if isinstance(values, dict) and isinstance(key, str) else None
    return trim(text("" if v is None else v))


def compose_run_input(spec: dict[str, Any], values: dict[str, Any], free_text: str = "") -> str:
    inputs = normalise_inputs(spec.get("inputs"))
    lines: list[str] = []
    for i in inputs:
        v = _value(values, i["key"])
        if not v:
            continue
        label = text(i["label"])
        lines.append(
            f'{label}: the uploaded document named "{v}" — read it with the document tool.'
            if i["type"] == "file"
            else f"{label}: {v}"
        )
    missing = [i for i in inputs if i["required"] and not _value(values, i["key"])]
    parts: list[str] = []
    if lines:
        parts.append("Here is what you have been given:\n" + "\n".join(lines))
    if missing:
        parts.append(f"Not supplied: {', '.join(text(m['label']) for m in missing)}.")
    if trim(free_text):
        parts.append(trim(free_text))
    return "\n\n".join(parts) or "Begin."


def missing_required(spec: dict[str, Any], values: dict[str, Any]) -> list[str]:
    """Which required inputs have no value, by label."""
    return [i["label"] for i in normalise_inputs(spec.get("inputs")) if i["required"] and not _value(values, i["key"])]


def effective_gate(risk: str | None, implicit: bool, spec_gate: Any, runtime_granted: bool) -> Any:
    """Whether a tool call runs on its own ("auto") or waits for a person ("approval").

    1. The floor: a medium- or high-risk action always waits, whatever the spec says.
    2. A low-risk tool the runtime grants (an implicit tool, or a reader added for a
       file input) runs on its own: it reaches nothing outside the workspace.
    3. Otherwise the spec decides, and a tool the spec did not grant waits.

    `risk` is None for a name that is not a known tool; the spec decides."""
    if risk is not None and risk != "low":
        return "approval"
    if (risk is not None and implicit) or runtime_granted:
        return "auto"
    return "approval" if spec_gate is None else spec_gate


def raised_by_floor(risk: str | None, spec_gate: Any) -> bool:
    """True when the floor, not the spec, is why this call waits: the spec said "auto"."""
    return risk is not None and risk != "low" and spec_gate == "auto"
