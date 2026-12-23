"""Agents: the list, the quick look, retiring / restoring, exporting and deleting.
Same paths, parameters, rules and messages as the Next.js app."""

import json
import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel
from sqlalchemy import text

from app.api.deps import CurrentUser, Session
from app.domain.agent_perms import can_delete_agent, delete_denied_reason
from app.domain.schedule import to_iso_string
from app.export.bundle import RUNTIMES, TARGETS, create_export_zip, generate_export_bundle
from app.export.js import stringify, truthy
from app.export.prompt import SpecError
from app.repositories import agent_detail as detail
from app.repositories.agents import ListQuery, list_agents_page
from app.repositories.identity import write_audit
from app.repositories.skill_versions import contents
from app.repositories.skills import skills_for, spec_skill_ids
from app.schemas.agents import AgentListPage
from app.security.passwords import verify_password

router = APIRouter(tags=["agents"])


def _int(value: str | None) -> int | None:
    """Lenient like the Next.js route (Number(x) || default): "abc" or "" means the default."""
    try:
        return int(value) if value else None
    except ValueError:
        return None


@router.get("/agents/list", operation_id="listAgents", response_model=AgentListPage, response_model_exclude_unset=True)
async def list_agents(
    user: CurrentUser,
    session: Session,
    q: str | None = None,
    archetype: str | None = None,
    status: str | None = None,
    industry: str | None = None,
    process: str | None = None,
    flag: str | None = None,
    sort: str | None = None,
    page: str | None = None,
    pageSize: str | None = None,  # noqa: N803 - the Next.js app's parameter name
    meta: str | None = None,
) -> dict:
    """One page of the agents in the workspace being viewed, filtered, searched and sorted.

    Unknown values fall back to their defaults. With meta (the default; meta=0 turns it
    off) the response also carries the summary bar's numbers and the filter counts.
    """
    query = ListQuery.clean(
        q=q,
        archetype=archetype,
        status=status,
        industry=industry,
        process=process,
        flag=flag,
        sort=sort,
        page=_int(page),
        page_size=_int(pageSize),
        meta=meta != "0",
    )
    return await list_agents_page(session, user.org_id, query)


# ---- one agent: quick look, retire / restore ---------------------------------------


class RetireIn(BaseModel):
    action: str | None = None


def _valid_id(agent_id: str) -> str:
    try:
        return str(uuid.UUID(agent_id))
    except ValueError:
        raise HTTPException(status_code=404, detail="Not found") from None


@router.get("/agents/{agent_id}/summary", operation_id="agentSummary")
async def agent_summary(agent_id: str, user: CurrentUser, session: Session) -> dict:
    """What the Agents list's quick look shows: the live version's tools, data, skills
    and schedule, and the last five runs."""
    agent = await detail.get_agent(session, user.org_id, _valid_id(agent_id))
    if not agent:
        raise HTTPException(status_code=404, detail="Not found")
    return await detail.summary(session, user.org_id, agent)


@router.post("/agents/{agent_id}/retire", operation_id="retireAgent")
async def retire_agent(agent_id: str, body: RetireIn, user: CurrentUser, session: Session) -> dict:
    """Retire an agent ({"action": "retire"}) or bring it back ({"action": "restore"}).

    Retiring stops it running, on a schedule or by hand, and keeps every version, run
    and approval it produced. Anyone may retire: a safety valve must never be harder to
    reach than the risky action. Restoring puts it back into production, so it needs the
    same authority as publishing.
    """
    if body.action not in ("retire", "restore"):
        raise HTTPException(status_code=400, detail="Choose retire or restore.")
    agent = await detail.get_agent(session, user.org_id, _valid_id(agent_id))
    if not agent:
        raise HTTPException(status_code=404, detail="Not found")

    if body.action == "retire":
        if agent["status"] == "retired":
            raise HTTPException(status_code=409, detail="That agent is already retired.")
        await detail.set_status(session, user.org_id, agent["id"], "retired")
        await detail.sync_schedule(session, agent["id"])
        runs = await detail.run_count(session, agent["id"])
        await write_audit(
            session, user.org_id, user.id, user.name, "Retired agent", "agent", agent["id"],
            {"name": agent["name"], "wasVersion": agent["published_ver"], "runsKept": runs},
        )  # fmt: skip
        await session.commit()
        return {"ok": True, "status": "retired"}

    if not user.can_publish:
        raise HTTPException(
            status_code=403,
            detail="Only the workspace owner and admins can restore an agent, because it goes live again.",
        )
    if agent["status"] != "retired":
        raise HTTPException(status_code=409, detail="That agent is not retired.")
    # Back to what it was: live again if it had a published version, else a draft.
    back = "published" if agent["published_ver"] else "draft"
    await detail.set_status(session, user.org_id, agent["id"], back)
    sched = await detail.sync_schedule(session, agent["id"])
    audit_detail = {"name": agent["name"], "status": back}
    if sched["next"]:
        audit_detail["nextRun"] = to_iso_string(sched["next"])
    await write_audit(session, user.org_id, user.id, user.name, "Restored agent", "agent", agent["id"], audit_detail)
    await session.commit()
    return {"ok": True, "status": back, "schedule": sched}


# ---- export ------------------------------------------------------------------------------

