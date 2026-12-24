"""The platform administrators' own pages: the directory of workspaces, people, administrators and
the trail of what administrators did.

What is read here about a workspace is who it belongs to, how big it is and what it spends. What
is in it (agents, runs, files, conversations, connections) is not, except its runs while its owner
gives leave (app/repositories/support.py).
"""

import re
import secrets
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.platform_policy import Policy
from app.domain.schedule import to_iso_string
from app.domain.security_policy import NEW_WORKSPACE
from app.repositories import sessions
from app.repositories.identity import write_audit
from app.repositories.members import INVITE_DAYS
from app.repositories.platform import write_platform_audit
from app.repositories.security_policy import save_policy as save_security_policy

PAGE = 50
Actor = dict[str, Any]
Org = tuple[str, str]
_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


class PlatformRefused(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


async def _one(session: AsyncSession, sql: str, **p: Any) -> dict[str, Any] | None:
    row = (await session.execute(text(sql), p)).mappings().first()
    return dict(row) if row else None


async def _all(session: AsyncSession, sql: str, **p: Any) -> list[dict[str, Any]]:
    return [dict(r) for r in (await session.execute(text(sql), p)).mappings().all()]


async def _do(session: AsyncSession, sql: str, **p: Any) -> None:
    await session.execute(text(sql), p)


def _iso(v: datetime | None) -> str | None:
    return to_iso_string(v) if v else None


def _like(q: str) -> str:
    return "%" + re.sub(r"[%_\\]", lambda m: "\\" + m.group(0), q.strip()[:200]) + "%"


async def both(
    session: AsyncSession,
    actor: Actor,
    org: Org,
    action: str,
    entity: str,
    detail: dict[str, Any] | None = None,
    entity_id: str | None = None,
) -> None:
    """In the platform's trail and in the workspace's own: what is done to a workspace is no
    secret from it. `entity_id`: what it was done to, when that is not the workspace itself."""
    about = entity_id or org[0]
    await write_platform_audit(session, actor, action, entity, about, org=org, detail=detail)
    await write_audit(session, org[0], actor["id"], f"{actor['name']} (platform)", action, entity, about, detail)


# ── workspaces ─────────────────────────────────────────────────────────────────

_MONTH = """(select coalesce(sum(e.cost_usd), 0)::float8 from usage_events e
              where e.org_id = o.id and not e.replayed
                and e.at >= date_trunc('month', now() at time zone coalesce(o.timezone, 'UTC'))
                            at time zone coalesce(o.timezone, 'UTC'))"""
_WORKSPACE = f"""o.id::text as id, o.name, o.created_at, u.id::text as owner_id, u.name as owner_name,
    u.email as owner_email, c.suspended_at, c.suspended_why, c.monthly_usd::float8 as monthly_usd,
    (select count(*)::int from memberships m where m.org_id = o.id) as members,
    (select count(*)::int from agents a where a.org_id = o.id and a.status = 'published') as agents,
    (select count(*)::int from runs r where r.org_id = o.id and r.eval_result_id is null
        and r.started_at >= now() - interval '30 days') as runs,
    {_MONTH} as spent,
    coalesce(i.enabled, false) as sso, coalesce(i.enabled and i.required, false) as sso_required,
    exists (select 1 from scim_tokens t where t.org_id = o.id and t.revoked_at is null) as directory"""
_FROM = """from orgs o left join users u on u.id = o.owner_id left join org_controls c on c.org_id = o.id
    left join workspace_identity i on i.org_id = o.id"""


def _workspace(r: dict[str, Any], policy: Policy) -> dict[str, Any]:
    own = r["monthly_usd"]
    return {
        "id": r["id"],
        "name": r["name"],
        "createdAt": _iso(r["created_at"]),
        "owner": {"id": r["owner_id"], "name": r["owner_name"], "email": r["owner_email"]} if r["owner_id"] else None,
        "suspendedAt": _iso(r["suspended_at"]),
        "suspendedWhy": r["suspended_why"] if r["suspended_at"] else None,
        "members": r["members"],
        "publishedAgents": r["agents"],
        "runs30Days": r["runs"],
        "spentThisMonth": r["spent"],
        "ownLimit": own,
        "limit": own if own is not None else policy.monthly_usd,
        "singleSignOn": "required" if r["sso_required"] else "on" if r["sso"] else "off",
        "directory": r["directory"],
    }


async def workspaces(session: AsyncSession, policy: Policy, q: str, status: str, page: int) -> dict[str, Any]:
    cond = ["true"]
    args: dict[str, Any] = {}
    if q.strip():
        cond.append("(o.name ilike :q or u.email ilike :q or u.name ilike :q)")
        args["q"] = _like(q)
    if status == "suspended":
        cond.append("c.suspended_at is not null")
    elif status == "active":
        cond.append("c.suspended_at is null")
    where = " and ".join(cond)
    total = await _one(session, f"select count(*)::int as n {_FROM} where {where}", **args)
    rows = await _all(
        session,
        f"select {_WORKSPACE} {_FROM} where {where} order by lower(o.name), o.id limit {PAGE} offset :skip",
        skip=(page - 1) * PAGE,
        **args,
    )
    counts = await _one(
        session,
        """select (select count(*)::int from orgs) as workspaces,
                  (select count(*)::int from org_controls where suspended_at is not null) as suspended,
                  (select count(*)::int from users where disabled_at is null) as people,
                  (select coalesce(sum(cost_usd), 0)::float8 from usage_events
                    where not replayed and at >= date_trunc('month', now())) as spent""",
    )
    return {
        "workspaces": [_workspace(r, policy) for r in rows],
        "total": total["n"] if total else 0,
        "page": page,
        "pageSize": PAGE,
        "counts": counts,
    }


async def workspace(session: AsyncSession, policy: Policy, org_id: str) -> dict[str, Any]:
    r = await _one(session, f"select {_WORKSPACE} {_FROM} where o.id = cast(:o as uuid)", o=org_id)
    if not r:
        raise PlatformRefused(404, "No such workspace.")
    members = await _all(
        session,
        """select u.id::text as id, u.name, u.email, m.role, u.disabled_at is not null as disabled
             from memberships m join users u on u.id = m.user_id
            where m.org_id = cast(:o as uuid) order by u.name, u.email limit 500""",
        o=org_id,
    )
    return {**_workspace(r, policy), "people": members}


async def named(session: AsyncSession, org_id: str) -> Org:
    r = await _one(session, "select name from orgs where id = cast(:o as uuid)", o=org_id)
    if not r:
        raise PlatformRefused(404, "No such workspace.")
    return (org_id, r["name"])


async def create_workspace(
    session: AsyncSession, actor: Actor, name: str, owner_email: str, timezone: str
) -> dict[str, Any]:
    """A workspace for somebody: theirs at once when they have an account, else theirs when they
    accept the invitation whose token is returned."""
    email = owner_email.strip().lower()
    if not name:
        raise PlatformRefused(400, "Give the workspace a name.")
    if not _EMAIL.fullmatch(email):
        raise PlatformRefused(400, "Enter the owner's email address.")
    owner = await _one(session, "select id::text as id, disabled_at from users where lower(email) = :e", e=email)
    if owner and owner["disabled_at"]:
        raise PlatformRefused(409, "That account is switched off. Switch it on first, or choose another owner.")
    made = await _one(
        session,
        """insert into orgs (name, owner_id, timezone)
           values (:n, cast(cast(:u as text) as uuid), :tz) returning id::text as id""",
        n=name,
        tz=timezone,
        u=owner["id"] if owner else None,
    )
    assert made is not None
    org = (made["id"], name)
    await save_security_policy(session, org[0], None, NEW_WORKSPACE)
    token = None
    if owner:
        await _do(
            session,
            "insert into memberships (user_id, org_id, role) values (cast(:u as uuid), cast(:o as uuid), 'admin')",
            u=owner["id"],
            o=org[0],
        )
    else:
        token = secrets.token_urlsafe(24)
        await _do(
            session,
            """insert into invitations (org_id, email, role, token, invited_by, invited_by_name, expires_at, as_owner)
               values (cast(:o as uuid), :e, 'admin', :t, cast(:u as uuid), :n,
                       now() + make_interval(days => :d), true)""",
            o=org[0],
            e=email,
            t=token,
            u=actor["id"],
            n=actor["name"],
            d=INVITE_DAYS,
        )
    await both(session, actor, org, "Created workspace", "org", {"name": name, "owner": email, "timezone": timezone})
    return {"id": org[0], "token": token}


async def rename(session: AsyncSession, actor: Actor, org: Org, name: str) -> Org:
    if not name:
        raise PlatformRefused(400, "Give the workspace a name.")
    if name == org[1]:
        return org
    await _do(session, "update orgs set name = :n where id = cast(:o as uuid)", n=name, o=org[0])
    await both(session, actor, (org[0], name), "Renamed workspace", "org", {"from": org[1], "to": name})
    return (org[0], name)


async def set_limit(session: AsyncSession, actor: Actor, org: Org, usd: float | None) -> None:
    before = await _one(
        session,
        "select monthly_usd::float8 as usd from org_controls where org_id = cast(:o as uuid)",
        o=org[0],
    )
    was = before["usd"] if before else None
    if was == usd:
        return
    await _do(
        session,
        """insert into org_controls (org_id, monthly_usd) values (cast(:o as uuid), cast(cast(:m as text) as numeric))
           on conflict (org_id) do update set monthly_usd = excluded.monthly_usd, updated_at = now()""",
        o=org[0],
        m=None if usd is None else f"{usd:.2f}",
    )
    # Told again at 80% and 100% of the new limit, this month too.
    await _do(
        session,
        "delete from usage_alerts where org_id = cast(:o as uuid) and scope = 'workspace'",
        o=org[0],
    )
    await both(session, actor, org, "Changed the workspace's spending limit", "usage_limit", {"from": was, "to": usd})


async def set_owner(session: AsyncSession, actor: Actor, org: Org, email: str) -> None:
    """Hands a workspace to one of its members: when its owner left, or never came."""
    who = await _one(
        session,
        """select u.id::text as id, u.email, u.disabled_at from users u
             join memberships m on m.user_id = u.id and m.org_id = cast(:o as uuid) where lower(u.email) = :e""",
        o=org[0],
        e=email.strip().lower(),
    )
    if not who:
        raise PlatformRefused(409, "The new owner must already be a member of the workspace.")
    if who["disabled_at"]:
        raise PlatformRefused(409, "That account is switched off.")
    before = await _one(
        session,
        """select o.owner_id::text as id, u.email from orgs o left join users u on u.id = o.owner_id
            where o.id = cast(:o as uuid) for update of o""",
        o=org[0],
    )
    if before and before["id"] == who["id"]:
        return
    await _do(
        session,
        "update orgs set owner_id = cast(:u as uuid) where id = cast(:o as uuid)",
        u=who["id"],
        o=org[0],
    )
    await _do(
        session,
        "update memberships set role = 'admin' where org_id = cast(:o as uuid) and user_id = cast(:u as uuid)",
        u=who["id"],
        o=org[0],
    )
    detail = {"from": before["email"] if before else None, "to": who["email"]}
    await both(session, actor, org, "Changed the workspace's owner", "user", detail, who["id"])


async def suspend(session: AsyncSession, actor: Actor, org: Org, why: str) -> list[str]:
    """Closes a workspace: nobody can open it, nothing new starts. Returns the runs being worked on,
    for the caller to stop once this is committed. Nothing in it is changed or deleted."""
    if not why:
        raise PlatformRefused(400, "Say why, in words its people will see.")
    row = await _one(
        session,
        """insert into org_controls (org_id, suspended_at, suspended_why, suspended_by)
           values (cast(:o as uuid), now(), :w, cast(:u as uuid))
           on conflict (org_id) do update set suspended_at = now(), suspended_why = excluded.suspended_why,
                 suspended_by = excluded.suspended_by, updated_at = now()
            where org_controls.suspended_at is null
           returning org_id""",
        o=org[0],
        w=why,
        u=actor["id"],
    )
    if not row:
        raise PlatformRefused(409, "That workspace is already suspended.")
    running = await _all(
        session, "select id::text as id from runs where org_id = cast(:o as uuid) and status = 'running'", o=org[0]
    )
    await both(session, actor, org, "Suspended workspace", "org", {"why": why, "runsStopped": len(running)})
    return [r["id"] for r in running]


async def reactivate(session: AsyncSession, actor: Actor, org: Org) -> None:
    row = await _one(
        session,
        """update org_controls set suspended_at = null, suspended_why = '', suspended_by = null, updated_at = now()
            where org_id = cast(:o as uuid) and suspended_at is not null returning org_id""",
        o=org[0],
    )
    if not row:
        raise PlatformRefused(409, "That workspace is not suspended.")
    await both(session, actor, org, "Reactivated workspace", "org")


# ── people ─────────────────────────────────────────────────────────────────────


async def people(session: AsyncSession, q: str, page: int) -> dict[str, Any]:
    cond, args = "true", {}
    if q.strip():
        cond, args = "(u.name ilike :q or u.email ilike :q)", {"q": _like(q)}
    total = await _one(session, f"select count(*)::int as n from users u where {cond}", **args)
    rows = await _all(
        session,
        f"""select u.id::text as id, u.name, u.email, u.created_at, u.disabled_at, h.name as managed_by,
                   exists (select 1 from platform_admins p where p.user_id = u.id) as platform_admin,
                   (select max(s.last_seen_at) from auth_sessions s where s.user_id = u.id) as last_seen,
                   coalesce((select json_agg(json_build_object('id', o.id, 'name', o.name, 'role',
                                       case when o.owner_id = u.id then 'owner' else m.role end) order by o.name)
                      from memberships m join orgs o on o.id = m.org_id where m.user_id = u.id), '[]') as workspaces
              from users u left join orgs h on h.id = u.managed_by_org
             where {cond} order by lower(u.name), u.id limit {PAGE} offset :skip""",
        skip=(page - 1) * PAGE,
        **args,
    )
    return {
        "people": [
            {
                "id": r["id"],
                "name": r["name"],
                "email": r["email"],
                "createdAt": _iso(r["created_at"]),
                "disabledAt": _iso(r["disabled_at"]),
                "managedBy": r["managed_by"],
                "platformAdmin": r["platform_admin"],
                "lastSeenAt": _iso(r["last_seen"]),
                "workspaces": r["workspaces"],
            }
            for r in rows
        ],
        "total": total["n"] if total else 0,
        "page": page,
        "pageSize": PAGE,
    }


async def _person(session: AsyncSession, user_id: str) -> dict[str, Any]:
    r = await _one(
        session,
        """select u.id::text as id, u.name, u.email, u.disabled_at, u.managed_by_org is not null as managed,
                  exists (select 1 from platform_admins p where p.user_id = u.id) as platform_admin
             from users u where u.id = cast(:u as uuid) for update of u""",
        u=user_id,
    )
    if not r:
        raise PlatformRefused(404, "No such person.")
    return r


async def _tell_workspaces(session: AsyncSession, actor: Actor, who: dict[str, Any], action: str) -> None:
    """In the platform's trail, and in that of every workspace the person belongs to."""
    await write_platform_audit(session, actor, action, "user", who["id"], detail={"member": who["email"]})
    for m in await _all(
        session, "select org_id::text as id from memberships where user_id = cast(:u as uuid)", u=who["id"]
    ):
        await write_audit(
            session, m["id"], actor["id"], f"{actor['name']} (platform)", action, "user", who["id"],
            {"member": who["email"]},
        )  # fmt: skip


async def disable(session: AsyncSession, actor: Actor, user_id: str) -> None:
    """Switches an account off, everywhere, at once. What it made stays where it is."""
    who = await _person(session, user_id)
    if who["id"] == actor["id"]:
        raise PlatformRefused(409, "You cannot switch off your own account.")
    if who["platform_admin"]:
        raise PlatformRefused(409, "Remove this person as a platform administrator first.")
    if who["disabled_at"]:
        raise PlatformRefused(409, "That account is already switched off.")
    await _do(session, "update users set disabled_at = now() where id = cast(:u as uuid)", u=user_id)
    await sessions.end_all(session, user_id, "The account was switched off")
    for table in ("oauth_tokens", "oauth_states"):  # their sign-ins to outside servers
        await _do(session, f"delete from {table} where user_id = cast(:u as uuid)", u=user_id)
    await _tell_workspaces(session, actor, who, "Switched off an account")


async def enable(session: AsyncSession, actor: Actor, user_id: str) -> None:
    who = await _person(session, user_id)
    if not who["disabled_at"]:
        raise PlatformRefused(409, "That account is not switched off.")
    await _do(session, "update users set disabled_at = null where id = cast(:u as uuid)", u=user_id)
    await _tell_workspaces(session, actor, who, "Switched an account back on")


async def sign_out(session: AsyncSession, actor: Actor, user_id: str) -> None:
    who = await _person(session, user_id)
    await sessions.end_all(session, user_id, "Signed out by a platform administrator")
    await write_platform_audit(session, actor, "Signed a person out everywhere", "user", user_id,
                               detail={"member": who["email"]})  # fmt: skip


# ── administrators ─────────────────────────────────────────────────────────────


async def admins(session: AsyncSession) -> list[dict[str, Any]]:
    rows = await _all(
        session,
        """select u.id::text as id, u.name, u.email, p.granted_by_name, p.granted_at
             from platform_admins p join users u on u.id = p.user_id order by u.name, u.email""",
    )
    return [
        {
            "id": r["id"],
            "name": r["name"],
            "email": r["email"],
            "grantedBy": r["granted_by_name"],
            "grantedAt": _iso(r["granted_at"]),
        }
        for r in rows
    ]


async def add_admin(session: AsyncSession, actor: Actor, email: str) -> None:
    found = await _one(session, "select id::text as id from users where lower(email) = :e", e=email.strip().lower())
    if not found:
        raise PlatformRefused(404, "No account has that email address. They need to sign up first.")
    who = await _person(session, found["id"])
    if who["disabled_at"]:
        raise PlatformRefused(409, "That account is switched off.")
    if who["managed"]:
        # It has no password, and its workspace decides whose it is.
        raise PlatformRefused(
            409, "That account is looked after by a workspace's own sign-in, so it cannot run the platform."
        )
    row = await _one(
        session,
        """insert into platform_admins (user_id, granted_by, granted_by_name)
           values (cast(:u as uuid), cast(cast(:a as text) as uuid), :n) on conflict do nothing returning user_id""",
        u=who["id"],
        a=actor["id"],
        n=actor["name"],
    )
    if not row:
        raise PlatformRefused(409, f"{who['name']} is already a platform administrator.")
    await write_platform_audit(
        session, actor, "Added a platform administrator", "user", who["id"], detail={"member": who["email"]}
    )


async def remove_admin(session: AsyncSession, actor: Actor, user_id: str) -> None:
    # Two administrators removing each other at once must not leave nobody.
    await _do(session, "lock table platform_admins in share row exclusive mode")
    everyone = await admins(session)
    who = next((a for a in everyone if a["id"] == user_id), None)
    if not who:
        raise PlatformRefused(404, "Not a platform administrator.")
    if len(everyone) == 1:
        raise PlatformRefused(409, "The platform needs at least one administrator. Add another one first.")
    await _do(session, "delete from platform_admins where user_id = cast(:u as uuid)", u=user_id)
    await _do(
        session, "update auth_sessions set platform_token_hash = null where user_id = cast(:u as uuid)", u=user_id
    )
    await write_platform_audit(
        session, actor, "Removed a platform administrator", "user", user_id, detail={"member": who["email"]}
    )


# ── the platform's trail ───────────────────────────────────────────────────────


async def trail(
    session: AsyncSession, *, q: str, days: int, org_id: str | None, before: int | None, limit: int
) -> dict[str, Any]:
    cond = ["true"]
    args: dict[str, Any] = {}
    if days > 0:
        cond.append("at >= now() - make_interval(days => :days)")
        args["days"] = days
    if q.strip():
        cond.append("(action ilike :q or actor_name ilike :q or org_name ilike :q or detail::text ilike :q)")
        args["q"] = _like(q)
    if org_id:
        cond.append("org_id = cast(:o as uuid)")
        args["o"] = org_id
    if before is not None:
        cond.append("id < :before")
        args["before"] = before
    rows = await _all(
        session,
        f"""select id, at, actor_name, action, entity, entity_id, org_id::text as org_id, org_name, detail
              from platform_audit_events where {" and ".join(cond)} order by id desc limit :n""",
        n=limit + 1,
        **args,
    )
    kept = rows[:limit]
    return {
        "events": [
            {
                "id": str(r["id"]),
                "at": _iso(r["at"]),
                "actor": r["actor_name"],
                "action": r["action"],
                "workspace": {"id": r["org_id"], "name": r["org_name"]} if r["org_id"] else None,
                "detail": r["detail"],
            }
            for r in kept
        ],
        "next": str(kept[-1]["id"]) if len(rows) > limit else None,
    }


# ── a workspace's runs, with its leave ─────────────────────────────────────────


async def runs(session: AsyncSession, org_id: str) -> list[dict[str, Any]]:
    rows = await _all(
        session,
        """select r.id::text as id, a.name as agent, r.status, r.started_at, r.ended_at, r.error,
                  r.cost_usd::float8 as cost
             from runs r join agents a on a.id = r.agent_id
            where r.org_id = cast(:o as uuid) and r.eval_result_id is null order by r.started_at desc limit 100""",
        o=org_id,
    )
    return [{**r, "started_at": _iso(r["started_at"]), "ended_at": _iso(r["ended_at"])} for r in rows]


async def run(session: AsyncSession, org_id: str, run_id: str) -> dict[str, Any]:
    """What happened in one run: not its agent's definition, its files or anyone's credentials."""
    r = await _one(
        session,
        """select r.id::text as id, a.name as agent, r.version, r.status, r.trigger, r.model, r.started_at, r.ended_at,
                  r.input, r.output, r.error, r.cost_usd::float8 as cost
             from runs r join agents a on a.id = r.agent_id
            where r.id = cast(:r as uuid) and r.org_id = cast(:o as uuid)""",
        r=run_id,
        o=org_id,
    )
    if not r:
        raise PlatformRefused(404, "No such run.")
    steps = await _all(
        session,
        """select idx, kind, tool, title, status, input, output, duration_ms from run_steps
            where run_id = cast(:r as uuid) order by idx""",
        r=run_id,
    )
    approvals = await _all(
        session,
        """select tool, status, payload, comment, created_at, decided_at from approvals
            where run_id = cast(:r as uuid) order by created_at""",
        r=run_id,
    )
    return {
        "run": {**r, "started_at": _iso(r["started_at"]), "ended_at": _iso(r["ended_at"])},
        "steps": steps,
        "approvals": [
            {**a, "created_at": _iso(a["created_at"]), "decided_at": _iso(a["decided_at"])} for a in approvals
        ],
    }
