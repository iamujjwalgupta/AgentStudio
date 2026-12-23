"""Turning a reviewer's correction into a skill: drafting it from the rejected action
and the reviewer's note, then saving it to the library and giving it to the agent.
Ports of src/app/api/skills/synthesize and src/app/api/skills/save-and-attach, with
the same answers ({"error": ...} on refusal)."""

import contextlib
import json
import secrets
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import text

from app.api.deps import CurrentUser, Session
from app.api.runs import js_row
from app.domain.skills import DESCRIPTION_MAX, INSTRUCTIONS_MAX, LABEL_MAX, skill_name
from app.engine.context import Deps
from app.engine.run_start import is_uuid
from app.export.js import slice16, stringify, trim, truthy
from app.export.js import text as js_text
from app.llm.drafting import draft_skill_from_correction, drafting_error
from app.repositories.identity import write_audit
from app.repositories.skill_versions import record

router = APIRouter(tags=["skills"])

NO_NOTE = "Provide a reviewer comment or correction note explaining why this action was rejected/modified."


def _str(v: Any) -> str:
    """String(v || "")."""
    return js_text(v) if truthy(v) else ""


class SynthesizeIn(BaseModel):
    approvalId: Any = None  # noqa: N815 - the Next.js app's field names
    comment: Any = None
    agentId: Any = None  # noqa: N815
    agentName: Any = None  # noqa: N815
    agentPurpose: Any = None  # noqa: N815
    tool: Any = None
    payload: Any = None
    runInput: Any = None  # noqa: N815


@router.post("/skills/synthesize", operation_id="skillFromCorrection", response_model=None)
async def synthesize(body: SynthesizeIn, request: Request, user: CurrentUser, session: Session) -> JSONResponse:
    """Drafts a skill from a correction: an approval's rejected action and note (by
    approvalId; `comment` overrides the stored note), or one described in full."""
    if body.approvalId:
        row = (
            (
                await session.execute(
                    text(
                        """select ap.tool, ap.payload, ap.comment, r.input as run_input, r.agent_id::text as agent_id,
                                  a.name as agent_name, a.description as agent_purpose
                             from approvals ap
                             join runs r on r.id = ap.run_id
                             join agents a on a.id = r.agent_id
                            where ap.id = cast(:i as uuid) and ap.org_id = cast(:o as uuid)
                              and ap.kind = 'action'"""
                    ),
                    {"i": body.approvalId, "o": user.org_id},
                )
            )
            .mappings()
            .first()
            if is_uuid(body.approvalId)
            else None
        )
        if not row:
            return JSONResponse({"error": "Approval record not found."}, status_code=404)
        comment = trim(_str(body.comment) or _str(row["comment"]))
        if not comment:
            return JSONResponse({"error": NO_NOTE}, status_code=400)
        target = row["agent_id"]
        ctx = {
            "agentName": row["agent_name"],
            "agentPurpose": row["agent_purpose"],
            "tool": row["tool"],
            "payload": row["payload"],
            "comment": comment,
            "runInput": row["run_input"],
        }
    else:
        if not trim(_str(body.comment)):
            return JSONResponse({"error": NO_NOTE}, status_code=400)
        target = body.agentId if truthy(body.agentId) else None
        ctx = {
            "agentName": _str(body.agentName) or "Agent",
            "agentPurpose": body.agentPurpose if truthy(body.agentPurpose) else "",
            "tool": _str(body.tool) or "action",
            "payload": body.payload,
            "comment": trim(js_text(body.comment)),
            "runInput": body.runInput if truthy(body.runInput) else "",
        }

    try:
        draft = await draft_skill_from_correction(
            session, request.app.state.http, Deps.of(request.app).keys, user.org_id, ctx, user.id
        )
    except Exception as e:  # noqa: BLE001 - every failure is told, in words for who is asking
        await session.commit()  # what was recorded on the way (the workspace key's default, alerts)
        return JSONResponse(
            {"error": drafting_error(e, user.can_manage_members, "Failed to synthesize skill from correction.")},
            status_code=500,
        )
    await session.commit()
    return JSONResponse({"draft": draft, "agentId": target})


