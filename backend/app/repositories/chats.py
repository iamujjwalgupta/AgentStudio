"""Conversations with an agent. Each turn is an ordinary run; this gathers a
conversation's turns for the chat screen, and turns the earlier ones into context for
a follow-up. A port of src/lib/chat.ts.
"""

import re
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.deliverables.model import format_value
from app.deliverables.model import normalize as normalize_deliverable
from app.domain.output import contract_of
from app.domain.schedule import to_iso_string
from app.domain.spec import empty_spec
from app.export.js import slice16
from app.export.js import text as js_text
from app.export.js import trim as js_trim
from app.export.prompt import normalise_inputs
from app.repositories.approvals import CANNOT_DECIDE, can_decide, other_approver_count
from app.repositories.mcp import tools_named
from app.repositories.run_outputs import run_outputs
from app.repositories.runs import stuck_sql

# JavaScript's \s, for `.replace(/\s+/g, " ")`.
_JS_WS = re.compile("[\t\n\x0b\x0c\r \xa0  -     　﻿]+")
_TRAILING_WS = re.compile(_JS_WS.pattern + r"\Z")


def js_trim_end(s: str) -> str:
    """s.trimEnd()."""
    return _TRAILING_WS.sub("", s)


def len16(s: str) -> int:
    """s.length: UTF-16 code units."""
    return len(s.encode("utf-16-le", "surrogatepass")) // 2


async def _rows(session: AsyncSession, sql: str, **p: Any) -> list[dict[str, Any]]:
    return [dict(r) for r in (await session.execute(text(sql), p)).mappings().all()]


async def _one(session: AsyncSession, sql: str, **p: Any) -> dict[str, Any] | None:
    rows = await _rows(session, sql, **p)
    return rows[0] if rows else None


async def chat_agent(session: AsyncSession, org_id: str, agent_id: str) -> dict[str, Any] | None:
    """The agent as the chat runs it: the published version when there is one, else the draft."""
    agent = await _one(
        session,
        """select id::text as id, name, status, published_ver, draft_spec from agents
            where id = cast(:a as uuid) and org_id = cast(:o as uuid)""",
        a=agent_id,
        o=org_id,
    )
    if not agent:
        return None
    published = (
        await _one(
            session,
            "select spec from agent_versions where agent_id = cast(:a as uuid) and version = :v",
            a=agent_id,
            v=agent["published_ver"],
        )
        if agent["status"] == "published" and agent["published_ver"]
        else None
    )
    chosen = (published or {}).get("spec") or agent["draft_spec"] or {}
    spec = {**empty_spec(), **(chosen if isinstance(chosen, dict) else {})}
    return {
        "id": agent["id"],
        "name": agent["name"],
        "status": agent["status"],
        "published": bool(published),
        "spec": spec,
    }


def file_input_keys(spec: dict[str, Any]) -> list[str]:
    return [i["key"] for i in normalise_inputs(spec.get("inputs")) if i["type"] == "file"]


def chat_title(message: str, files: list[str]) -> str:
    """A conversation's title, from the first thing the person said or gave."""
    t = js_trim(_JS_WS.sub(" ", message))
    if t:
        return js_trim_end(slice16(t, 67)) + "…" if len16(t) > 70 else t
    if files:
        return slice16(", ".join(files), 70)
    return "New conversation"


