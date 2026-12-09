"""The projector: an ADK run's events as the platform's run records.

The only writer of an ADK run's steps, with classic's step kinds and titles, so the run
page reads an ADK run exactly as a classic one (ADR-002 §2.8):

    a model turn with text    -> a "model" step: "Reasoning", or "Deliverable" for the final answer
    a function call + response -> a "tool" step: the action's label, input, output or error

`rows(events)` is a pure function of the event stream (Spike 1, G3: the same stream gives
the same rows). The run records the same rows live, one at a time as they happen, through
the helpers here: tool steps as each action finishes (a later action reads them), model
steps as each reply arrives.
"""

from typing import Any

from google.adk.events import Event

from app.engine.orchestrator import NO_FINAL_ANSWER, add_step
from app.export.js import text, trim


def tool_row(name: str, args: Any, response: dict[str, Any]) -> dict[str, Any]:
    step = response.get("_step") or {}
    ok = "error" not in response
    return {
        "kind": "tool",
        "tool": name,
        "title": step.get("title") or name,
        "input": step.get("input", args),
        "output": response.get("result") if ok else {"error": response.get("_message", response.get("error"))},
        "status": "ok" if ok else "error",
        "duration_ms": step.get("ms") or 0,
    }


def reply_text(event: Event) -> str:
    """The model's answer in an event, as classic reads it (text parts, not thoughts)."""
    parts = event.content.parts if event.content else None
    return trim("\n".join(text(p.text) for p in parts or [] if p.text and not p.thought))


def calls(event: Event) -> list[Any]:
    parts = event.content.parts if event.content else None
    return [p.function_call for p in parts or [] if p.function_call]


def meta(event: Event) -> dict[str, Any]:
    m = (event.custom_metadata or {}).get("platform")
    return m if isinstance(m, dict) else {}


def model_row(event: Event, final: bool) -> dict[str, Any] | None:
    """A model turn's step: "Reasoning" while work goes on, "Deliverable" for the answer
    the run ends with. None when the turn has no text."""
    reply = reply_text(event)
    if not reply:
        return None
    return {
        "kind": "model",
        "title": "Deliverable" if final and not calls(event) else "Reasoning",
        "output": {"text": reply},
        "duration_ms": meta(event).get("ms") or 0,
    }


def no_answer_row() -> dict[str, Any]:
    return {"kind": "model", "title": "Deliverable", "output": {"text": NO_FINAL_ANSWER}}


def _is_model(e: Event) -> bool:
    return bool(e.content and e.content.role == "model")


def rows(events: list[Event]) -> list[dict[str, Any]]:
    """Every step of a run, from its events alone. A model turn without calls is final
    unless the platform spoke after it (a nudge or a check sends the agent back to work)."""
    out: list[dict[str, Any]] = []
    made = False
    for i, e in enumerate(events):
        if _is_model(e):
            final = not calls(e) and not any(
                x.content and x.content.role == "user" and not _responses(x) for x in events[i + 1 :]
            )
            row = model_row(e, final)
            if row:
                out.append(row)
            elif final and meta(e).get("grace") and made:
                out.append(no_answer_row())
            # A tool's step is recorded when it finishes: in the response event that follows.
            continue
        for fr in _responses(e):
            response = dict(fr.response or {})
            out.append(tool_row(fr.name or "", _args_of(events[:i], fr.id), response))
            if fr.name in ("write_file", "present_result") and "error" not in response:
                made = True
    return out


def _responses(e: Event) -> list[Any]:
    parts = e.content.parts if e.content else None
    return [p.function_response for p in parts or [] if p.function_response]


def _args_of(before: list[Event], call_id: str | None) -> Any:
    for e in reversed(before):
        for c in calls(e):
            if c.id == call_id:
                return dict(c.args or {})
    return None


async def write(deps: Any, run_id: str, row: dict[str, Any] | None) -> None:
    if row:
        await add_step(deps, run_id, **row)
