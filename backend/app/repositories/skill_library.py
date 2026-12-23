"""The workspace's skills: a port of src/app/api/skills (listing, writing, reading one
with the agents holding it, editing, deleting, retiring and restoring), with the same
rules, messages and audit entries.

Skills hold no credentials, so any member may read them and write a new one. An edit
changes how every agent holding the skill behaves on its next run without going
through publish, so editing and restoring are for the owner and admins. Anyone may
retire: a safety valve must never be harder to reach than the risky action."""

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.schedule import to_iso_string
from app.domain.skill_package import Package
from app.domain.skills import DESCRIPTION_MAX, INSTRUCTIONS_MAX, LABEL_MAX, skill_name
from app.export.js import slice16, trim, truthy
from app.export.js import text as js_text
from app.repositories import skill_versions as versions
from app.repositories.identity import write_audit

# Agents holding the skill (:s) in their draft or in the version that is live. Both
# matter: one is what a builder would lose, the other what changes under a running agent.
_HELD_IN_DRAFT = "(jsonb_typeof(a.draft_spec -> 'skills') = 'array' and a.draft_spec -> 'skills' ? {s})"
_HELD_IN_LIVE = """exists (
    select 1 from agent_versions v
     where v.agent_id = a.id and v.version = a.published_ver
       and jsonb_typeof(v.spec -> 'skills') = 'array' and v.spec -> 'skills' ? {s})"""


def _held(skill: str) -> str:
    return f"({_HELD_IN_DRAFT.format(s=skill)} or {_HELD_IN_LIVE.format(s=skill)})"