async def chat_turns(
    session: AsyncSession, user: Any, chat_id: str, file_keys: list[str], recovering: bool = False
) -> list[dict[str, Any]]:
    """The conversation turn by turn, with each turn's steps, result and held actions."""
    runs = await _rows(
        session,
        f"""select id::text as id, message, inputs, spec, status, dry_run, output, error, review, started_at, ended_at,
                   started_by::text as started_by,
                   {stuck_sql(recovering, "")} as stuck
              from runs where chat_id = cast(:c as uuid) and org_id = cast(:o as uuid) order by started_at asc""",
        c=chat_id,
        o=user.org_id,
    )
    if not runs:
        return []
    ids = [r["id"] for r in runs]
    steps = await _rows(
        session,
        """select run_id::text as run_id, kind, tool, title, status, duration_ms from run_steps
            where run_id = any(cast(:ids as uuid[])) order by run_id, idx""",
        ids=ids,
    )
    approvals = await _rows(
        session,
        """select a.id::text as id, a.run_id::text as run_id, a.tool, a.payload, a.impact, a.status, a.comment,
                  a.kind, u.name as decided_by_name
             from approvals a left join users u on u.id = a.decided_by
            where a.run_id = any(cast(:ids as uuid[])) order by a.created_at""",
        ids=ids,
    )
    # The files each turn wrote: shown first in the turn, as its deliverable.
    outputs = await run_outputs(session, user.org_id, ids)
    deliverables = await _rows(
        session,
        """select distinct on (run_id) id::text as id, run_id::text as run_id, spec from deliverables
            where run_id = any(cast(:ids as uuid[])) order by run_id, created_at desc""",
        ids=ids,
    )

    # The same rule as the run page and the Approvals page.
    eligible = can_decide(user.is_owner, user.role)
    others = (
        await other_approver_count(session, user.org_id, user.id)
        if eligible and any(a["status"] == "pending" for a in approvals)
        else 0
    )

    named = await tools_named(session, user.org_id, [a["tool"] for a in approvals])
    before: dict[str, Any] = {}
    out = []
    for r in runs:
        values = r["inputs"] if isinstance(r["inputs"], dict) else {}
        # Files given with this message; one carried on from an earlier turn is not shown again.
        given = [v for k in file_keys if (v := values.get(k)) and v != before.get(k)]
        before = values
        mine = r["started_by"] == user.id
        if not eligible:
            blocked: str | None = CANNOT_DECIDE
        elif mine and others > 0:
            who = "is 1 other person" if others == 1 else f"are {others} other people"
            blocked = f"You started this, so someone else must decide it. There {who} here who can."
        else:
            blocked = None
        dl = next((x for x in deliverables if x["run_id"] == r["id"]), None)
        out.append(
            {
                "runId": r["id"],
                "message": r["message"] if r["message"] is not None else "",
                "files": given,
                "outputs": outputs.get(r["id"], []),
                "contract": contract_of(r["spec"] if isinstance(r["spec"], dict) else {}).as_json(),
                "values": values,
                "status": r["status"],
                "stuck": bool(r["stuck"]),
                "dryRun": bool(r["dry_run"]),
                "output": r["output"],
                "error": r["error"],
                # Completed, but its outputs disagree with its records (app/engine/review.py).
                "review": r["review"],
                "startedAt": to_iso_string(r["started_at"]),
                "endedAt": to_iso_string(r["ended_at"]) if r["ended_at"] else None,
                "steps": [
                    {
                        "kind": s["kind"],
                        "tool": s["tool"],
                        "title": s["title"],
                        "status": s["status"],
                        "ms": s["duration_ms"] or 0,
                    }
                    for s in steps
                    if s["run_id"] == r["id"]
                ],
                "deliverable": {"id": dl["id"], "spec": normalize_deliverable(dl["spec"])} if dl else None,
                "approvals": [
                    {
                        "id": a["id"],
                        # "outcome_check" asks whether an interrupted action happened; it is
                        # answered on the Approvals page, never approved or rejected.
                        "kind": a["kind"],
                        "tool": a["tool"],
                        "label": named[a["tool"]].label if a["tool"] in named else a["tool"],
                        "risk": named[a["tool"]].risk if a["tool"] in named else "medium",
                        "payload": a["payload"],
                        # What it would do, worked out by the platform (app/tools/impact.py).
                        "impact": a["impact"],
                        "status": a["status"],
                        "comment": a["comment"] if a["comment"] is not None else None,
                        "decidedByName": a["decided_by_name"],
                        "blocked": blocked,
                        "selfWouldApprove": eligible and mine and others == 0,
                    }
                    for a in approvals
                    if a["run_id"] == r["id"]
                ],
            }
        )
    return out


