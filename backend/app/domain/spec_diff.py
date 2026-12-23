"""What changed between two versions of an agent's spec: a port of diffSpecs
(src/lib/spec-diff.ts).

A reviewer approving a publish is approving a specific change. The change that
matters is rarely the wording of a step: it is a gate dropped from approval to
automatic, a tool newly granted, a guardrail switched off, or an agent that has
quietly become unattended. Those are classed as weakening and shown first.
"""

from collections.abc import Callable
from typing import Any

from app.export.js import get, or_, text, truthy
from app.repositories.skills import spec_skill_ids


def _list(v: Any) -> list[Any]:
    return v if isinstance(v, list) else []


def _lcs(a: list[str], b: list[str]) -> list[list[int]]:
    m = [[0] * (len(b) + 1) for _ in range(len(a) + 1)]
    for i in range(len(a) - 1, -1, -1):
        for j in range(len(b) - 1, -1, -1):
            m[i][j] = m[i + 1][j + 1] + 1 if _eq(a[i], b[j]) else max(m[i + 1][j], m[i][j + 1])
    return m


def _eq(x: Any, y: Any) -> bool:
    from app.export.js import trim

    return trim(text(x)) == trim(text(y))


def _diff_list(before: list[Any], after: list[Any], section: str, noun: str) -> list[dict[str, Any]]:
    """Longest common subsequence, so an inserted step does not report every later one as changed."""
    m = _lcs(before, after)
    out: list[dict[str, Any]] = []
    i = j = 0
    while i < len(before) and j < len(after):
        if _eq(before[i], after[j]):
            i += 1
            j += 1
        elif m[i + 1][j] >= m[i][j + 1]:
            out.append(
                {
                    "section": section,
                    "label": f"{noun} {i + 1} removed",
                    "before": before[i],
                    "kind": "removed",
                    "severity": "neutral",
                }
            )  # noqa: E501
            i += 1
        else:
            out.append(
                {
                    "section": section,
                    "label": f"{noun} {j + 1} added",
                    "after": after[j],
                    "kind": "added",
                    "severity": "neutral",
                }
            )  # noqa: E501
            j += 1
    while i < len(before):
        out.append(
            {
                "section": section,
                "label": f"{noun} {i + 1} removed",
                "before": before[i],
                "kind": "removed",
                "severity": "neutral",
            }
        )  # noqa: E501
        i += 1
    while j < len(after):
        out.append(
            {
                "section": section,
                "label": f"{noun} {j + 1} added",
                "after": after[j],
                "kind": "added",
                "severity": "neutral",
            }
        )  # noqa: E501
        j += 1
    return out


def runtime_label(spec: Any) -> str:
    from app.engine.runtime_choice import runtime_of

    runtime = runtime_of(spec)
    return {"classic": "Classic", "adk": "ADK"}.get(runtime, runtime)


