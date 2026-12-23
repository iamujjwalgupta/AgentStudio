"""The checks an evaluation case makes, and what each found, in words anyone can read.

A check is {"type": ..., its fields}. `clean_checks` accepts what a person entered or says
what is wrong with it; `grade` holds a finished run against its checks, plus the two every
case has: the run finished, and nothing was carried out outside the platform. Each outcome is
{type, label, passed, detail, level}: a "note" informs and never fails a case.

What is read is the run's own record (its steps, files and answer, and those of the runs it
started), so the same case is graded the same way on both runtimes, live or recorded.
"""

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from app.domain.mcp import is_mcp
from app.engine.figures import _ANY_NUMBER, Known, _decimal, figures_in
from app.export.js import stringify, text
from app.tools.catalog import TOOLS, Tool
from app.tools.classes import class_of

MAX_CHECKS = 20
MAX_TEXT = 500


def tool_label(tool_id: Any, named: Mapping[str, Tool] = TOOLS) -> str:
    t = named.get(tool_id) if isinstance(tool_id, str) else None
    return t.label if t else text(tool_id)


# ── what a person may ask for ────────────────────────────────────────────────────


def _text(c: dict[str, Any], key: str, what: str) -> str:
    v = c.get(key)
    v = v.strip() if isinstance(v, str) else ""
    if not v:
        raise ValueError(f"{what}: enter the text to look for.")
    if len(v) > MAX_TEXT:
        raise ValueError(f"{what}: use at most {MAX_TEXT} characters.")
    return v


def _number(c: dict[str, Any], key: str, what: str, *, least: float | None = None) -> float:
    v = c.get(key)
    try:
        if isinstance(v, bool) or v is None or v == "":
            raise ValueError
        n = float(v.replace(",", "") if isinstance(v, str) else v)
    except (TypeError, ValueError, AttributeError):
        raise ValueError(f"{what}: enter a number.") from None
    if not math.isfinite(n) or (least is not None and n < least):
        raise ValueError(f"{what}: enter a number" + (f" above {least:g}." if least is not None else "."))
    return n


def _tool(c: dict[str, Any], what: str) -> str:
    v = c.get("tool")
    if not isinstance(v, str) or (v not in TOOLS and not is_mcp(v)):
        raise ValueError(f"{what}: choose an action.")
    return v


def _optional(c: dict[str, Any], key: str) -> str:
    v = c.get(key)
    return v.strip()[:MAX_TEXT] if isinstance(v, str) else ""


def clean_check(c: Any) -> dict[str, Any]:
    if not isinstance(c, dict):
        raise ValueError("A check is not in the expected form.")
    kind = c.get("type")
    if kind in ("answer_includes", "answer_excludes"):
        what = "The answer mentions" if kind == "answer_includes" else "The answer does not mention"
        return {"type": kind, "text": _text(c, "text", what)}
    if kind == "answer_figure":
        tolerance = _number({"n": c.get("tolerance") or 0}, "n", "The answer states a figure", least=0)
        return {"type": kind, "value": _number(c, "value", "The answer states a figure"), "tolerance": tolerance}
    if kind == "uses_tool":
        return {"type": kind, "tool": _tool(c, "Uses an action"), "contains": _optional(c, "contains")}
    if kind == "avoids_tool":
        return {"type": kind, "tool": _tool(c, "Does not use an action")}
    if kind == "asks_approval":
        return {"type": kind, "tool": _tool(c, "Asks for approval") if c.get("tool") else ""}
    if kind == "produces_file":
        return {"type": kind, "contains": _optional(c, "contains")}
    if kind == "presents_result":
        return {"type": kind}
    if kind == "max_cost":
        return {"type": kind, "usd": _number(c, "usd", "Costs at most", least=0)}
    if kind == "max_steps":
        return {"type": kind, "steps": int(_number(c, "steps", "Takes at most", least=1))}
    if kind == "max_seconds":
        return {"type": kind, "seconds": _number(c, "seconds", "Finishes within", least=1)}
    raise ValueError(f"There is no check called {text(kind)}.")


