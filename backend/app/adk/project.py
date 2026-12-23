"""The projector: an ADK run's events as the platform's run records.

The only writer of an ADK run's steps, with classic's step kinds and titles, so the run
page reads an ADK run exactly as a classic one (ADR-002 §2.8):

    a model turn with text    -> a "model" step: "Reasoning", or "Deliverable" for the final answer
    a function call + response -> a "tool" step: the action's label, input, output or error
    a gated call held          -> an "approval" step, pending (Spike 2)
    its decision               -> "approved and executed" (a tool step) or "rejected" (an approval step)

`rows(events)` is a pure function of the event stream (Spike 1, G3: the same stream gives
the same rows). The run records the same rows live, one at a time as they happen, through
the helpers here: tool steps as each action finishes (a later action reads them), model
steps as each reply arrives.
"""

from typing import Any

from google.adk.events import Event

from app.engine.orchestrator import NO_FINAL_ANSWER, add_step
from app.export.js import text, trim
from app.tools.registry import tool_by_id

CONFIRMATION = "adk_request_confirmation"


def pending_row(name: str, label: str, args: Any) -> dict[str, Any]:
    """A gated call held for a person, as classic records it."""
    return {
        "kind": "approval",
        "tool": name,
        "title": f"{label} — waiting for approval",
        "input": args,
        "status": "pending",
    }


def tool_row(name: str, args: Any, response: dict[str, Any]) -> dict[str, Any]:
    step = response.get("_step") or {}
    if step.get("kind") == "approval":  # a rejection, as classic records it
        return {
            "kind": "approval",
            "tool": name,
            "title": step["title"],
            "input": step.get("input", args),
            "output": step.get("output"),
            "status": step["status"],
        }
    ok = "error" not in response
    return {
        "kind": "tool",
        "tool": name,
        "title": step.get("title") or name,
        "input": step.get("input", args),
        # An answer from the action log is recorded as classic records it ({"recorded": ...}).
        "output": (step["output"] if "output" in step else response.get("result"))
        if ok
        else {"error": response.get("_message", response.get("error"))},
        # A rehearsal's action is "skipped", as classic records it.
        "status": (step.get("status") or "ok") if ok else "error",
        "duration_ms": step.get("ms") or 0,
        **({"flags": step["flags"]} if step.get("flags") else {}),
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


def _held(e: Event) -> list[Any]:
    """The gated calls of a model turn that wait for a person as long-running calls (the
    fallback mechanism): no response until the platform answers them."""
    ids = e.long_running_tool_ids or set()
    return [c for c in calls(e) if c.id in ids and c.name != CONFIRMATION]


def _held_row(c: Any) -> dict[str, Any]:
    d = tool_by_id(c.name or "")
    return pending_row(c.name or "", d.label if d else c.name or "", dict(c.args or {}))


def rows(events: list[Event]) -> list[dict[str, Any]]:
    """Every step of a run, from its events alone. A model turn without calls is final
    unless the platform spoke after it (a nudge or a check sends the agent back to work)."""
    out: list[dict[str, Any]] = []
    made = False
    for i, e in enumerate(events):
        if _is_model(e):
            final = not calls(e) and not any(_spoke(x) for x in events[i + 1 :])
            row = model_row(e, final)
            if row:
                out.append(row)
            elif final and meta(e).get("grace") and made:
                out.append(no_answer_row())
            # A tool's step is recorded when it finishes: in the response event that follows.
            # A call held as long-running has none yet: its step is recorded where it is held.
            nxt = events[i + 1] if i + 1 < len(events) else None
            if _held(e) and not (nxt and nxt.author != "user" and _responses(nxt)):
                out.extend(_held_row(c) for c in _held(e))
            continue
        responses = _responses(e)
        before = events[i - 1] if i else None
        if e.author != "user" and before is not None and _is_model(before) and _held(before):
            # Tools run in the order they were called; a held call's step sits in that order.
            by_id = {fr.id: fr for fr in responses}
            held = {c.id for c in _held(before)}
            for c in calls(before):
                if c.id in by_id:
                    made = _add(out, by_id[c.id], events[:i]) or made
                elif c.id in held:
                    out.append(_held_row(c))
            continue
        for fr in responses:
            made = _add(out, fr, events[:i]) or made
    return out


def _add(out: list[dict[str, Any]], fr: Any, before: list[Event]) -> bool:
    """A tool step from its response; True when it made a file or the result."""
    response = dict(fr.response or {})
    if "_pending" in response:  # held for a person: the step records the hold
        d = tool_by_id(fr.name or "")
        out.append(pending_row(fr.name or "", d.label if d else fr.name or "", _args_of(before, fr.id)))
        return False
    out.append(tool_row(fr.name or "", _args_of(before, fr.id), response))
    return fr.name in ("write_file", "present_result") and "error" not in response


def _spoke(e: Event) -> bool:
    """The platform wrote to the agent (a nudge, a check): a user turn that answers no call."""
    parts = (e.content.parts if e.content else None) or []
    return bool(e.content and e.content.role == "user" and parts and not any(p.function_response for p in parts))


def _responses(e: Event) -> list[Any]:
    """The tool responses in an event, without ADK's own confirmation answers."""
    parts = e.content.parts if e.content else None
    return [
        p.function_response for p in parts or [] if p.function_response and p.function_response.name != CONFIRMATION
    ]


def _args_of(before: list[Event], call_id: str | None) -> Any:
    for e in reversed(before):
        for c in calls(e):
            if c.id == call_id:
                return dict(c.args or {})
    return None


async def write(deps: Any, run_id: str, row: dict[str, Any] | None) -> None:
    if row:
        await add_step(deps, run_id, **row)
