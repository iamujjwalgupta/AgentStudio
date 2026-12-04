"""Freeze the three lighthouse agents into data/agents/<key>.json.

Reads the real local database (DATABASE_URL) in a read-only transaction: the
published version's spec, its skills and, for agent B, the name and scope of its
ledger connection (never its secret). Run once in Phase 0; the fixtures are
committed so the setup never needs the real database.

    uv run python -m phase0.export_fixtures
"""

import asyncio
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from phase0.lighthouse import AGENTS, DATA, setting, write_json


async def export() -> None:
    url = setting("DATABASE_URL")
    if not url:
        raise SystemExit("Set DATABASE_URL (the local database the agents were chosen from).")
    engine = create_async_engine(url)
    try:
        async with engine.connect() as c:
            await c.execute(text("set transaction read only"))
            for key, a in AGENTS.items():
                row = (
                    (
                        await c.execute(
                            text(
                                """select ag.name, ag.description, ag.archetype, av.version, av.spec
                                 from agents ag join agent_versions av on av.agent_id = ag.id
                                where ag.id = cast(:a as uuid) and av.version = :v"""
                            ),
                            {"a": a["source_id"], "v": a["source_version"]},
                        )
                    )
                    .mappings()
                    .one()
                )
                spec: dict[str, Any] = row["spec"]
                skills = (
                    (
                        await c.execute(
                            text(
                                """select id::text, name, label, description, instructions from skills
                                where id::text = any(:ids) order by name"""
                            ),
                            {"ids": [str(s) for s in spec.get("skills") or []]},
                        )
                    )
                    .mappings()
                    .all()
                )
                sources = []
                for s in spec.get("sources") or []:
                    conn = (
                        (
                            await c.execute(
                                text(
                                    "select name, kind,"
                                    " config ? 'allowWrites' and (config->>'allowWrites')::boolean as w"
                                    " from connections where id = cast(:i as uuid)"
                                ),
                                {"i": s["connectionId"]},
                            )
                        )
                        .mappings()
                        .one()
                    )
                    sources.append(
                        {"sourceConnectionId": s["connectionId"], "name": conn["name"], "kind": conn["kind"],
                         "allowWrites": bool(conn["w"]), "scope": s.get("scope", "")}
                    )  # fmt: skip
                write_json(
                    DATA / "agents" / f"{key}.json",
                    {
                        "format": 1,
                        "source": {
                            "agentId": a["source_id"],
                            "version": row["version"],
                            "exportedAt": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        },
                        "agent": {
                            "name": row["name"],
                            "description": row["description"],
                            "archetype": row["archetype"],
                        },
                        "spec": spec,
                        "skills": [dict(s) for s in skills],
                        "sources": sources,
                    },
                )
                print(
                    f"{a['letter']} {row['name']} v{row['version']}: {len(skills)} skill(s), {len(sources)} source(s)"
                )
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(export())
