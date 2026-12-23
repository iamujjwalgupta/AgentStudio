"""A workspace's own sign-in: its identity provider, who that may let in, and the role their groups
there give them here. The owner decides all of it (app/api/identity.py).

Whoever runs the provider decides who it says is signing in. So it can only ever open the
workspace that chose it (app/repositories/sessions.py), and it cannot take over an account that is
not in that workspace: the person first shows that the account is theirs.
"""

import json
import re
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.platform_policy import InvalidPolicy, checked_domains, domain_of
from app.domain.schedule import to_iso_string
from app.integrations.oidc import Person
from app.repositories.identity import write_audit
from app.repositories.members import ROLES, access_ended, take_ownership
from app.repositories.sessions import end_for_workspace
from app.security.crypto import Secret, encrypt
from app.security.passwords import NO_ACCOUNT_HASH

_NAME = re.compile(r"[a-z0-9]([a-z0-9-]{1,46}[a-z0-9])")
_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
LET_IN = ("members", "domains")
FIELDS = """org_id::text as org_id, sign_in_name, issuer, client_id, client_secret_enc, enabled, required,
            trust_email, let_in, domains, default_role, groups_claim, role_groups"""
DEFAULTS: dict[str, Any] = {
    "sign_in_name": None, "issuer": None, "client_id": None, "client_secret_enc": None, "enabled": False,
    "required": False, "trust_email": False, "let_in": "members", "domains": [], "default_role": "builder",
    "groups_claim": "groups", "role_groups": {},
}  # fmt: skip


