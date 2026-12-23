"""Held actions waiting for a person, and who may decide them: a port of GET
/api/approvals and src/lib/approvals.ts.

Approving is a separate duty from building: approvers review what agents want to
do, and the owner always can, so a workspace never locks itself out of its own
runs. The person who started a run does not decide what it does, unless nobody
else can, in which case the decision is allowed and stamped as self-approved.

Deciding (which carries out the approved action and resumes the run) is in
app/api/approvals.py.

Outcome checks ("Did this happen?", app/engine/outcome_checks.py) are listed here too,
marked by kind and put first while they wait: a run is stopped behind each one. They ask
for a fact, not a judgement, so the person who started the run may answer (no four-eyes).
"""

from typing import Any, Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.mcp import tools_named

CANNOT_DECIDE = "Only the workspace owner and people with the approver role can decide a held action."

Filter = Literal["pending", "decided", "all"]

_WHERE: dict[str, str] = {
    "pending": "ap.org_id = cast(:o as uuid) and ap.status = 'pending'"
    " order by (ap.kind = 'outcome_check') desc, ap.created_at asc",
    "decided": "ap.org_id = cast(:o as uuid) and ap.status in ('approved', 'rejected')"
    " order by coalesce(ap.decided_at, ap.created_at) desc limit 50",
    "all": "ap.org_id = cast(:o as uuid) order by ap.created_at desc limit 100",
}


def can_decide(is_owner: bool, role: str) -> bool:
    return is_owner or role == "approver"


def own_run_reason(others: int) -> str:
    who = "is 1 other person" if others == 1 else f"are {others} other people"
    return f"You started this run, so someone else must decide what it does. There {who} in this workspace who can."


async def other_approver_count(session: AsyncSession, org_id: str, except_user_id: str) -> int:
    """How many people other than this one could decide in this workspace."""
    return int(
        (
            await session.execute(
                text(
                    """select count(*)::int from memberships m join orgs o on o.id = m.org_id
                        where m.org_id = cast(:o as uuid) and (m.role = 'approver' or o.owner_id = m.user_id)
                          and m.user_id <> cast(:u as uuid)"""
                ),
                {"o": org_id, "u": except_user_id},
            )
        ).scalar_one()
    )


async def list_approvals(
    session: AsyncSession, *, org_id: str, user_id: str, is_owner: bool, role: str, status: str | None
) -> dict[str, Any]:
    """What is waiting (or was decided), for everyone in the workspace to see; the
    reason a person cannot act on one travels with it."""
    where = _WHERE.get(status or "pending", _WHERE["pending"])  # anything else means pending, as in Next.js
    rows = (
        (
            await session.execute(
                text(
                    f"""select ap.id::text, ap.run_id::text, ap.org_id::text, ap.tool, ap.tool_use_id, ap.payload,
                               ap.impact, ap.status, ap.comment, ap.decided_by::text, ap.decided_at, ap.created_at,
                               ap.self_approved, ap.kind, r.agent_id::text, r.started_by::text, r.parent_run_id::text,
                               -- Text from outside the run read before asking that tries to instruct the agent.
                               (select jsonb_agg(jsonb_build_object('title', w.title, 'flags', w.flags) order by w.idx)
                                  from run_steps w where w.run_id in (ap.run_id, r.parent_run_id)
                                   and w.flags is not null and w.created_at <= ap.created_at) as warnings,
                               a.name as agent_name, left(r.input, 1200) as run_input, r.status as run_status,
                               us.name as started_by_name, ud.name as decided_by_name, pa.name as parent_agent_name
                          from approvals ap
                          join runs r on r.id = ap.run_id
                          join agents a on a.id = r.agent_id
                          left join runs pr on pr.id = r.parent_run_id
                          left join agents pa on pa.id = pr.agent_id
                          left join users us on us.id = r.started_by
                          left join users ud on ud.id = ap.decided_by
                         where {where}"""
                ),
                {"o": org_id},
            )
        )
        .mappings()
        .all()
    )
    eligible = can_decide(is_owner, role)
    others = await other_approver_count(session, org_id, user_id) if eligible else 0

    out = []
    named = await tools_named(session, org_id, [r["tool"] for r in rows])
    for r in rows:
        mine = r["started_by"] == user_id
        if r["kind"] == "outcome_check":
            blocked = None if eligible else CANNOT_DECIDE
            mine = False  # a fact, not a judgement: answered by whoever can decide, no self-approval stamp
        else:
            blocked = CANNOT_DECIDE if not eligible else own_run_reason(others) if mine and others > 0 else None
        tool = named.get(r["tool"])
        out.append(
            {
                **r,
                "tool_label": tool.label if tool else r["tool"],
                "tool_risk": tool.risk if tool else "medium",
                "canDecide": blocked is None,
                "blocked": blocked,
                "selfWouldApprove": eligible and mine and others == 0,
            }
        )
    return {"approvals": out, "canDecide": eligible}


async def decision_check(
    session: AsyncSession, *, org_id: str, user_id: str, is_owner: bool, role: str, started_by: str | None
) -> tuple[bool, bool, str | None]:
    """Whether this person may decide this approval: (allowed, self_approved, reason).

    Segregation of duties: the person who started a run does not decide what that run
    wants to do, unless nobody else can, in which case the decision is allowed and
    stamped as self-approved rather than deadlocking the workspace."""
    if not can_decide(is_owner, role):
        return False, False, CANNOT_DECIDE
    if started_by != user_id:
        return True, False, None
    others = await other_approver_count(session, org_id, user_id)
    if others > 0:
        return False, False, own_run_reason(others)
    return True, True, None
