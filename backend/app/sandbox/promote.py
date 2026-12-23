"""What an imported agent may bring into the workspace, decided here and not by the page that
sent it (or by whoever calls the API without the page).

An import is somebody else's file. Nothing in it can lower a gate, name a tool, connection,
skill or agent this workspace does not have, reach an address, choose a runtime that is not
enabled, or carry anything the platform does not know. What is wrong is put right and told
(`changes`), so an honest import still arrives as a draft; what cannot be read is refused.
Publishing checks it again (app/repositories/agent_edit.py), and a run holds to the gate floor
whatever a spec says.
"""

import re
import uuid
from collections.abc import Callable
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.connection_types import MODEL_KINDS
from app.domain.providers import PROVIDER_LABEL
from app.domain.spec import empty_spec
from app.engine.runtime_choice import switch_problem
from app.export.js import stringify
from app.export.js import text as js_text
from app.repositories.agent_edit import ARCHETYPES, granted_skills, selectable_tools

MAX_SPEC_BYTES = 400_000
MAX_NAME = 200
MAX_TEXT = 20_000
MAX_STEPS = 60
MAX_INPUTS = 40
MAX_STEPS_PER_RUN = 100


class Refused(ValueError):
    """Why the agent cannot be added, for the person adding it."""


def _dict(v: Any) -> dict[str, Any]:
    return v if isinstance(v, dict) else {}


def _list(v: Any) -> list[Any]:
    return v if isinstance(v, list) else []


def _str(v: Any, limit: int = MAX_TEXT) -> str:
    return v[:limit] if isinstance(v, str) else js_text(v)[:limit] if isinstance(v, int | float) else ""


def _number(v: Any, low: int, high: int) -> int | None:
    if isinstance(v, bool) or not isinstance(v, int | float):
        return None
    return int(min(max(v, low), high)) if v == v else None  # NaN is not a number


def _id(v: Any) -> str | None:
    try:
        return str(uuid.UUID(v)) if isinstance(v, str) else None
    except ValueError:
        return None


def _tools(given: Any, note: Callable[[str], None]) -> list[dict[str, Any]]:
    known = {t["id"]: t for t in selectable_tools()}
    out: dict[str, dict[str, Any]] = {}
    for t in _list(given):
        tid = _dict(t).get("id")
        if not isinstance(tid, str) or tid not in known:
            note(f"Left out an action this platform does not have: {_str(tid, 60) or 'unnamed'}.")
            continue
        risk, gate = known[tid]["risk"], _dict(t).get("gate")
        if risk != "low" and gate != "approval":
            note(f"{known[tid]['label']} now waits for approval: it is a {risk}-risk action.")
        # Low risk runs by itself only when the import says so; anything unclear waits.
        asks = risk != "low" or gate != "auto" or out.get(tid, {}).get("gate") == "approval"
        out[tid] = {"id": tid, "gate": "approval" if asks else "auto"}
    return list(out.values())


def _guardrails(given: Any, note: Callable[[str], None]) -> dict[str, Any]:
    g, base = _dict(given), empty_spec()["guardrails"]
    out: dict[str, Any] = {}
    for key, default in base.items():
        if isinstance(default, bool) and isinstance(g.get(key), bool):
            out[key] = g[key]
    out["maxSteps"] = _number(g.get("maxSteps"), 1, MAX_STEPS_PER_RUN) or base["maxSteps"]
    for key in ("requireCitations", "escalateOnAmbiguity", "stayInScope"):
        out.setdefault(key, base[key])
    out["extra"] = _str(g.get("extra"))
    for key, high in (("rateLimitRpm", 1000), ("rateLimitTpm", 100_000_000)):
        n = _number(g.get(key), 0, high) or base.get(key)
        if n:
            out[key] = n
    patterns = []
    for p in _list(g.get("customDlpPatterns"))[:20]:
        name, pattern = _str(_dict(p).get("name"), 60), _str(_dict(p).get("pattern"), 300)
        try:
            re.compile(re.sub(r"\(\?<(?![=!])", "(?P<", pattern))
        except re.error:
            pattern = ""
        if name and pattern:
            patterns.append({"name": name, "pattern": pattern, "replacement": _str(p.get("replacement"), 60)})
        else:
            note("Left out a masking pattern that cannot be used.")
    if patterns:
        out["customDlpPatterns"] = patterns
    return out


def _inputs(given: Any) -> list[dict[str, Any]]:
    out = []
    for i in _list(given)[:MAX_INPUTS]:
        if not isinstance(i, dict) or not (i.get("label") or i.get("key")):
            continue
        row: dict[str, Any] = {k: _str(i[k], 500) for k in ("key", "label", "hint", "type") if i.get(k)}
        if isinstance(i.get("required"), bool):
            row["required"] = i["required"]
        for k in ("options", "accept"):
            if isinstance(i.get(k), list):
                row[k] = [_str(v, 200) for v in i[k][:100]]
        out.append(row)
    return out


def _trigger(given: Any, note: Callable[[str], None]) -> dict[str, Any]:
    t = _dict(given)
    if t.get("type") in (None, "manual"):
        return {"type": "manual"}
    if t["type"] == "schedule" and _str(t.get("schedule"), 200).strip():
        # Armed only when an owner or admin publishes it, like any draft's.
        inputs = {_str(k, 80): _str(v) for k, v in _dict(t.get("inputs")).items()}
        return {
            "type": "schedule",
            "schedule": _str(t["schedule"], 200),
            **({"input": _str(t["input"])} if t.get("input") else {}),
            **({"inputs": inputs} if inputs else {}),
        }
    note("It runs on demand: what was to start it is not something this platform offers.")
    return {"type": "manual"}


