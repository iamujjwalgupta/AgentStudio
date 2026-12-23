"""Does a completed run's output agree with its own records?

Phase 0 found a run whose outputs disagreed with each other and with what it did: a
dashboard with typed totals, a "checked" file that left out nothing while the answer
said 15 lines were removed. Each output was produced separately, and nothing compared
them. This compares them with the run's records (its queries, the files it wrote and
the changes its approved actions made) when the run completes:

- figures: every figure in the answer and in files the agent wrote is one its data
  returned; no dashboard figure was typed in;
- copies: where a corrected copy of a file was made, any number of lines the answer or
  the dashboard says were removed is the number the copy left out, and a table of
  removed lines lists the same rows;
- actions: any number of records the answer or the dashboard says were held, updated
  or changed is the number the approved actions actually changed.

A run with an issue is still completed, but marked "needs review": its outputs cannot
be trusted until a person has looked. The result is stored on runs.review.

The claims are read from the answer's words ("15 lines removed", "12 invoices placed on
hold") and from dashboard figures and tables named for removals or holds. That reading
is deliberately narrow: what it does not recognise is not checked, rather than guessed.
"""

import re
from datetime import UTC, datetime
from typing import Any

from app.domain.output import contract_of, missing_parts
from app.engine.figures import Known, queries_data, typed_in_query, untraced, untraced_in
from app.export.js import text
from app.security import untrusted

# A count stands alone: not the tail of an amount ("₹4,14,915.31, Row 103" is not "31 rows").
_NUM = r"(?<![\d.,])(\d{1,3}(?:,\d{2,3})+|\d+)(?!\d|[.,]\d)"
# "Row 103" names a row; "3 rows" counts them.
_LINES = r"(?:lines?|rows?|entries|records)\b(?!\s*\d)"
_REMOVED = r"(?:removed|dropped|excluded|taken out|left out|struck out)"
_RECORDS = r"(?:invoices?|records?|rows?|items?|entries|lines?)\b(?!\s*\d)"
_CHANGED = r"(?:held|on (?:payment )?hold|placed on (?:payment )?hold|put on (?:payment )?hold|updated|changed)"
# No other number between a count and what it says happened: in "131 rows kept, exactly
# 14 rows dropped" only 14 were dropped.
_REMOVED_CLAIMS = [
    re.compile(rf"{_NUM}\s+{_LINES}[^.\n\d]{{0,60}}?\b{_REMOVED}", re.I),
    re.compile(rf"\b{_REMOVED}\b[^\d\n]{{0,25}}{_NUM}\s+{_LINES}", re.I),
]
_CHANGED_CLAIMS = [
    re.compile(rf"{_NUM}\s+{_RECORDS}[^.\n\d]{{0,60}}?\b{_CHANGED}", re.I),
    re.compile(rf"\b(?:holds?|held|updated|changed)\b[^\d\n]{{0,30}}{_NUM}\s+{_RECORDS}", re.I),
]
_REMOVED_LABEL = re.compile(r"remov|drop|exclu|taken out|left out", re.I)
_CHANGED_LABEL = re.compile(r"\bhold|\bheld|updated|changed", re.I)
WRITE_TOOLS = frozenset({"sql_execute"})


def claims(text_: str, patterns: list[re.Pattern[str]]) -> set[int]:
    out = set()
    for p in patterns:
        for m in p.finditer(text_ or ""):
            out.add(int(m.group(1).replace(",", "")))
    return out


def _md(s: str) -> str:
    """Markdown emphasis out of the way: "**Removed:** 15 lines" reads as "Removed: 15 lines"."""
    return re.sub(r"[*_`]+", "", s or "")


def _figure_count(k: dict[str, Any]) -> int | None:
    v = k.get("value")
    if k.get("format") in ("currency", "percent") or isinstance(v, bool):
        return None
    try:
        f = float(text(v))
    except ValueError:
        return None
    return int(f) if f.is_integer() else None