def diff_specs(
    a: Any,
    b: Any,
    risk_of: Callable[[Any], str] = lambda _id: "low",
    skill_name: Callable[[Any], Any] = lambda i: i,
) -> dict[str, Any]:
    c: list[dict[str, Any]] = []

    def field(label: str, before: Any, after: Any, section: str = "Identity") -> None:
        if or_(before, "") != or_(after, ""):
            c.append(
                {
                    "section": section,
                    "label": label,
                    "before": or_(before, "—"),
                    "after": or_(after, "—"),
                    "kind": "changed",
                    "severity": "neutral",
                }  # noqa: E501
            )

    field("Name", get(a, "name"), get(b, "name"))
    field("Purpose", get(a, "purpose"), get(b, "purpose"))
    field("Type", get(a, "archetype"), get(b, "archetype"))
    field("Domain", get(a, "domain"), get(b, "domain"))
    # Which runtime runs it (app/engine/runtime_choice.py): absent and "classic" are the same.
    field("Runtime", runtime_label(a), runtime_label(b))

    c += _diff_list(_list(get(a, "steps")), _list(get(b, "steps")), "Instructions", "Step")

    # Tools and gates: the part a reviewer is really approving.
    a_t = {get(t, "id"): get(t, "gate") for t in _list(get(a, "tools"))}
    b_t = {get(t, "id"): get(t, "gate") for t in _list(get(b, "tools"))}
    for tid, gate in b_t.items():
        if tid not in a_t:
            risk = risk_of(tid)
            c.append(
                {
                    "section": "Actions",
                    "label": f"{text(tid)} granted{f' ({risk} risk)' if risk != 'low' else ''}",
                    "after": "needs approval" if gate == "approval" else "runs automatically",
                    "kind": "added",
                    "severity": "weakens",
                }
            )
        elif a_t[tid] != gate:
            to_auto = gate == "auto"
            c.append(
                {
                    "section": "Actions",
                    "label": f"{text(tid)} gate changed",
                    "before": "needs approval" if a_t[tid] == "approval" else "runs automatically",
                    "after": "runs automatically" if to_auto else "needs approval",
                    "kind": "changed",
                    # Dropping a gate is the single most consequential edit possible here.
                    "severity": "weakens" if to_auto else "strengthens",
                }
            )
    for tid in a_t:
        if tid not in b_t:
            c.append(
                {
                    "section": "Actions",
                    "label": f"{text(tid)} removed",
                    "before": "granted",
                    "kind": "removed",
                    "severity": "strengthens",
                }
            )  # noqa: E501

    a_s = dict.fromkeys(get(s, "connectionId") for s in _list(get(a, "sources")))
    b_s = dict.fromkeys(get(s, "connectionId") for s in _list(get(b, "sources")))
    for sid in b_s:
        if sid not in a_s:
            c.append(
                {"section": "Data", "label": "Source granted", "after": sid, "kind": "added", "severity": "weakens"}
            )
    for sid in a_s:
        if sid not in b_s:
            c.append(
                {
                    "section": "Data",
                    "label": "Source removed",
                    "before": sid,
                    "kind": "removed",
                    "severity": "strengthens",
                }
            )  # noqa: E501

    # Skills are instruction, not capability: shown, but neither weakens.
    a_k = dict.fromkeys(spec_skill_ids(a))
    b_k = dict.fromkeys(spec_skill_ids(b))
    for kid in b_k:
        if kid not in a_k:
            c.append(
                {
                    "section": "Skills",
                    "label": "Skill attached",
                    "after": skill_name(kid),
                    "kind": "added",
                    "severity": "neutral",
                }
            )  # noqa: E501
    for kid in a_k:
        if kid not in b_k:
            c.append(
                {
                    "section": "Skills",
                    "label": "Skill removed",
                    "before": skill_name(kid),
                    "kind": "removed",
                    "severity": "neutral",
                }
            )  # noqa: E501

    ta, tb = get(a, "trigger"), get(b, "trigger")
    type_a, type_b = get(ta, "type"), get(tb, "type")
    if type_a != type_b:
        c.append(
            {
                "section": "Trigger",
                "label": "How it starts",
                "before": or_(type_a, "manual"),
                "after": or_(type_b, "manual"),
                "kind": "changed",
                "severity": "strengthens" if type_b == "manual" else "weakens",
            }
        )
    else:
        field("Schedule", or_(get(ta, "schedule"), ""), or_(get(tb, "schedule"), ""), "Trigger")
        field("Condition", or_(get(ta, "condition"), ""), or_(get(tb, "condition"), ""), "Trigger")
        field("Standing input", or_(get(ta, "input"), ""), or_(get(tb, "input"), ""), "Trigger")

    c += _diff_list(
        [get(i, "label") for i in _list(get(a, "inputs"))],
        [get(i, "label") for i in _list(get(b, "inputs"))],
        "Inputs",
        "Input",
    )
    oa, ob = get(a, "output"), get(b, "output")
    field("Format", or_(get(oa, "format"), ""), or_(get(ob, "format"), ""), "Deliverable")
    field("Instructions", or_(get(oa, "instructions"), ""), or_(get(ob, "instructions"), ""), "Deliverable")

    g1, g2 = get(a, "guardrails"), get(b, "guardrails")

    def flag(label: str, before: bool, after: bool) -> None:
        if before != after:
            c.append(
                {
                    "section": "Guardrails",
                    "label": label,
                    "before": "on" if before else "off",
                    "after": "on" if after else "off",
                    "kind": "changed",
                    "severity": "strengthens" if after else "weakens",
                }
            )

    flag("Cite every figure", truthy(get(g1, "requireCitations")), truthy(get(g2, "requireCitations")))
    flag("Stay in scope", truthy(get(g1, "stayInScope")), truthy(get(g2, "stayInScope")))
    flag("Escalate when ambiguous", truthy(get(g1, "escalateOnAmbiguity")), truthy(get(g2, "escalateOnAmbiguity")))
    m1, m2 = _nullish(get(g1, "maxSteps")), _nullish(get(g2, "maxSteps"))
    if (0 if m1 is None else m1) != (0 if m2 is None else m2):
        c.append(
            {
                "section": "Guardrails",
                "label": "Tool call budget",
                "before": "—" if m1 is None else text(m1),
                "after": "—" if m2 is None else text(m2),
                "kind": "changed",
                "severity": "weakens" if _gt(0 if m2 is None else m2, 0 if m1 is None else m1) else "strengthens",
            }
        )
    field("Extra rule", or_(get(g1, "extra"), ""), or_(get(g2, "extra"), ""), "Guardrails")

    # Weakening first: it is what a reviewer must not miss.
    rank = {"weakens": 0, "strengthens": 1, "neutral": 2}
    c.sort(key=lambda x: rank[x["severity"]])
    return {
        "changes": c,
        "weakens": sum(1 for x in c if x["severity"] == "weakens"),
        "strengthens": sum(1 for x in c if x["severity"] == "strengthens"),
        "neutral": sum(1 for x in c if x["severity"] == "neutral"),
        "identical": not c,
    }


def _nullish(v: Any) -> Any:
    from app.export.js import UNDEFINED

    return None if v is None or v is UNDEFINED else v


def _gt(x: Any, y: Any) -> bool:
    """x > y for the numbers a spec holds (JavaScript compares mixed types by number)."""
    from app.export.js import number

    return number(x) > number(y)
