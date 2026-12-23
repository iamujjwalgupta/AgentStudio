"""Sharing agents between workspaces: a port of src/app/api/shares (offering,
listing, accepting or declining, withdrawing). Nothing is copied until the
recipient accepts; the offer carries the reviewed (published) spec when there is
one, and no connections, skills or credentials."""

import json
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.tenancy import cross_workspace
from app.domain.spec import empty_spec
from app.export.js import or_, stringify
from app.repositories.identity import write_audit
from app.security import worker_keys
from app.tools.catalog import TOOLS


class ShareRefused(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


async def _one(session: AsyncSession, sql: str, **params: Any) -> dict[str, Any] | None:
    row = (await session.execute(text(sql), params)).mappings().first()
    return dict(row) if row else None


async def offer_agent(
    session: AsyncSession,
    *,
    org_id: str,
    org_name: str,
    user_id: str,
    user_name: str,
    agent_id: str,
    email: str,
    note: str,
) -> dict[str, Any]:
    """Records the offer and the audit entries on both sides; returns the share id, the
    recipient and the agent. Raises ShareRefused with the Next.js app's status and words."""
    agent = await _one(
        session,
        "select id::text, name, status, published_ver, draft_spec from agents"
        " where id = cast(:a as uuid) and org_id = cast(:o as uuid)",
        a=agent_id,
        o=org_id,
    )
    if not agent:
        raise ShareRefused(404, "Not found")

    # People can belong to several workspaces. The offer goes to the one they are
    # working in (accepting copies into whichever they are viewing at the time).
    with cross_workspace("finding the person an agent is offered to"):
        to = await _one(
            session,
            """select u.id::text, u.name, u.email, o.id::text as org_id, o.name as org_name
                 from users u
                 left join memberships m on m.user_id = u.id and m.org_id = u.active_org_id
                 join orgs o on o.id = coalesce(m.org_id, u.org_id)
                where u.email = :e""",
            e=email.strip().lower(),
        )
    if not to:
        raise ShareRefused(404, "No one with that email address has an account. They need to sign up first.")
    if to["id"] == user_id:
        raise ShareRefused(400, "That is your own account.")
    same = await _one(
        session,
        "select 1 as x from memberships where user_id = cast(:u as uuid) and org_id = cast(:o as uuid)",
        u=to["id"],
        o=org_id,
    )
    if same:
        raise ShareRefused(400, f"{to['name']} is already in this workspace and can see this agent.")
    dupe = await _one(
        session,
        "select id from agent_shares where agent_id = cast(:a as uuid) and to_user_id = cast(:u as uuid)"
        " and status = 'pending'",
        a=agent_id,
        u=to["id"],
    )
    if dupe:
        raise ShareRefused(409, f"{to['name']} already has this agent waiting to be accepted.")

    # The published version when there is one (the reviewed article), else the draft.
    spec: Any = agent["draft_spec"]
    source_version = None
    if agent["status"] == "published" and agent["published_ver"]:
        v = await _one(
            session,
            "select spec, version from agent_versions where agent_id = cast(:a as uuid) and version = :v",
            a=agent_id,
            v=agent["published_ver"],
        )
        if v:
            spec, source_version = v["spec"], v["version"]

    share_id = (
        await session.execute(
            text(
                """insert into agent_shares
                     (agent_id, agent_name, spec, source_version, from_org_id, from_user_id, from_user_name,
                      from_org_name, to_user_id, to_org_id, note)
                   values (cast(:a as uuid), :name, cast(:spec as jsonb), :ver, cast(:fo as uuid), cast(:fu as uuid),
                           :fun, :fon, cast(:tu as uuid), cast(:to as uuid), :note)
                   returning id::text"""
            ),
            {
                "a": agent_id,
                "name": agent["name"],
                "spec": json.dumps(worker_keys.without(spec)),
                "ver": source_version,
                "fo": org_id,
                "fu": user_id,
                "fun": user_name,
                "fon": org_name,
                "tu": to["id"],
                "to": to["org_id"],
                "note": (note or "")[:500],
            },
        )
    ).scalar_one()

    await write_audit(
        session, org_id, user_id, user_name, "Shared agent", "agent", agent_id,
        {"agent": agent["name"], "to": to["email"], "toWorkspace": to["org_name"], "version": source_version},
    )  # fmt: skip
    return {"id": share_id, "to": to, "agent": agent}


# ---- the Shares page ------------------------------------------------------------------


async def list_shares(session: AsyncSession, user_id: str, org_id: str, *, here_only: bool = False) -> dict[str, Any]:
    """Everything sent to this person (`here_only`: in this workspace), and everything this
    workspace has sent."""
    incoming = [
        dict(r)
        for r in (
            await session.execute(
                text(
                    """select id::text, agent_name, spec, note, status, from_user_name, from_org_name, created_at,
                              decided_at, accepted_agent_id::text, source_version
                         from agent_shares
                        where to_user_id = cast(:u as uuid) and (not :here or to_org_id = cast(:o as uuid))
                        order by created_at desc"""
                ),
                {"u": user_id, "here": here_only, "o": org_id},
            )
        ).mappings()
    ]
    for r in incoming:
        r["spec"] = worker_keys.without(r["spec"])  # an offer made before keys were left out of them
        # What the agent would bring, in words: the actions it may take, by their labels.
        tools = r["spec"].get("tools") if isinstance(r["spec"], dict) else None
        r["tool_labels"] = [
            TOOLS[t["id"]].label
            if isinstance(t, dict) and t.get("id") in TOOLS
            else (t.get("id") if isinstance(t, dict) else None)
            for t in (tools if isinstance(tools, list) else [])
        ]
    with cross_workspace("the names of the workspaces agents were offered to"):
        outgoing = [
            dict(r)
            for r in (
                await session.execute(
                    text(
                        """select s.id::text, s.agent_id::text, s.agent_name, s.note, s.status, s.created_at,
                                  s.decided_at, s.source_version, us.email as to_email, us.name as to_name,
                                  o.name as to_org_name
                             from agent_shares s
                             join users us on us.id = s.to_user_id
                             join orgs o on o.id = s.to_org_id
                            where s.from_org_id = cast(:o as uuid) order by s.created_at desc"""
                    ),
                    {"o": org_id},
                )
            ).mappings()
        ]
    return {"incoming": incoming, "outgoing": outgoing}


async def _share(session: AsyncSession, share_id: str, column: str, value: str) -> dict[str, Any] | None:
    return await _one(
        session,
        "select id::text as id, agent_id::text as agent_id, agent_name, spec, status, from_user_name,"
        " from_org_name, from_org_id::text as from_org_id, to_org_id::text as to_org_id"
        f" from agent_shares where id = cast(:id as uuid) and {column} = cast(:v as uuid)",
        id=share_id,
        v=value,
    )


async def decide(
    session: AsyncSession,
    *,
    share_id: str,
    action: str,
    user_id: str,
    user_name: str,
    user_email: str,
    org_id: str,
    here_only: bool = False,
) -> dict[str, Any]:
    """Accept or decline an offer; only the person it was sent to may. Accepting copies
    the snapshotted spec into their workspace as a draft with its sources and skills
    cleared: those ids belong to the sending workspace and mean nothing here."""
    share = await _share(session, share_id, "to_user_id", user_id)
    if not share or (here_only and share["to_org_id"] != org_id):
        raise ShareRefused(404, "Not found")
    if share["status"] != "pending":
        raise ShareRefused(409, f"This share was already {share['status']}.")

    if action == "decline":
        await session.execute(
            text("update agent_shares set status = 'declined', decided_at = now() where id = cast(:id as uuid)"),
            {"id": share_id},
        )
        await write_audit(
            session, org_id, user_id, user_name, "Declined a shared agent", "agent", None,
            {"agent": share["agent_name"], "from": share["from_user_name"]},
        )  # fmt: skip
        with cross_workspace("telling the workspace that offered the agent"):
            await write_audit(
                session, share["from_org_id"], user_id, user_name, "Shared agent was declined", "agent",
                share["agent_id"],
                {"agent": share["agent_name"], "by": user_email},
            )  # fmt: skip
        return {"ok": True, "status": "declined"}

    incoming = share["spec"] if isinstance(share["spec"], dict) else {}
    # Offers made before keys were left out may still carry one.
    spec = worker_keys.without({**empty_spec(), **incoming, "sources": [], "skills": []})
    copy_id = (
        await session.execute(
            text(
                """insert into agents (org_id, name, description, archetype, owner_id, draft_spec, status)
                   values (cast(:o as uuid), :n, :d, :a, cast(:u as uuid), cast(:s as jsonb), 'draft')
                   returning id::text"""
            ),
            {
                "o": org_id,
                "n": or_(spec.get("name"), share["agent_name"]),
                "d": or_(spec.get("purpose"), ""),
                "a": or_(spec.get("archetype"), "analyst"),
                "u": user_id,
                "s": stringify(spec),
            },
        )
    ).scalar_one()
    await session.execute(
        text(
            "update agent_shares set status = 'accepted', decided_at = now(), accepted_agent_id = cast(:a as uuid)"
            " where id = cast(:id as uuid)"
        ),
        {"id": share_id, "a": copy_id},
    )
    await write_audit(
        session, org_id, user_id, user_name, "Accepted a shared agent", "agent", copy_id,
        {"agent": share["agent_name"], "from": share["from_user_name"], "fromWorkspace": share["from_org_name"]},
    )  # fmt: skip
    with cross_workspace("telling the workspace that offered the agent"):
        await write_audit(
            session, share["from_org_id"], user_id, user_name, "Shared agent was accepted", "agent", share["agent_id"],
            {"agent": share["agent_name"], "by": user_email},
        )  # fmt: skip
    return {"ok": True, "status": "accepted", "agentId": copy_id}


async def withdraw(session: AsyncSession, *, share_id: str, user_id: str, user_name: str, org_id: str) -> None:
    """The sending workspace takes back an offer that has not been decided yet."""
    share = await _share(session, share_id, "from_org_id", org_id)
    if not share:
        raise ShareRefused(404, "Not found")
    if share["status"] != "pending":
        raise ShareRefused(409, f"This share was already {share['status']} and cannot be withdrawn.")
    await session.execute(
        text("update agent_shares set status = 'revoked', decided_at = now() where id = cast(:id as uuid)"),
        {"id": share_id},
    )
    await write_audit(
        session, org_id, user_id, user_name, "Withdrew a shared agent", "agent", share["agent_id"],
        {"agent": share["agent_name"]},
    )  # fmt: skip