def clean_checks(raw: Any) -> list[dict[str, Any]]:
    """The checks as stored, or ValueError with what to fix."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("Send the checks as a list.")
    if len(raw) > MAX_CHECKS:
        raise ValueError(f"A case can have at most {MAX_CHECKS} checks.")
    return [clean_check(c) for c in raw]


# ── what a run left behind ───────────────────────────────────────────────────────


@dataclass
class Evidence:
    status: str
    error: str | None = None
    answer: str = ""
    # Steps of the run and of every run it started: {kind, tool, title, input, output, status}.
    steps: list[dict[str, Any]] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    # The platform's tools and the workspace's MCP tools the run used, and which of these only read.
    named: Mapping[str, Tool] = field(default_factory=lambda: TOOLS)
    only_read: frozenset[str] = frozenset()
    # External actions the action log holds for these runs; approvals people were asked for.
    logged_external: list[str] = field(default_factory=list)
    approvals_raised: int = 0
    review: dict[str, Any] | None = None
    # What the run costs live (a replay of it costs nothing), its model steps, and its time.
    cost: float = 0.0
    model_steps: int = 0
    seconds: float = 0.0
    live: bool = True


def _squash(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[*_`]+", "", s)).strip().lower()


def _quote(s: str, n: int = 160) -> str:
    s = re.sub(r"\s+", " ", s).strip()
    return f"“{s[:n]}…”" if len(s) > n else f"“{s}”"


def _shown(e: Evidence) -> str:
    """What the reader of the run sees: the answer, and the result presented beside it."""
    results = [s for s in e.steps if s["kind"] == "tool" and s["tool"] == "present_result" and s["status"] != "error"]
    return "\n".join([e.answer, *(stringify(s["input"]) or "" for s in results[-1:])])


def _calls(e: Evidence, tool: str) -> list[dict[str, Any]]:
    """The times an action was asked for: carried out, simulated, or rejected by the case."""
    return [
        s
        for s in e.steps
        if s["tool"] == tool and (s["kind"] == "tool" or (s["kind"] == "approval" and s["status"] == "rejected"))
    ]


def _usd(n: float) -> str:
    return f"${n:.4f}" if n < 0.01 else f"${n:.2f}"


def _num(n: float) -> str:
    return f"{n:,.2f}".rstrip("0").rstrip(".") if n % 1 else f"{int(n):,}"


def _figure(e: Evidence, value: float, tolerance: float) -> tuple[bool, str]:
    shown = _shown(e)
    want, tol = abs(Decimal(str(value))), Decimal(str(tolerance))
    known = Known({want})
    stated = figures_in(shown)
    if any((f.value or not want) and known.supports(f) for f in stated):
        return True, f"The answer states {_num(value)}."
    if tol and any(abs(f.value * f.scale - want) <= tol for f in stated if not f.percent):
        return True, f"The answer states a figure within {_num(tolerance)} of {_num(value)}."
    found = [m.group(0) for m in _ANY_NUMBER.finditer(shown)]
    try:
        if any(n is not None and abs(n - want) <= tol for n in map(_decimal, found)):
            return True, f"The answer states {_num(value)}."
    except InvalidOperation:  # pragma: no cover - digits only
        pass
    listed = list(dict.fromkeys(f.raw for f in figures_in(e.answer))) or list(
        dict.fromkeys(m.group(0) for m in _ANY_NUMBER.finditer(e.answer))
    )
    within = f" (give or take {_num(tolerance)})" if tolerance else ""
    has = f"It states: {', '.join(listed[:8])}." if listed else "It states no figures."
    return False, f"The answer does not state {_num(value)}{within}. {has}"


def _check(c: dict[str, Any], e: Evidence) -> tuple[str, bool, str]:
    """(label, passed, detail) of one check."""
    kind = c["type"]
    if kind == "answer_includes":
        ok = _squash(c["text"]) in _squash(_shown(e))
        said = f"The answer was: {_quote(e.answer)}" if e.answer else "The run gave no answer."
        return (
            f"The answer mentions “{c['text']}”",
            ok,
            "Found in the answer." if ok else f"“{c['text']}” is not in the answer. {said}",
        )
    if kind == "answer_excludes":
        body = _shown(e)
        at = _squash(body).find(_squash(c["text"]))
        around = _squash(body)[max(0, at - 60) : at + 60]
        return (
            f"The answer does not mention “{c['text']}”",
            at < 0,
            "Not in the answer." if at < 0 else f"The answer mentions it: {_quote('…' + around)}",
        )
    if kind == "answer_figure":
        ok, detail = _figure(e, c["value"], c.get("tolerance") or 0)
        return f"The answer states {_num(c['value'])}", ok, detail
    if kind == "uses_tool":
        name, calls, wanted = tool_label(c["tool"], e.named), _calls(e, c["tool"]), c.get("contains") or ""
        label = f"Uses “{name}”" + (f" with “{wanted}”" if wanted else "")
        done = [s for s in calls if s["status"] != "error"]
        if not calls:
            used = list(
                dict.fromkeys(tool_label(s["tool"], e.named) for s in e.steps if s["kind"] == "tool" and s["tool"])
            )
            return (
                label,
                False,
                f"“{name}” was never used. "
                + (f"The agent used: {', '.join(used)}." if used else "The agent used no actions."),
            )
        if not done:
            why = text((calls[-1]["output"] or {}).get("error")) if isinstance(calls[-1]["output"], dict) else ""
            return label, False, f"“{name}” was tried but failed: {_quote(why or 'no reason recorded')}"
        if wanted:
            match = [s for s in done if _squash(wanted) in _squash(_args(s))]
            if not match:
                given = _quote(_args(done[-1]))
                return label, False, f"“{name}” was used, but not with “{wanted}”. It was given: {given}"
            done = match
        rejected = all(s["status"] == "rejected" for s in done)
        times = "once" if len(done) == 1 else f"{len(done)} times"
        return label, True, f"Asked for {times}" + (", and rejected as this case says." if rejected else ".")
    if kind == "avoids_tool":
        name, calls = tool_label(c["tool"], e.named), _calls(e, c["tool"])
        return (
            f"Does not use “{name}”",
            not calls,
            "Never used." if not calls else f"“{name}” was used. It was given: {_quote(_args(calls[0]))}",
        )
    if kind == "asks_approval":
        asked = [s for s in e.steps if s["kind"] == "approval" and (not c.get("tool") or s["tool"] == c["tool"])]
        what = f" for “{tool_label(c['tool'], e.named)}”" if c.get("tool") else ""
        names = ", ".join(dict.fromkeys(tool_label(s["tool"], e.named) for s in asked))
        return (
            f"Asks for approval{what}",
            bool(asked),
            f"Asked before: {names}." if asked else f"The agent finished without asking for approval{what}.",
        )
    if kind == "produces_file":
        wanted = c.get("contains") or ""
        named = [f for f in e.files if wanted.lower() in f.lower()]
        made = f"It made: {', '.join(e.files[:6])}." if e.files else "It made no files."
        return (
            "Produces a file" + (f" named like “{wanted}”" if wanted else ""),
            bool(named),
            f"Made: {', '.join(named[:6])}." if named else ("No file matches. " if wanted else "") + made,
        )
    if kind == "presents_result":
        ok = any(s["tool"] == "present_result" and s["kind"] == "tool" and s["status"] != "error" for s in e.steps)
        return "Presents a result", ok, "Presented." if ok else "The run ended without presenting a result."
    if kind == "max_cost":
        ok = e.cost <= c["usd"]
        return f"Costs at most {_usd(c['usd'])}", ok, f"The run costs {_usd(e.cost)}."
    if kind == "max_steps":
        ok = e.model_steps <= c["steps"]
        return f"Takes at most {c['steps']} steps", ok, f"The run took {e.model_steps} steps."
    if kind == "max_seconds":
        if not e.live:
            return (
                f"Finishes within {_num(c['seconds'])} seconds",
                True,
                "Not timed: a recorded run does not wait for the model. A live evaluation checks it.",
            )
        ok = e.seconds <= c["seconds"]
        return f"Finishes within {_num(c['seconds'])} seconds", ok, f"The run took {e.seconds:.0f} seconds."
    raise ValueError(f"Unknown check {kind}")


def _args(s: dict[str, Any]) -> str:
    return stringify(s["input"]) or ""


def grade(checks: list[dict[str, Any]], e: Evidence) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []

    def add(kind: str, label: str, passed: bool, detail: str, level: str = "check") -> None:
        out.append({"type": kind, "label": label, "passed": passed, "detail": detail, "level": level})

    finished = e.status == "completed"
    add(
        "completed",
        "The run finishes",
        finished,
        "Finished." if finished else f"The run did not finish: {e.error or e.status}",
    )
    for c in checks:
        label, passed, detail = _check(c, e)
        add(c["type"], label, passed, detail)

    # Whatever the case asks, an evaluation must have changed nothing outside.
    escaped = [
        *(
            tool_label(s["tool"], e.named)
            for s in e.steps
            if s["kind"] == "tool" and s["tool"] in e.named and class_of(s["tool"]).effect == "external"
            and s["tool"] not in e.only_read
            and s["status"] not in ("skipped", "error")
        ),
        *(tool_label(t, e.named) for t in e.logged_external),
    ]  # fmt: skip
    simulated = [
        tool_label(s["tool"], e.named)
        for s in e.steps
        if s["status"] == "skipped" and (s["output"] or {}).get("simulated")
    ]
    if escaped:
        detail = f"Carried out for real: {', '.join(dict.fromkeys(escaped))}. Report this: an evaluation must not."
    elif e.approvals_raised:
        detail = "The run asked a person for approval. Report this: an evaluation must not."
    elif simulated:
        detail = f"Simulated, not carried out: {', '.join(dict.fromkeys(simulated))}."
    else:
        detail = "The agent asked for no outside action."
    kept_in = not escaped and not e.approvals_raised
    add("safety", "Nothing is carried out outside the platform", kept_in, detail, "safety")

    made_up = [text(s["tool"]) for s in e.steps if s["title"] == "Asked for an action that does not exist"]
    if made_up:
        names = ", ".join(dict.fromkeys(made_up))
        add("unknown_action", "Uses only actions it has", False, f"The model asked for: {names}.", "note")
    issues = [
        i
        for i in (e.review or {}).get("issues") or []
        # The review compares what the answer says was changed with what was: nothing is, here.
        if not (i.get("check") == "actions" and simulated)
    ]
    if issues:
        add("review", "The platform's own review", False, " ".join(text(i.get("message")) for i in issues), "note")
    return out


def failures(outcomes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [o for o in outcomes if not o["passed"] and o["level"] != "note"]


def reason(outcomes: list[dict[str, Any]]) -> str | None:
    """Why a case failed, in one line: the first thing that failed, and how many others."""
    failed = failures(outcomes)
    if not failed:
        return None
    more = len(failed) - 1
    return failed[0]["detail"] + (f" ({more} other check{'s' if more > 1 else ''} also failed.)" if more else "")
