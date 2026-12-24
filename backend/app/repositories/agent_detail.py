"""One agent: what the quick look shows, retiring and restoring, and keeping its
schedule in step. Ports of the Next.js app's api/agents/[id]/summary,
api/agents/[id]/retire and lib/agent-schedule.ts (syncAgentSchedule)."""

import json
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.schedule import describe_schedule, next_run, parse_schedule, unattended_notes
from app.repositories.mcp import tools_named

UNPARSEABLE = "This schedule could not be understood, so the agent will not run on its own."


def _as_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            loaded = json.loads(value)
            return loaded if isinstance(loaded, dict) else {}
        except ValueError:
            return {}
    return {}


async def get_agent(session: AsyncSession, org_id: str, agent_id: str) -> dict[str, Any] | None:
    row = (
        (
            await session.execute(
                text(
                    """select a.id::text, a.name, a.description, a.archetype, a.status, a.published_ver,
                          a.next_run_at, a.schedule_caveat, a.draft_spec, a.updated_at, us.name as owner_name
                     from agents a left join users us on us.id = a.owner_id
                    where a.id = cast(:id as uuid) and a.org_id = cast(:org as uuid)"""
                ),
                {"id": agent_id, "org": org_id},
            )
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


async def _version_spec(session: AsyncSession, agent_id: str, version: int) -> dict[str, Any] | None:
    spec = (
        await session.execute(
            text("select spec from agent_versions where agent_id = cast(:id as uuid) and version = :v"),
            {"id": agent_id, "v": version},
        )
    ).scalar_one_or_none()
    return _as_dict(spec) if spec is not None else None


async def version_spec_raw(session: AsyncSession, agent_id: str, version: int) -> Any:
    """A version's spec exactly as stored (any JSON value), or None when there is no such
    version: what `verRow?.spec` reads in the TypeScript."""
    spec = (
        await session.execute(
            text("select spec from agent_versions where agent_id = cast(:id as uuid) and version = :v"),
            {"id": agent_id, "v": version},
        )
    ).scalar_one_or_none()
    return json.loads(spec) if isinstance(spec, str) else spec


async def summary(session: AsyncSession, org_id: str, agent: dict[str, Any]) -> dict[str, Any]:
    """The live version's tools, data, skills and schedule, and the last few runs."""
    draft = _as_dict(agent["draft_spec"])
    spec = draft
    if agent["published_ver"]:
        # The live version is what actually runs; a draft-only agent shows its draft.
        # As in Next (`if (v?.spec)`): an empty version spec still wins over the draft.
        live = await _version_spec(session, agent["id"], agent["published_ver"])
        spec = live if live is not None else draft

    tools = []
    raw_tools = spec.get("tools")
    given = [t for t in raw_tools if isinstance(t, dict)] if isinstance(raw_tools, list) else []
    named = await tools_named(session, org_id, [t.get("id") for t in given])
    for t in given:
        tool = named.get(str(t.get("id")))
        risk = tool.risk if tool else "low"
        tools.append(
            {
                "id": t.get("id"),
                "label": tool.label if tool else t.get("id"),
                "risk": risk,
                # What actually happens: medium- and high-risk actions always wait for
                # approval (the approval floor), whatever the spec says.
                "gate": "approval" if risk != "low" else t.get("gate"),
            }
        )

    source_ids = [
        s.get("connectionId") for s in spec.get("sources") or [] if isinstance(s, dict) and s.get("connectionId")
    ]
    sources = []
    if source_ids:
        sources = [
            dict(r)
            for r in (
                await session.execute(
                    text(
                        "select name, kind from connections where org_id = cast(:org as uuid) and id::text = any(:ids)"
                    ),
                    {"org": org_id, "ids": source_ids},
                )
            ).mappings()
        ]

    skill_ids = [s for s in spec.get("skills") or [] if isinstance(s, str) and s]
    skills = []
    if skill_ids:
        skills = [
            dict(r)
            for r in (
                await session.execute(
                    text(
                        "select label, status from skills"
                        " where org_id = cast(:org as uuid) and id::text = any(:ids) order by label"
                    ),
                    {"org": org_id, "ids": skill_ids},
                )
            ).mappings()
        ]

    runs = [
        dict(r)
        for r in (
            await session.execute(
                text(
                    """select id::text, status, trigger, started_at, ended_at, cost_usd::float8 as cost
                         from runs where agent_id = cast(:id as uuid) and eval_result_id is null
                        order by started_at desc limit 5"""
                ),
                {"id": agent["id"]},
            )
        ).mappings()
    ]
    run_count = (
        await session.execute(
            text("select count(*)::int from runs where agent_id = cast(:id as uuid) and eval_result_id is null"),
            {"id": agent["id"]},
        )
    ).scalar_one()

    raw_inputs = spec.get("inputs")
    inputs: list[Any] = raw_inputs if isinstance(raw_inputs, list) else []
    return {
        "agent": {
            "id": agent["id"],
            "name": agent["name"],
            "description": agent["description"],
            "archetype": agent["archetype"],
            "status": agent["status"],
            "published_ver": agent["published_ver"],
            "next_run_at": agent["next_run_at"],
            "schedule_caveat": agent["schedule_caveat"],
            "owner_name": agent["owner_name"],
            "updated_at": agent["updated_at"],
            # `spec.domain ?? draft.domain`: only a missing domain falls back.
            "domain": spec["domain"] if spec.get("domain") is not None else draft.get("domain"),
            "trigger": spec.get("trigger"),
            "steps": len(spec["steps"]) if isinstance(spec.get("steps"), list) else 0,
            "inputs": [i.get("label") for i in inputs if isinstance(i, dict) and i.get("label")],
        },
        "tools": tools,
        "sources": sources,
        "skills": skills,
        "runs": runs,
        "runCount": run_count,
    }


async def set_status(session: AsyncSession, org_id: str, agent_id: str, status: str) -> None:
    await session.execute(
        text(
            "update agents set status = :s, updated_at = now()"
            " where id = cast(:id as uuid) and org_id = cast(:org as uuid)"
        ),
        {"s": status, "id": agent_id, "org": org_id},
    )


async def run_count(session: AsyncSession, agent_id: str) -> int:
    return int(
        (
            await session.execute(
                text("select count(*)::int from runs where agent_id = cast(:id as uuid) and eval_result_id is null"),
                {"id": agent_id},
            )
        ).scalar_one()
    )


async def sync_schedule(session: AsyncSession, agent_id: str, now: datetime | None = None) -> dict[str, Any]:
    """Keeps an agent's scheduling state in step with its spec. Only a published agent
    is ever due: retiring or unpublishing clears the next firing rather than leaving it armed."""
    clear: dict[str, Any] = {"schedule": None, "caveat": "", "next": None, "description": ""}
    # The agent's row before the workspace's zone, so a change of zone either sees this firing or
    # is seen by it (app/repositories/workspace_time.py).
    await session.execute(text("select 1 from agents where id = cast(:id as uuid) for update"), {"id": agent_id})
    row = (
        (
            await session.execute(
                text(
                    """select a.status, a.published_ver, a.draft_spec, o.timezone
                     from agents a join orgs o on o.id = a.org_id where a.id = cast(:id as uuid)"""
                ),
                {"id": agent_id},
            )
        )
        .mappings()
        .first()
    )
    if not row:
        return clear

    spec = _as_dict(row["draft_spec"])
    if row["status"] == "published" and row["published_ver"]:
        live = await _version_spec(session, agent_id, row["published_ver"])
        spec = live if live is not None else spec
    raw_trigger = spec.get("trigger")
    trigger: dict[str, Any] = raw_trigger if isinstance(raw_trigger, dict) else {}

    if not (row["status"] == "published" and trigger.get("type") == "schedule"):
        await session.execute(
            text(
                "update agents set schedule = null, schedule_caveat = '', next_run_at = null"
                " where id = cast(:id as uuid)"
            ),
            {"id": agent_id},
        )
        return clear

    tz = row["timezone"] or "UTC"
    schedule, caveat = parse_schedule(trigger.get("schedule") or "")
    if not schedule:
        await session.execute(
            text(
                "update agents set schedule = null, next_run_at = null, schedule_caveat = :c"
                " where id = cast(:id as uuid)"
            ),
            {"c": UNPARSEABLE, "id": agent_id},
        )
        return {**clear, "caveat": UNPARSEABLE}

    notes = "; ".join(n for n in [caveat, *unattended_notes(spec)] if n)
    nxt = next_run(schedule, tz, now)
    await session.execute(
        text(
            "update agents set schedule = cast(:s as jsonb), schedule_caveat = :c, next_run_at = :n"
            " where id = cast(:id as uuid)"
        ),
        {"s": json.dumps(schedule), "c": notes, "n": nxt, "id": agent_id},
    )
    return {"schedule": schedule, "caveat": notes, "next": nxt, "description": describe_schedule(schedule, tz)}