async def review_run(deps: Any, run_id: str, output: str | None = None) -> dict[str, Any]:
    """The review of a run from its records. `output` is the final answer when it is not
    stored yet (the review is saved with the run's completion, never after it)."""
    run = await deps.one("select output, state, spec, input, inputs from runs where id = cast(:r as uuid)", r=run_id)
    if not run:
        return {"status": "passed", "issues": [], "checked": []}
    spec = run["spec"] if isinstance(run["spec"], dict) else {}
    answer = _md(text(output if output is not None else run["output"] or ""))
    steps = await deps.q(
        """select idx, kind, tool, title, input, output, status, flags from run_steps
            where run_id = cast(:r as uuid) order by idx""",
        r=run_id,
    )
    ok_tools = [s for s in steps if s["kind"] == "tool" and (s["status"] or "") != "error"]
    results = [s for s in ok_tools if s["tool"] == "present_result"]
    shown = results[-1]["input"] if results and isinstance(results[-1]["input"], dict) else {}
    issues: list[dict[str, str]] = []
    checked: list[str] = []

    def issue(check: str, message: str) -> None:
        issues.append({"check": check, "message": message})

    # ── deliverables: what the agent's output contract declares (app/domain/output.py) ──
    contract = contract_of(spec)
    if contract.required:
        checked.append("deliverables")
        built = [
            text(r["name"])
            for r in await deps.q(
                "select name from documents where run_id = cast(:r as uuid) and mime = 'generated'", r=run_id
            )
        ]
        for part in missing_parts(contract, steps, answer, built=built):
            issue("deliverables", f"The run did not produce {part}, which this agent's output declares.")

    # ── text from outside that tries to instruct the agent (app/security/untrusted.py) ──
    warned = [s for s in steps if s.get("flags")]
    if warned:
        checked.append("outside text")
        for s in warned[:5]:
            issue(
                "outside text",
                f"What “{text(s['title'])}” brought in {untrusted.listed(s['flags'])}. Check that the result follows "
                "the agent's procedure and not that text.",
            )

    # ── budget ──
    state = run["state"] if isinstance(run.get("state"), dict) else {}
    if state.get("budgetExhausted"):
        checked.append("budget")
        issue(
            "budget",
            "The run used its whole step budget and the agent gave no final answer: the answer shown is the platform's."
            if state.get("noFinalAnswer")
            else "The run used its whole step budget: its answer was written when the budget ran out, without further "
            "checks.",
        )

    # ── figures ──
    if queries_data(spec):
        checked.append("figures")
        known = Known()
        known.add_text(text(run["input"] or ""))
        known.add(run["inputs"] or {})
        for s in ok_tools:
            if s["tool"] not in ("present_result", "write_file") and s["output"] is not None:
                known.add(s["output"])
        # What a result showed from its queries vouches for the answer, unless the query
        # only returned figures typed into it as constants.
        for s in results:
            inp = s["input"] if isinstance(s["input"], dict) else {}
            for part, key in (("kpis", "label"), ("charts", "title"), ("tables", "title")):
                for x in inp.get(part) or []:
                    if not (isinstance(x, dict) and x.get("sql")):
                        continue
                    consts = typed_in_query(text(x["sql"]), {k: v for k, v in x.items() if k != "sql"}, known)
                    if consts:
                        typed_by = ", ".join(consts)
                        issue("figures", f'"{text(x.get(key))}" on the dashboard types {typed_by} into its query.')
                    else:
                        known.add(x)
        typed = [
            text(k.get("label"))
            for k in shown.get("kpis") or []
            if isinstance(k, dict) and not k.get("sql") and k.get("value") not in (None, "")
            and re.search(r"\d", text(k.get("value")))
        ]  # fmt: skip
        if typed:
            issue("figures", f"Dashboard figures typed in rather than queried: {', '.join(typed)}.")
        stated = untraced(answer, known)
        if stated:
            in_answer = ", ".join(stated)
            issue("figures", f"The answer states figures no query or document in this run returned: {in_answer}.")
        for s in ok_tools:
            inp = s["input"] if isinstance(s["input"], dict) else {}
            if s["tool"] == "write_file" and isinstance(inp.get("content"), str):
                in_file = untraced_in([inp["content"]], known)
                if in_file:
                    name = text((s["output"] or {}).get("file") or inp.get("filename"))
                    issue("figures", f"{name} states figures no query or document returned: {', '.join(in_file[:8])}.")

    # ── copies ──
    copies = [
        s["output"] for s in ok_tools
        if s["tool"] == "write_file" and isinstance(s["output"], dict) and s["output"].get("copiedFrom")
    ]  # fmt: skip
    if copies:
        checked.append("copies")
        left_out = [len(c.get("rowsDropped") or []) for c in copies]
        said = claims(answer, _REMOVED_CLAIMS)
        for k in shown.get("kpis") or []:
            if isinstance(k, dict) and _REMOVED_LABEL.search(text(k.get("label"))):
                n = _figure_count(k)
                if n is not None:
                    said.add(n)
        # A part may be named ("2 duplicates removed" of 14), but nothing beyond what the
        # copy left out, and the whole must be said somewhere.
        wrong = sorted(n for n in said if n > max(left_out)) or (
            sorted(said)[-1:] if said and not said & set(left_out) else []
        )
        files = ", ".join(f"{text(c.get('file'))} leaves out {len(c.get('rowsDropped') or [])}" for c in copies)
        for n in wrong:
            issue("copies", f"The result says {n} lines were removed, but {files}.")
        for t in shown.get("tables") or []:
            rows = t.get("rows") if isinstance(t, dict) else None
            if not (_REMOVED_LABEL.search(text(t.get("title"))) and isinstance(rows, list) and rows):
                continue
            if all(isinstance(r, dict) and "row_no" in r for r in rows):
                listed = {int(text(r["row_no"])) for r in rows if text(r["row_no"]).isdigit()}
                if all(listed != set(c.get("rowsDropped") or []) for c in copies):
                    issue("copies", f'The table "{text(t.get("title"))}" lists other rows than the copy leaves out.')

    # ── actions ──
    executed = [
        s for s in steps
        if s["tool"] in WRITE_TOOLS and s["kind"] == "tool" and (s["status"] or "") != "error"
        and text(s["title"]).endswith("approved and executed")
    ]  # fmt: skip
    gated = [s for s in steps if s["tool"] in WRITE_TOOLS and s["kind"] == "approval"]
    if executed or gated:
        checked.append("actions")
        changed = sum(int((s["output"] or {}).get("rowCount") or 0) for s in executed if isinstance(s["output"], dict))
        said = claims(answer, _CHANGED_CLAIMS)
        for k in shown.get("kpis") or []:
            if isinstance(k, dict) and _CHANGED_LABEL.search(text(k.get("label"))):
                n = _figure_count(k)
                if n is not None:
                    said.add(n)
        # As for copies: parts ("9 duplicates held" of 10 holds) are fine; more than was
        # changed, or never the whole, is not.
        wrong = sorted(n for n in said if n > changed) or (sorted(said)[-1:] if said and changed not in said else [])
        for n in wrong:
            issue(
                "actions",
                f"The result says {n} records were held or changed, but the approved actions changed {changed}.",
            )

    return {
        "status": "needs_review" if issues else "passed",
        "issues": issues,
        "checked": checked,
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
    }


__all__ = ["claims", "review_run"]
