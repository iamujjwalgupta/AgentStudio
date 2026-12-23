"""Skills an agent has been granted: a port of skillsFor (src/lib/skills.ts)."""

import re
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)


def spec_skill_ids(spec: Any) -> list[str]:
    """Skill ids off a spec, tolerating specs written before skills existed."""
    raw = spec.get("skills") if isinstance(spec, dict) else None
    return [s for s in raw if isinstance(s, str) and s] if isinstance(raw, list) else []


async def skills_for(session: AsyncSession, org_id: str, ids: list[str]) -> list[dict[str, Any]]:
    """The active skills among `ids`, in the order the spec lists them. Ids that no
    longer resolve (deleted, retired, or from another workspace) are dropped."""
    wanted = [i for i in ids if isinstance(i, str) and _UUID.match(i)]
    if not wanted:
        return []
    rows = (
        (
            await session.execute(
                text(
                    """select s.id::text, s.name, s.label, s.description, s.instructions,
                              coalesce(v.files, '[]'::jsonb) as files
                         from skills s left join skill_versions v
                           on v.skill_id = s.id and v.version = s.version and v.org_id = s.org_id
                        where s.org_id = cast(:o as uuid) and s.id = any(cast(:ids as uuid[]))
                          and s.status = 'active'"""
                ),
                {"o": org_id, "ids": wanted},
            )
        )
        .mappings()
        .all()
    )
    by_id = {r["id"].lower(): dict(r) for r in rows}
    return [by_id[i.lower()] for i in wanted if i.lower() in by_id]