WITHHELD = (
    "_Instructions withheld from this export: only workspace admins can export skill content._\n\n"
    'Request a download of "{label}" on the Skills page of Agent Studio; an admin must approve it.'
)
INCOMPLETE = "This agent's definition is incomplete, so it cannot be exported."


@router.get("/agents/{agent_id}/export", operation_id="exportAgent", response_model=None)
async def export_agent(
    agent_id: str,
    user: CurrentUser,
    session: Session,
    target: str | None = None,
    runtime: str | None = None,
    format: str | None = None,  # noqa: A002 - the Next.js app's parameter name
) -> Response:
    """The agent as a package that runs on its own: format=json for the preview, else a
    zip download (recorded in the audit trail). The published version when there is
    one, else the draft. Skill instructions leave the workspace only for admins."""
    agent = await detail.get_agent(session, user.org_id, _valid_id(agent_id))
    if not agent:
        raise HTTPException(status_code=404, detail="Agent not found")
    target = target if target in TARGETS else "gcp"
    runtime = runtime if runtime in RUNTIMES else "container"
    fmt = format or "zip"

    spec: Any = agent["draft_spec"]
    if isinstance(spec, str):
        spec = json.loads(spec)
    version = agent["published_ver"]
    if version:
        live = await detail.version_spec_raw(session, agent["id"], version)
        if truthy(live):
            spec = live
    if not truthy(spec):
        raise HTTPException(status_code=400, detail="No agent spec found to export.")
    if not isinstance(spec, dict):
        raise HTTPException(status_code=400, detail=INCOMPLETE)

    granted = await skills_for(session, user.org_id, spec_skill_ids(spec))
    withheld = not user.can_publish and len(granted) > 0
    skills = (
        [{**s, "contents": await contents(session, user.org_id, s["files"])} for s in granted]
        if user.can_publish
        else [{**s, "files": [], "instructions": WITHHELD.format(label=s["label"])} for s in granted]
    )
    connections = [
        dict(r)
        for r in (
            await session.execute(
                text("select id::text, name, kind from connections where org_id = cast(:o as uuid)"),
                {"o": user.org_id},
            )
        ).mappings()
    ]
    try:
        bundle = generate_export_bundle(
            spec=spec,
            agent_name=agent["name"] or spec.get("name"),
            version=version or None,
            target=target,
            runtime=runtime,
            skills=skills,
            skills_withheld=withheld,
            connections=connections,
        )
    except SpecError:
        raise HTTPException(status_code=400, detail=INCOMPLETE) from None

    if fmt == "json":
        # Through the JavaScript-compatible encoder: the files show as they will be written.
        return Response(stringify({"bundle": bundle}), media_type="application/json")

    data = create_export_zip(bundle)
    await write_audit(
        session, user.org_id, user.id, user.name, "Exported agent", "agent", agent["id"],
        {"name": bundle["agentName"], "version": bundle["version"], "target": bundle["target"],
         "runtime": bundle["runtime"], "skillsWithheld": withheld},
    )  # fmt: skip
    await session.commit()
    return Response(
        data,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{bundle["slug"]}-{bundle["target"]}.zip"',
            "Cache-Control": "no-store",
        },
    )


# ---- delete --------------------------------------------------------------------------------


class DeleteIn(BaseModel):
    password: str | None = None


@router.delete("/agents/{agent_id}", operation_id="deleteAgent")
async def delete_agent(agent_id: str, user: CurrentUser, session: Session, body: DeleteIn | None = None) -> dict:
    """Deletes an agent with its versions, runs, run steps and approvals. Two gates,
    both enforced here: the caller must be allowed to delete this agent (an admin, or
    its creator while it has never been published), and must re-enter their password."""
    agent_id = _valid_id(agent_id)
    target = (
        (
            await session.execute(
                text(
                    "select name, owner_id::text, published_ver from agents"
                    " where id = cast(:a as uuid) and org_id = cast(:o as uuid)"
                ),
                {"a": agent_id, "o": user.org_id},
            )
        )
        .mappings()
        .first()
    )
    if not target:
        raise HTTPException(status_code=404, detail="Not found")
    if not can_delete_agent(user.id, user.can_publish, dict(target)):
        raise HTTPException(status_code=403, detail=delete_denied_reason(dict(target)))

    password = (body.password if body else None) or ""
    if not password:
        raise HTTPException(status_code=400, detail="Enter your password to confirm.")
    stored = (
        await session.execute(text("select password_hash from users where id = cast(:u as uuid)"), {"u": user.id})
    ).scalar_one_or_none()
    if not stored or not verify_password(password, stored):
        # A failed confirmation is itself worth recording.
        await write_audit(
            session, user.org_id, user.id, user.name, "Failed password confirmation on agent deletion", "agent",
            agent_id, {},
        )  # fmt: skip
        await session.commit()
        raise HTTPException(status_code=403, detail="That password is not correct.")

    runs = await detail.run_count(session, agent_id)
    await session.execute(
        text("delete from agents where id = cast(:a as uuid) and org_id = cast(:o as uuid)"),
        {"a": agent_id, "o": user.org_id},
    )
    # Written after the delete so the audit trail outlives the agent it describes.
    await write_audit(
        session, user.org_id, user.id, user.name, "Deleted agent", "agent", agent_id,
        {"name": target["name"], "runsRemoved": runs, "wasPublished": target["published_ver"] is not None},
    )  # fmt: skip
    await session.commit()
    return {"ok": True, "name": target["name"]}