class SsoRefused(Exception):
    """Why someone the provider vouched for may not come in: a code the sign-in page has words for."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


async def _one(session: AsyncSession, sql: str, **p: Any) -> dict[str, Any] | None:
    row = (await session.execute(text(sql), p)).mappings().first()
    return dict(row) if row else None


async def _do(session: AsyncSession, sql: str, **p: Any) -> None:
    await session.execute(text(sql), p)


async def of_workspace(session: AsyncSession, org_id: str) -> dict[str, Any]:
    row = await _one(session, f"select {FIELDS} from workspace_identity where org_id = cast(:o as uuid)", o=org_id)
    return {**DEFAULTS, "org_id": org_id, **(row or {})}


async def by_name(session: AsyncSession, name: str) -> dict[str, Any] | None:
    """The workspace a sign-in name belongs to, while its sign-in is on."""
    return await _one(
        session,
        f"select {FIELDS} from workspace_identity where sign_in_name = :n and enabled",
        n=name.strip().lower(),
    )


def shown(i: dict[str, Any]) -> dict[str, Any]:
    """The settings as the owner sees them. Never the client secret."""
    return {
        "signInName": i["sign_in_name"],
        "issuer": i["issuer"],
        "clientId": i["client_id"],
        "hasSecret": bool(i["client_secret_enc"]),
        "enabled": i["enabled"],
        "required": i["required"],
        "trustEmail": i["trust_email"],
        "letIn": i["let_in"],
        "domains": list(i["domains"]),
        "defaultRole": i["default_role"],
        "groupsClaim": i["groups_claim"],
        "roleGroups": {r: list((i["role_groups"] or {}).get(r) or []) for r in ROLES},
    }


def changed(before: dict[str, Any], given: dict[str, Any], secret: Secret) -> dict[str, Any]:
    """The settings with only what is sent changed; InvalidPolicy says what is wrong."""
    out = dict(before)

    def word(key: str, field: str, most: int) -> None:
        if key in given:
            v = given[key]
            if v is not None and (not isinstance(v, str) or len(v) > most):
                raise InvalidPolicy("One of the settings is not text, or is too long.")
            out[field] = (v or "").strip() or None

    def switch(key: str, field: str) -> None:
        if key in given:
            if not isinstance(given[key], bool):
                raise InvalidPolicy("Choose on or off.")
            out[field] = given[key]

    word("signInName", "sign_in_name", 48)
    word("issuer", "issuer", 500)
    word("clientId", "client_id", 500)
    word("groupsClaim", "groups_claim", 200)
    out["groups_claim"] = out["groups_claim"] or "groups"
    for key, field in (("enabled", "enabled"), ("required", "required"), ("trustEmail", "trust_email")):
        switch(key, field)
    if out["sign_in_name"]:
        out["sign_in_name"] = out["sign_in_name"].lower()
        if not _NAME.fullmatch(out["sign_in_name"]):
            raise InvalidPolicy("Use 3 to 48 letters, numbers and hyphens for the sign-in name, such as acme-finance.")
    if out["issuer"] and not urlsplit(out["issuer"]).scheme:
        raise InvalidPolicy("Enter the issuer's web address, starting with https://.")
    new_secret = given.get("clientSecret")
    if new_secret is not None and (not isinstance(new_secret, str) or len(new_secret) > 4000):
        raise InvalidPolicy("The client secret is not text, or is too long.")
    if new_secret:
        out["client_secret_enc"] = encrypt(new_secret.strip(), secret)
    elif before["client_secret_enc"] and out["issuer"] != before["issuer"]:
        # The stored secret belongs to the provider it was entered for, and goes to no other.
        raise InvalidPolicy("The issuer changed, so enter the client secret for the new one.")
    if "letIn" in given:
        if given["letIn"] not in LET_IN:
            raise InvalidPolicy("Choose who may come in: people already invited, or everyone in your email domains.")
        out["let_in"] = given["letIn"]
    if "domains" in given:
        out["domains"] = checked_domains(given["domains"])
    if out["let_in"] == "domains" and not out["domains"]:
        raise InvalidPolicy("Add the email domains whose people may join.")
    if "defaultRole" in given:
        if given["defaultRole"] not in ("builder", "approver"):
            raise InvalidPolicy("New people can start as builders or approvers. Make admins with a group, or by hand.")
        out["default_role"] = given["defaultRole"]
    if "roleGroups" in given:
        out["role_groups"] = _role_groups(given["roleGroups"])
    if out["enabled"] and not (out["sign_in_name"] and out["issuer"] and out["client_id"]):
        raise InvalidPolicy("Enter the sign-in name, the issuer and the client ID before switching it on.")
    if out["required"] and not out["enabled"]:
        raise InvalidPolicy("Switch single sign-on on before requiring it.")
    return out


def _role_groups(given: Any) -> dict[str, list[str]]:
    if not isinstance(given, dict) or any(r not in ROLES for r in given):
        raise InvalidPolicy("Give the groups for each role: admin, approver and builder.")
    out: dict[str, list[str]] = {}
    for role, groups in given.items():
        if not isinstance(groups, list) or not all(isinstance(g, str) and len(g) <= 300 for g in groups):
            raise InvalidPolicy("Give each role's groups as a list of names.")
        names = list(dict.fromkeys(g.strip() for g in groups if g.strip()))
        if len(names) > 50:
            raise InvalidPolicy("List at most 50 groups for a role.")
        out[role] = names
    return {r: g for r, g in out.items() if g}


async def save(session: AsyncSession, i: dict[str, Any], user_id: str) -> None:
    try:
        async with session.begin_nested():
            await _do(
                session,
                """insert into workspace_identity (org_id, sign_in_name, issuer, client_id, client_secret_enc, enabled,
                       required, trust_email, let_in, domains, default_role, groups_claim, role_groups, updated_by)
                   values (cast(:org_id as uuid), :sign_in_name, :issuer, :client_id, :client_secret_enc, :enabled,
                       :required, :trust_email, :let_in, cast(:domains as text[]), :default_role, :groups_claim,
                       cast(:groups as jsonb), cast(:by as uuid))
                   on conflict (org_id) do update set sign_in_name = excluded.sign_in_name, issuer = excluded.issuer,
                       client_id = excluded.client_id, client_secret_enc = excluded.client_secret_enc,
                       enabled = excluded.enabled, required = excluded.required, trust_email = excluded.trust_email,
                       let_in = excluded.let_in, domains = excluded.domains, default_role = excluded.default_role,
                       groups_claim = excluded.groups_claim, role_groups = excluded.role_groups,
                       updated_by = excluded.updated_by, updated_at = now()""",
                **{k: i[k] for k in ("org_id", *DEFAULTS) if k != "role_groups"},
                groups=json.dumps(i["role_groups"]),
                by=user_id,
            )
    except IntegrityError:
        raise InvalidPolicy("Another workspace uses that sign-in name. Choose another.") from None


# ── roles from groups ──────────────────────────────────────────────────────────


def role_for(i: dict[str, Any], groups: tuple[str, ...]) -> str | None:
    """The role someone's groups give them; None where no group gives a role, so theirs is left to
    the workspace. Who is in none of the listed groups has the role new people start with."""
    chosen = i["role_groups"] or {}
    if not any(chosen.values()):
        return None
    for role in ("admin", "approver", "builder"):
        if any(g in groups for g in chosen.get(role) or []):
            return role
    return str(i["default_role"])


async def set_role(session: AsyncSession, org_id: str, user_id: str, role: str, by: str) -> None:
    """Gives a member the role their groups give them. Never the owner's: that is not a group's to change."""
    row = await _one(
        session,
        """update memberships m set role = :r from users u, orgs o
            where m.user_id = cast(:u as uuid) and m.org_id = cast(:o as uuid) and u.id = m.user_id and o.id = m.org_id
              and o.owner_id is distinct from m.user_id and m.role <> :r
            returning u.email""",
        r=role,
        u=user_id,
        o=org_id,
    )
    if row:
        await write_audit(
            session,
            org_id,
            None,
            by,
            "Changed a member's role",
            "user",
            user_id,
            {"member": row["email"], "role": role},
        )


# ── who a sign-in is ───────────────────────────────────────────────────────────


async def add_member(session: AsyncSession, org_id: str, user_id: str, role: str) -> bool:
    row = await _one(
        session,
        """insert into memberships (user_id, org_id, role) values (cast(:u as uuid), cast(:o as uuid), :r)
           on conflict (user_id, org_id) do nothing returning id""",
        u=user_id,
        o=org_id,
        r=role,
    )
    return row is not None


async def make_account(session: AsyncSession, org_id: str, email: str, name: str, role: str) -> str:
    """An account with no password, looked after by this workspace: it may correct its name and
    address (app/repositories/scim.py), and nobody can sign in to it with a password."""
    row = await _one(
        session,
        """insert into users (org_id, active_org_id, email, name, password_hash, role, managed_by_org)
           values (cast(:o as uuid), cast(:o as uuid), :e, :n, :h, :r, cast(:o as uuid)) returning id::text as id""",
        o=org_id,
        e=email,
        n=name or email.split("@")[0],
        h=NO_ACCOUNT_HASH,
        r=role,
    )
    assert row is not None
    return str(row["id"])


async def _is_member(session: AsyncSession, org_id: str, user_id: str) -> bool:
    return bool(
        await _one(
            session,
            "select 1 as x from memberships where user_id = cast(:u as uuid) and org_id = cast(:o as uuid)",
            u=user_id,
            o=org_id,
        )
    )


async def _invitation(session: AsyncSession, org_id: str, email: str) -> dict[str, Any] | None:
    return await _one(
        session,
        """select id::text as id, role, as_owner from invitations
            where org_id = cast(:o as uuid) and lower(email) = :e and status = 'pending' and expires_at > now()""",
        o=org_id,
        e=email,
    )


async def person_for(session: AsyncSession, i: dict[str, Any], p: Person, signed_in_as: str | None) -> str:
    """The account of the person the provider vouched for, let into the workspace if they may be.
    `signed_in_as`: whose own session (with their password) this browser already had."""
    org_id, issuer = i["org_id"], i["issuer"]
    known = await _one(
        session,
        """select s.id::text as id, u.id::text as user_id, u.disabled_at, u.email from sso_identities s
             join users u on u.id = s.user_id
            where s.org_id = cast(:o as uuid) and s.issuer = :i and s.subject = :s""",
        o=org_id,
        i=issuer,
        s=p.subject,
    )
    if known is None or not await _is_member(session, org_id, known["user_id"]):
        # An address is taken only when the provider says it checked it, or the owner says it
        # hands them out itself.
        if not _EMAIL.fullmatch(p.email) or p.email_verified is False or not (p.email_verified or i["trust_email"]):
            raise SsoRefused("email")
        if i["domains"] and domain_of(p.email) not in i["domains"]:
            raise SsoRefused("domain")
    if known:
        user_id = str(known["user_id"])
        if known["disabled_at"] is not None or await access_ended(session, org_id, email=known["email"]):
            raise SsoRefused("ended")
        if not await _is_member(session, org_id, user_id):
            # Taken out of the workspace since: only an invitation brings them back.
            inv = await _invitation(session, org_id, known["email"])
            if inv is None:
                raise SsoRefused("ended")
            await _join(session, org_id, user_id, inv["role"], inv, "an invitation")
    else:
        user_id = await _first_time(session, i, p, signed_in_as)
    await _do(
        session,
        """insert into sso_identities (org_id, issuer, subject, user_id, email)
           values (cast(:o as uuid), :i, :s, cast(:u as uuid), :e)
           on conflict (org_id, issuer, subject) do update set last_used_at = now(), email = excluded.email""",
        o=org_id,
        i=issuer,
        s=p.subject,
        u=user_id,
        e=p.email,
    )
    role = role_for(i, p.groups) if p.groups is not None else None
    if role:
        await set_role(session, org_id, user_id, role, "Single sign-on")
    return user_id


async def _first_time(session: AsyncSession, i: dict[str, Any], p: Person, signed_in_as: str | None) -> str:
    org_id = i["org_id"]
    if await access_ended(session, org_id, email=p.email):
        raise SsoRefused("ended")
    user = await _one(session, "select id::text as id, disabled_at from users where lower(email) = :e", e=p.email)
    inv = await _invitation(session, org_id, p.email)
    may_join = inv is not None or i["let_in"] == "domains"
    if user is None:
        if not may_join:
            raise SsoRefused("not_invited")
        role = str(inv["role"]) if inv else i["default_role"]
        user_id = await make_account(session, org_id, p.email, p.name, role)
        await _join(session, org_id, user_id, role, inv, "single sign-on")
        return user_id
    user_id = str(user["id"])
    if user["disabled_at"] is not None:
        raise SsoRefused("ended")
    if await _one(
        session,
        """select 1 as x from sso_identities
            where org_id = cast(:o as uuid) and issuer = :i and user_id = cast(:u as uuid)""",
        o=org_id,
        i=i["issuer"],
        u=user_id,
    ):
        # Someone else at the provider had this address before: a reused address is not the same person.
        raise SsoRefused("conflict")
    if not await _is_member(session, org_id, user_id):
        # The account is someone's with a life outside this workspace. The provider's word is not
        # enough to put it here: an invitation to it is, or being signed in to it.
        if not may_join:
            raise SsoRefused("not_invited")
        if inv is None and signed_in_as != user_id:
            raise SsoRefused("link")
        await _join(session, org_id, user_id, str(inv["role"]) if inv else i["default_role"], inv, "single sign-on")
    await write_audit(
        session, org_id, user_id, p.name or p.email, "Linked single sign-on to an account", "user", user_id,
        {"member": p.email},
    )  # fmt: skip
    return user_id


async def _join(
    session: AsyncSession, org_id: str, user_id: str, role: str, inv: dict[str, Any] | None, how: str
) -> None:
    if inv:
        await _do(
            session,
            """update invitations set status = 'accepted', accepted_at = now(), accepted_by = cast(:u as uuid)
                where id = cast(:i as uuid)""",
            u=user_id,
            i=inv["id"],
        )
        if inv["as_owner"]:
            await take_ownership(session, org_id, user_id)
    if await add_member(session, org_id, user_id, role):
        who = await _one(session, "select name, email from users where id = cast(:u as uuid)", u=user_id)
        assert who is not None
        await write_audit(
            session, org_id, user_id, who["name"], "Joined workspace", "user", user_id,
            {"member": who["email"], "role": role, "through": how},
        )  # fmt: skip


async def linked(session: AsyncSession, org_id: str, issuer: str | None) -> list[dict[str, Any]]:
    """Whose sign-in is linked to the provider."""
    rows = await session.execute(
        text(
            """select s.id::text as id, u.name, u.email, s.last_used_at from sso_identities s
                 join users u on u.id = s.user_id
                where s.org_id = cast(:o as uuid) and s.issuer = :i order by u.name, u.email limit 1000"""
        ),
        {"o": org_id, "i": issuer or ""},
    )
    return [
        {"id": r["id"], "name": r["name"], "email": r["email"], "lastUsedAt": to_iso_string(r["last_used_at"])}
        for r in rows.mappings()
    ]


async def unlink(session: AsyncSession, org_id: str, identity_id: str, actor: dict[str, Any]) -> bool:
    """Forgets who a provider's subject is here; their next sign-in is matched afresh."""
    row = await _one(
        session,
        """delete from sso_identities s using users u
            where s.id = cast(:i as uuid) and s.org_id = cast(:o as uuid) and u.id = s.user_id
            returning u.id::text as user_id, u.email""",
        i=identity_id,
        o=org_id,
    )
    if not row:
        return False
    await end_for_workspace(session, row["user_id"], org_id, "Single sign-on was unlinked")
    await write_audit(
        session, org_id, actor["id"], actor["name"], "Unlinked single sign-on from an account", "user", row["user_id"],
        {"member": row["email"]},
    )  # fmt: skip
    return True