class SaveIn(BaseModel):
    label: Any = None
    description: Any = None
    instructions: Any = None
    agentId: Any = None  # noqa: N815
    attachImmediately: Any = True  # noqa: N815


def _suffix() -> str:
    """Math.random().toString(36).slice(2, 6): four base-36 characters."""
    return "".join(secrets.choice("0123456789abcdefghijklmnopqrstuvwxyz") for _ in range(4))


@router.post("/skills/save-and-attach", operation_id="saveSkillFromCorrection", response_model=None)
async def save_and_attach(body: SaveIn, user: CurrentUser, session: Session) -> JSONResponse:
    """Saves a drafted skill to the library and, unless told not to, adds it to the
    agent's draft so its next run can load it."""
    if not trim(_str(body.label)):
        return JSONResponse({"error": "Give the skill a name."}, status_code=400)
    if not trim(_str(body.instructions)):
        return JSONResponse({"error": "A skill with no instructions has nothing to teach."}, status_code=400)

    base = skill_name(body.label) or "corrective-policy"
    # A skill with this name already in the workspace: a short random suffix keeps both.
    name = base
    taken = (
        await session.execute(
            text("select id from skills where org_id = cast(:o as uuid) and name = :n"), {"o": user.org_id, "n": name}
        )
    ).first()
    if taken:
        name = f"{slice16(base, 50)}-{_suffix()}"

    skill = js_row(
        (
            await session.execute(
                text(
                    """insert into skills (org_id, name, label, description, instructions, created_by)
                       values (cast(:o as uuid), :n, :l, :d, :i, cast(:u as uuid))
                       returning id, name, label, description, instructions, created_at, updated_at"""
                ),
                {
                    "o": user.org_id,
                    "n": name,
                    "l": slice16(trim(js_text(body.label)), LABEL_MAX),
                    "d": slice16(trim(_str(body.description)), DESCRIPTION_MAX),
                    "i": slice16(js_text(body.instructions), INSTRUCTIONS_MAX),
                    "u": user.id,
                },
            )
        )
        .mappings()
        .one()
    )

    await record(session, user.org_id, str(skill["id"]), user.id, "From a correction")

    attached = False
    agent_name: str | None = None
    if truthy(body.agentId) and truthy(body.attachImmediately):
        agent = (
            (
                await session.execute(
                    text(
                        """select id::text as id, name, draft_spec from agents
                            where id = cast(:a as uuid) and org_id = cast(:o as uuid)"""
                    ),
                    {"a": body.agentId, "o": user.org_id},
                )
            )
            .mappings()
            .first()
            if is_uuid(body.agentId)
            else None
        )
        if agent:
            agent_name = agent["name"]
            spec = agent["draft_spec"] or {}
            if isinstance(spec, str):
                with contextlib.suppress(ValueError):
                    spec = json.loads(spec)
            spec = spec if isinstance(spec, dict) else {}
            raw = spec.get("skills")
            held: list[Any] = raw if isinstance(raw, list) else []
            if skill["id"] not in held:
                spec["skills"] = [*held, skill["id"]]
                await session.execute(
                    text(
                        """update agents set draft_spec = cast(:s as jsonb), updated_at = now()
                            where id = cast(:a as uuid) and org_id = cast(:o as uuid)"""
                    ),
                    {"s": stringify(spec), "a": agent["id"], "o": user.org_id},
                )
                attached = True

    await write_audit(
        session,
        user.org_id,
        user.id,
        user.name,
        "Created skill from human feedback",
        "skill",
        skill["id"],
        {
            "name": skill["name"],
            "label": skill["label"],
            "attachedToAgentId": body.agentId if attached else None,
            "attachedToAgentName": agent_name if attached else None,
        },
    )
    await session.commit()
    return JSONResponse({"skill": skill, "attached": attached, "agentName": agent_name})