async def _in_workspace(session: AsyncSession, table: str, org_id: str, ids: list[str]) -> dict[str, dict[str, Any]]:
    if not ids:
        return {}
    column = "kind" if table == "connections" else "name"
    rows = await session.execute(
        text(
            f"select id::text as id, {column} as what from {table}"
            " where org_id = cast(:o as uuid) and id = any(cast(:ids as uuid[]))"
        ),
        {"o": org_id, "ids": ids},
    )
    return {r.id: {"what": r.what} for r in rows}


async def _team(session: AsyncSession, org_id: str, given: Any, note: Callable[[str], None]) -> dict[str, Any] | None:
    s = _dict(given)
    if not s:
        return None
    ids = [i for w in _list(s.get("workers")) if (i := _id(_dict(w).get("agentId")))]
    ours = await _in_workspace(session, "agents", org_id, ids)
    workers = []
    for w in _list(s.get("workers"))[:20]:
        agent = _id(_dict(w).get("agentId"))
        if agent not in ours or _dict(w).get("endpointUrl") or _dict(w).get("type") == "external":
            note(f"Left {_str(_dict(w).get('name'), 80) or 'a team member'} out of the team: it is not an agent here.")
            continue
        workers.append(
            {
                "id": _str(w.get("id"), 80) or agent,
                "agentId": agent,
                "name": _str(w.get("name"), MAX_NAME) or ours[agent]["what"],
                "role": _str(w.get("role"), 2000),
                "type": "internal",
                **({"taskPrompt": _str(w["taskPrompt"])} if w.get("taskPrompt") else {}),
            }
        )
    strategy = s.get("strategy")
    return {
        "enabled": s.get("enabled") is True and bool(workers),
        "strategy": strategy if strategy in ("router", "parallel", "sequential") else "router",
        "supervisorRole": _str(s.get("supervisorRole"), 2000) or "Triage & Delegate",
        "workers": workers,
    }


async def checked_draft(
    session: AsyncSession, org_id: str, draft: dict[str, Any], *, adk_enabled: bool
) -> tuple[dict[str, Any], list[str]]:
    """The draft to store, built from what is known and allowed, and what was changed."""
    if len(stringify(draft).encode("utf-8", "replace")) > MAX_SPEC_BYTES:
        raise Refused("That agent is too large to add.")
    refused = switch_problem(draft, None, adk_enabled)
    if refused:
        raise Refused(refused)
    changes: list[str] = []

    def note(said: str) -> None:
        if said not in changes:
            changes.append(said)

    sources = _list(draft.get("sources"))
    wanted = [_id(_dict(s).get("connectionId")) for s in sources]
    provider_conn = _id(draft.get("providerConnectionId"))
    ours = await _in_workspace(session, "connections", org_id, [i for i in [*wanted, provider_conn] if i])
    kept = []
    for s, cid in zip(sources, wanted, strict=True):
        if cid in ours and ours[cid]["what"] not in MODEL_KINDS:
            kept.append({"connectionId": cid, "scope": _str(_dict(s).get("scope"))})
        else:
            note("Left out a data source that is not a connection of this workspace.")
    asked = [k for k in _list(draft.get("skills")) if _id(k)]
    skills = await granted_skills(session, org_id, {"skills": asked})
    if len(skills) < len(_list(draft.get("skills"))):
        note("Left out a skill this workspace does not have.")
    steps = [_str(s) for s in _list(draft.get("steps")) if isinstance(s, str) and s.strip()]
    if len(steps) > MAX_STEPS:
        raise Refused(f"An agent can have at most {MAX_STEPS} steps; this one has {len(steps)}.")
    output = _dict(draft.get("output"))
    archetype = draft.get("archetype")
    out: dict[str, Any] = {
        "name": _str(draft.get("name"), MAX_NAME),
        "archetype": archetype if archetype in ARCHETYPES else "analyst",
        "purpose": _str(draft.get("purpose")),
        "brief": _str(draft.get("brief"), 100_000),
        "domain": _str(draft.get("domain"), MAX_NAME) or "General",
        "sources": kept,
        "steps": steps,
        "tools": _tools(draft.get("tools"), note),
        "skills": skills,
        "inputs": _inputs(draft.get("inputs")),
        "output": {
            "format": _str(output.get("format"), MAX_NAME) or "Markdown summary report",
            "instructions": _str(output.get("instructions")),
            **{k: output[k] for k in ("type", "also", "required") if k in output},
        },
        "trigger": _trigger(draft.get("trigger"), note),
        "guardrails": _guardrails(draft.get("guardrails"), note),
    }
    provider = draft.get("provider")
    if isinstance(provider, str) and provider in PROVIDER_LABEL:
        out["provider"] = provider
        if provider_conn in ours and ours[provider_conn]["what"] == provider:
            out["providerConnectionId"] = provider_conn
        if isinstance(draft.get("model"), str):
            out["model"] = _str(draft["model"], MAX_NAME)
    if draft.get("runtime"):
        out["runtime"] = draft["runtime"]
    team = await _team(session, org_id, draft.get("swarm"), note)
    if team is not None:
        out["swarm"] = team
    return out, changes