def _cell(v: Any) -> str:
    """`${r[k] ?? "—"}`."""
    return "—" if v is None else js_text(v)


def table_detail(d: dict[str, Any], budget: int = 6000) -> list[str]:
    """A presented result's tables as compact text, smallest first, within a budget."""
    out: list[str] = []
    used = 0
    for t in sorted(d["tables"], key=lambda t: len(t["rows"])):
        if not t["rows"]:
            continue
        cols = [c["key"] for c in t["columns"]]

        def fmt(row: dict[str, Any], k: str, t: dict[str, Any] = t) -> str:
            col = next((c for c in t["columns"] if c["key"] == k), None)
            if col and col.get("format") == "currency":
                return format_value(row.get(k), "currency", d["currency"])
            return _cell(row.get(k))

        rows = ["; ".join(f"{k}: {fmt(r, k)}" for k in cols) for r in t["rows"][:25]]
        n = len(t["rows"])
        block = "\n".join(
            [f'Table "{t["title"]}" ({n} rows{", first 25" if n > 25 else ""}):', *[f"- {x}" for x in rows]]
        )
        if used + len16(block) > budget:
            out.append(f'Table "{t["title"]}": {n} rows (not repeated here; query the saved views for them).')
            continue
        out.append(block)
        used += len16(block)
    return out


def follow_up_context(turns: list[dict[str, Any]], views: list[str] | None = None) -> str:
    """The earlier turns, for a follow-up: what was asked, which files were given, what
    the agent answered and the headline of what it presented. Kept short: the agent can
    re-read files and re-query data for detail."""
    views = views or []
    done = [t for t in turns if t["status"] in ("completed", "failed", "rejected", "cancelled")]
    if not done:
        return ""
    recent = done[-6:]
    parts = []
    for i, t in enumerate(recent):
        asked = t["message"] or "(no message; the files below)"
        lines = [f"Turn {len(done) - len(recent) + i + 1}. The user asked: {asked}"]
        if t["files"]:
            lines.append(f"Files given: {', '.join(js_text(f) for f in t['files'])}")
        if t["status"] != "completed":
            lines.append(f"That turn did not finish: {t['error'] or t['status']}")
        if t["output"]:
            o = t["output"]
            lines.append(f"You answered: {slice16(o, 1500) + ' …' if len16(o) > 1500 else o}")
        if t["deliverable"]:
            d = t["deliverable"]["spec"]
            figures = "; ".join(
                f"{k['label']} {format_value(k['value'], k['format'], d['currency'])}" for k in d["kpis"]
            )
            tables = "; ".join(f"{x['title']} ({len(x['rows'])} rows)" for x in d["tables"])
            lines.append(
                f'You presented "{d["title"]}"{f" — figures: {figures}" if figures else ""}'
                f"{f' — tables: {tables}' if tables else ''}."
            )
        # The latest result's detail, so a follow-up (an email, a list for someone)
        # can name the actual items without querying again.
        if t["deliverable"] and t is recent[-1]:
            lines.extend(table_detail(t["deliverable"]["spec"]))
        if t["approvals"]:
            held = "; ".join(f"{a['label']} — {a['status']}" for a in t["approvals"])
            lines.append(f"Actions put to a person: {held}.")
        if t["dryRun"]:
            lines.append("That turn was a rehearsal: gated actions were described, not carried out.")
        parts.append("\n".join(lines))
    saved = (
        ["", f"Views saved from the uploaded files, still there to query with query_files: {', '.join(views)}."]
        if views
        else []
    )
    return "\n".join(["Earlier in this conversation (most recent last):", "", "\n\n".join(parts), *saved])