class SkillRefused(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


async def _one(session: AsyncSession, sql: str, **params: Any) -> dict[str, Any] | None:
    row = (await session.execute(text(sql), params)).mappings().first()
    return dict(row) if row else None


def _times(row: dict[str, Any], *keys: str) -> dict[str, Any]:
    for k in keys:
        if row.get(k) is not None:
            row[k] = to_iso_string(row[k])
    return row


def _js(v: Any) -> str:
    """String(v ?? "")."""
    return js_text(v if v is not None else "")


def _or(v: Any) -> str:
    """String(v || ""): any falsy value (0, false, "") is empty."""
    return js_text(v) if truthy(v) else ""


async def list_skills(session: AsyncSession, org_id: str) -> list[dict[str, Any]]:
    rows = (
        (
            await session.execute(
                text(
                    f"""select s.id::text, s.name, s.label, s.description, s.instructions, s.created_at, s.updated_at,
                               s.status, s.retired_at, us.name as author, s.version,
                               coalesce((select jsonb_array_length(v.files) from skill_versions v
                                          where v.skill_id = s.id and v.version = s.version), 0) as files,
                               (select count(*)::int from agents a
                                 where a.org_id = s.org_id and {_held("s.id::text")}) as used_by
                          from skills s
                          left join users us on us.id = s.created_by
                         where s.org_id = cast(:o as uuid)
                         order by s.label"""
                ),
                {"o": org_id},
            )
        )
        .mappings()
        .all()
    )
    return [_times(dict(r), "created_at", "updated_at", "retired_at") for r in rows]


async def create_skill(
    session: AsyncSession,
    *,
    org_id: str,
    user_id: str,
    user_name: str,
    label: Any,
    description: Any,
    instructions: Any,
    package: Package | None = None,
) -> dict[str, Any]:
    """A new skill, version 1. With `package`, one brought in: its name is its own, and its front
    matter and files come with it."""
    if not trim(_or(label)):
        raise SkillRefused(400, "Give the skill a name.")
    if not trim(_or(instructions)):
        raise SkillRefused(400, "A skill with no instructions has nothing to teach. Write the body.")
    name = package.name if package else skill_name(label)
    if not name:
        raise SkillRefused(400, "The name needs at least one letter or digit.")
    clash = await _one(
        session,
        "select label, status from skills where org_id = cast(:o as uuid) and name = :n",
        o=org_id,
        n=name,
    )
    if clash:
        raise SkillRefused(
            409,
            f'A retired skill, "{clash["label"]}", already answers to the name "{name}". '
            "Restore it, or pick another name."
            if clash["status"] == "retired"
            else f'"{clash["label"]}" already answers to the name "{name}". '
            "Agents call a skill by that name, so pick another.",
        )
    row = await _one(
        session,
        """insert into skills (org_id, name, label, description, instructions, created_by)
           values (cast(:o as uuid), :n, :l, :d, :i, cast(:u as uuid))
           returning id::text, name, label, description, instructions, created_at, updated_at""",
        o=org_id,
        n=name,
        l=slice16(trim(_js(label)), LABEL_MAX),
        d=slice16(trim(_or(description)), DESCRIPTION_MAX),
        i=slice16(_js(instructions), INSTRUCTIONS_MAX),
        u=user_id,
    )
    assert row is not None
    row["version"] = await versions.record(
        session,
        org_id,
        row["id"],
        user_id,
        "Imported" if package else "",
        extra=package.extra if package else None,
        files=package.files if package else None,
    )
    await write_audit(
        session, org_id, user_id, user_name, "Imported skill" if package else "Created skill", "skill", row["id"],
        {"name": name, "label": row["label"], **({"files": len(package.files)} if package else {})},
    )  # fmt: skip
    return _times(row, "created_at", "updated_at")


async def named(session: AsyncSession, org_id: str, name: str) -> dict[str, Any] | None:
    """The skill that answers to this name, and how many agents hold it."""
    return await _one(
        session,
        f"""select s.id::text, s.label, s.status, s.version,
                   (select count(*)::int from agents a where a.org_id = s.org_id and {_held("s.id::text")}) as used_by
              from skills s where s.org_id = cast(:o as uuid) and s.name = :n""",
        o=org_id,
        n=name,
    )


async def import_over(
    session: AsyncSession, *, org_id: str, user_id: str, user_name: str, skill_id: str, package: Package
) -> dict[str, Any]:
    """The package as the next version of the skill that has its name."""
    await versions.record(session, org_id, skill_id, None, versions.OUTSIDE)
    row = await _one(
        session,
        """update skills set label = :l, description = :d, instructions = :b, updated_at = now()
            where id = cast(:i as uuid) and org_id = cast(:o as uuid)
            returning id::text, name, label, description, instructions, created_at, updated_at""",
        i=skill_id,
        o=org_id,
        l=package.label,
        d=package.description,
        b=package.instructions,
    )
    assert row is not None
    row["version"] = await versions.record(
        session, org_id, skill_id, user_id, "Imported", extra=package.extra, files=package.files
    )
    await write_audit(
        session, org_id, user_id, user_name, "Imported skill", "skill", skill_id,
        {"name": row["name"], "label": row["label"], "version": row["version"], "files": len(package.files)},
    )  # fmt: skip
    return _times(row, "created_at", "updated_at")


async def restore_version(
    session: AsyncSession, *, org_id: str, user_id: str, user_name: str, skill_id: str, number: int
) -> dict[str, Any]:
    """What an earlier version was, as a new one: nothing in the history changes."""
    await versions.record(session, org_id, skill_id, None, versions.OUTSIDE)
    old = await versions.version(session, org_id, skill_id, number)
    if not old:
        raise SkillRefused(404, "That version does not exist.")
    clash = await _one(
        session,
        "select label from skills where org_id = cast(:o as uuid) and name = :n and id <> cast(:i as uuid)",
        o=org_id,
        n=old["name"],
        i=skill_id,
    )
    if clash:
        raise SkillRefused(409, f'"{clash["label"]}" now answers to the name "{old["name"]}". Rename it first.')
    row = await _one(
        session,
        """update skills set name = :n, label = :l, description = :d, instructions = :b, updated_at = now()
            where id = cast(:i as uuid) and org_id = cast(:o as uuid)
            returning id::text, name, label, description, instructions, created_at, updated_at""",
        i=skill_id,
        o=org_id,
        n=old["name"],
        l=old["label"],
        d=old["description"],
        b=old["instructions"],
    )
    assert row is not None
    row["version"] = await versions.record(
        session, org_id, skill_id, user_id, f"Version {number} brought back", extra=old["extra"], files=old["files"]
    )
    await write_audit(
        session, org_id, user_id, user_name, "Restored skill version", "skill", skill_id,
        {"label": row["label"], "from": number, "version": row["version"]},
    )  # fmt: skip
    return _times(row, "created_at", "updated_at")


async def change_files(
    session: AsyncSession,
    *,
    org_id: str,
    user_id: str,
    user_name: str,
    skill_id: str,
    add: dict[str, bytes],
    remove: list[str],
) -> int:
    """Files put into a skill or taken out of it, as its next version; the version's number."""
    await versions.record(session, org_id, skill_id, None, versions.OUTSIDE)
    listed = await versions.change_files(session, org_id, skill_id, add, remove)
    said = [*(f"added {p}" for p in add), *(f"removed {p}" for p in remove)]
    note = ", ".join(said[:3]) + (f" and {len(said) - 3} more" if len(said) > 3 else "")
    number = await versions.record(session, org_id, skill_id, user_id, note[:1].upper() + note[1:], files=listed)
    await session.execute(
        text("update skills set updated_at = now() where id = cast(:i as uuid) and org_id = cast(:o as uuid)"),
        {"i": skill_id, "o": org_id},
    )
    await write_audit(
        session, org_id, user_id, user_name, "Changed a skill's files", "skill", skill_id,
        {"version": number, "added": [*add][:20], "removed": remove[:20]},
    )  # fmt: skip
    return number


async def get_skill(session: AsyncSession, org_id: str, skill_id: str | None) -> dict[str, Any] | None:
    """The skill and the agents holding it, saying where: draft, live version, or both."""
    if skill_id is None:
        return None
    if await _one(
        session,
        "select id from skills where id = cast(:i as uuid) and org_id = cast(:o as uuid)",
        i=skill_id,
        o=org_id,
    ):
        await versions.record(session, org_id, skill_id, None, versions.OUTSIDE)
    skill = await _one(
        session,
        """select id::text, name, label, description, instructions, created_at, updated_at, version
             from skills where id = cast(:i as uuid) and org_id = cast(:o as uuid)""",
        i=skill_id,
        o=org_id,
    )
    if not skill:
        return None
    agents = (
        (
            await session.execute(
                text(
                    f"""select a.id::text, a.name, a.status, a.published_ver,
                               {_HELD_IN_DRAFT.format(s="cast(:s as text)")} as in_draft,
                               {_HELD_IN_LIVE.format(s="cast(:s as text)")} as in_live
                          from agents a
                         where a.org_id = cast(:o as uuid) and {_held("cast(:s as text)")}
                         order by a.name"""
                ),
                {"o": org_id, "s": skill_id},
            )
        )
        .mappings()
        .all()
    )
    history = await versions.history(session, org_id, skill_id)
    held = await versions.version(session, org_id, skill_id, skill["version"])
    return {
        "skill": _times(skill, "created_at", "updated_at"),
        "agents": [dict(a) for a in agents],
        "versions": history,
        "files": [{"path": f["path"], "size": f["size"]} for f in (held or {}).get("files") or []],
        "extra": (held or {}).get("extra") or {},
    }


async def edit_skill(
    session: AsyncSession,
    *,
    org_id: str,
    user_id: str,
    user_name: str,
    skill_id: str | None,
    label: Any,
    description: Any,
    instructions: Any,
    note: Any = None,
) -> dict[str, Any]:
    """Fields left out keep their value (`label ?? current.label`)."""
    current = (
        await _one(
            session,
            "select * from skills where id = cast(:i as uuid) and org_id = cast(:o as uuid)",
            i=skill_id,
            o=org_id,
        )
        if skill_id
        else None
    )
    if not current or not skill_id:
        raise SkillRefused(404, "Not found")
    # Written by the Next.js app since the last version here, or before there were versions.
    await versions.record(session, org_id, skill_id, None, versions.OUTSIDE)
    next_label = slice16(trim(_js(label if label is not None else current["label"])), LABEL_MAX)
    if not next_label:
        raise SkillRefused(400, "Give the skill a name.")
    # A skill brought in has its own name, which need not follow from its label: it changes only
    # when the label does.
    next_name = current["name"] if next_label == current["label"] else skill_name(next_label)
    if not next_name:
        raise SkillRefused(400, "The name needs at least one letter or digit.")
    if next_name != current["name"]:
        clash = await _one(
            session,
            "select label from skills where org_id = cast(:o as uuid) and name = :n and id <> cast(:i as uuid)",
            o=org_id,
            n=next_name,
            i=skill_id,
        )
        if clash:
            raise SkillRefused(409, f'"{clash["label"]}" already answers to the name "{next_name}". Pick another.')
    body = _js(instructions if instructions is not None else current["instructions"])
    row = await _one(
        session,
        """update skills set name = :n, label = :l, description = :d, instructions = :b, updated_at = now()
            where id = cast(:i as uuid) and org_id = cast(:o as uuid)
            returning id::text, name, label, description, instructions, created_at, updated_at""",
        i=skill_id,
        o=org_id,
        n=next_name,
        l=next_label,
        d=slice16(trim(_js(description if description is not None else current["description"])), DESCRIPTION_MAX),
        b=slice16(body, INSTRUCTIONS_MAX),
    )
    assert row is not None
    # Recorded with both sides, so the change is legible when an agent's behaviour is explained later.
    detail: dict[str, Any] = {"name": next_name, "label": next_label}
    if next_name != current["name"]:
        detail["renamedFrom"] = current["name"]
    detail["instructionsChanged"] = body != current["instructions"]
    detail["version"] = row["version"] = await versions.record(session, org_id, skill_id, user_id, _or(note))
    await write_audit(session, org_id, user_id, user_name, "Edited skill", "skill", skill_id, detail)
    return _times(row, "created_at", "updated_at")


async def delete_skill(
    session: AsyncSession, *, org_id: str, user_id: str, user_name: str, skill_id: str
) -> dict[str, Any]:
    """Agents keep the id in their spec and simply lose the know-how; the caller is
    told how many drafts were holding it."""
    skill = await _one(
        session,
        "select name, label from skills where id = cast(:i as uuid) and org_id = cast(:o as uuid)",
        i=skill_id,
        o=org_id,
    )
    assert skill is not None
    held = await _one(
        session,
        f"""select count(*)::int as n from agents a
             where a.org_id = cast(:o as uuid) and {_HELD_IN_DRAFT.format(s="cast(:s as text)")}""",
        o=org_id,
        s=skill_id,
    )
    affected = held["n"] if held else 0
    await session.execute(
        text("delete from skills where id = cast(:i as uuid) and org_id = cast(:o as uuid)"),
        {"i": skill_id, "o": org_id},
    )
    await versions.forget_unused(session, org_id)
    await write_audit(
        session, org_id, user_id, user_name, "Deleted skill", "skill", skill_id,
        {"name": skill["name"], "label": skill["label"], "agentsAffected": affected},
    )  # fmt: skip
    return {"ok": True, "label": skill["label"], "agentsAffected": affected}


async def set_retired(
    session: AsyncSession,
    *,
    org_id: str,
    user_id: str,
    user_name: str,
    can_publish: bool,
    skill_id: str | None,
    action: Any,
) -> dict[str, Any]:
    """Retire (anyone) or restore (owner and admins). Retiring keeps the skill and
    every agent's reference to it, so restoring puts everything back."""
    if action not in ("retire", "restore"):
        raise SkillRefused(400, "Choose retire or restore.")
    skill = (
        await _one(
            session,
            "select label, name, status from skills where id = cast(:i as uuid) and org_id = cast(:o as uuid)",
            i=skill_id,
            o=org_id,
        )
        if skill_id
        else None
    )
    if not skill:
        raise SkillRefused(404, "Not found")
    held = await _one(
        session,
        f"select count(*)::int as n from agents a where a.org_id = cast(:o as uuid) and {_held('cast(:s as text)')}",
        o=org_id,
        s=skill_id,
    )
    affected = held["n"] if held else 0
    if action == "retire":
        if skill["status"] == "retired":
            raise SkillRefused(409, "That skill is already retired.")
        new_status, verb = "retired", "Retired skill"
    else:
        if not can_publish:
            raise SkillRefused(
                403,
                "Only the workspace owner and admins can restore a skill, "
                "because every agent holding it starts using it again.",
            )
        if skill["status"] != "retired":
            raise SkillRefused(409, "That skill is not retired.")
        new_status, verb = "active", "Restored skill"
    updated = await _one(
        session,
        f"""update skills set status = :st, updated_at = now(),
                   retired_at = {"now()" if new_status == "retired" else "null"}
             where id = cast(:i as uuid) and org_id = cast(:o as uuid)
             returning id::text, label, status, retired_at""",
        st=new_status,
        i=skill_id,
        o=org_id,
    )
    assert updated is not None
    await write_audit(
        session, org_id, user_id, user_name, verb, "skill", skill_id,
        {"label": skill["label"], "name": skill["name"], "agentsAffected": affected},
    )  # fmt: skip
    return {"skill": _times(updated, "retired_at"), "agentsAffected": affected}
