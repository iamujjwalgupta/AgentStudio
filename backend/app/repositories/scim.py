"""People and groups a workspace's directory looks after (SCIM 2.0, RFC 7643 and 7644).

What the directory says is kept as it said it (scim_users, scim_groups) and carried out here: a
person it adds becomes a member, one it switches off loses the workspace at once, and the groups
the owner listed give their roles (app/repositories/workspace_identity.py).

It decides about this workspace alone. An account that already existed belongs to its person: the
directory can bring it in and take it out, and cannot rename it, readdress it or switch it off
elsewhere. Only an account this workspace's own sign-in or directory made is its to correct.
"""

import hashlib
import re
import secrets
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.platform_policy import domain_of
from app.domain.schedule import to_iso_string
from app.repositories import workspace_identity as identity
from app.repositories.identity import write_audit
from app.repositories.members import leave

PREFIX = "as_scim_"
USER = "urn:ietf:params:scim:schemas:core:2.0:User"
GROUP = "urn:ietf:params:scim:schemas:core:2.0:Group"
LIST = "urn:ietf:params:scim:api:messages:2.0:ListResponse"
PAGE = 200
_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
_FILTER = re.compile(r'\s*([A-Za-z.]+)\s+eq\s+"((?:[^"\\]|\\.)*)"\s*', re.I)
_PATH = re.compile(r'([A-Za-z]+)(?:\[\s*([A-Za-z]+)\s+eq\s+"((?:[^"\\]|\\.)*)"\s*\])?(?:\.([A-Za-z]+))?')
OWNER = "The workspace owner's access cannot be ended by the directory. Give the workspace another owner first."


class ScimError(Exception):
    def __init__(self, status: int, detail: str, kind: str | None = None) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail
        self.kind = kind


def _bad(detail: str, kind: str = "invalidValue") -> ScimError:
    return ScimError(400, detail, kind)


async def _one(session: AsyncSession, sql: str, **p: Any) -> dict[str, Any] | None:
    row = (await session.execute(text(sql), p)).mappings().first()
    return dict(row) if row else None


async def _all(session: AsyncSession, sql: str, **p: Any) -> list[dict[str, Any]]:
    return [dict(r) for r in (await session.execute(text(sql), p)).mappings().all()]


async def _do(session: AsyncSession, sql: str, **p: Any) -> None:
    await session.execute(text(sql), p)


# ── tokens ─────────────────────────────────────────────────────────────────────


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def make_token(session: AsyncSession, org_id: str, name: str, actor: dict[str, Any]) -> dict[str, Any]:
    """A token for the directory. Shown once: only its digest is kept."""
    token = PREFIX + secrets.token_urlsafe(32)
    row = await _one(
        session,
        """insert into scim_tokens (org_id, name, prefix, token_hash, created_by, created_by_name)
           values (cast(:o as uuid), :n, :p, :h, cast(:u as uuid), :un) returning id::text as id""",
        o=org_id,
        n=name,
        p=token[: len(PREFIX) + 4],
        h=_hash(token),
        u=actor["id"],
        un=actor["name"],
    )
    assert row is not None
    await write_audit(
        session, org_id, actor["id"], actor["name"], "Created a provisioning token", "user", None, {"name": name}
    )
    return {"id": row["id"], "token": token}


async def tokens(session: AsyncSession, org_id: str) -> list[dict[str, Any]]:
    rows = await _all(
        session,
        """select id::text as id, name, prefix, created_by_name, created_at, last_used_at from scim_tokens
            where org_id = cast(:o as uuid) and revoked_at is null order by created_at desc""",
        o=org_id,
    )
    return [
        {
            "id": r["id"],
            "name": r["name"],
            "prefix": r["prefix"],
            "createdByName": r["created_by_name"],
            "createdAt": to_iso_string(r["created_at"]),
            "lastUsedAt": to_iso_string(r["last_used_at"]) if r["last_used_at"] else None,
        }
        for r in rows
    ]


async def revoke_token(session: AsyncSession, org_id: str, token_id: str, actor: dict[str, Any]) -> bool:
    row = await _one(
        session,
        """update scim_tokens set revoked_at = now()
            where id = cast(:i as uuid) and org_id = cast(:o as uuid) and revoked_at is null returning name""",
        i=token_id,
        o=org_id,
    )
    if row:
        await write_audit(
            session, org_id, actor["id"], actor["name"], "Revoked a provisioning token", "user", None,
            {"name": row["name"]},
        )  # fmt: skip
    return row is not None


async def workspace_of(session: AsyncSession, token: str) -> dict[str, Any] | None:
    """Whose directory this token is, by {org_id, name}."""
    if not token.startswith(PREFIX):
        return None
    row = await _one(
        session,
        """select id::text as id, org_id::text as org_id, name from scim_tokens
            where token_hash = :h and revoked_at is null""",
        h=_hash(token),
    )
    if row:
        await _do(
            session,
            """update scim_tokens set last_used_at = now() where id = cast(:i as uuid)
                and (last_used_at is null or last_used_at < now() - interval '1 minute')""",
            i=row["id"],
        )
        await session.commit()
    return row


# ── what a directory sends ─────────────────────────────────────────────────────


def _words(v: Any, what: str, most: int = 300) -> str:
    if v is None:
        return ""
    if not isinstance(v, str) or len(v) > most:
        raise _bad(f"{what} must be text of at most {most} characters.")
    return v.strip()


def _switch(v: Any) -> bool:
    """True and false, also as the text some directories send."""
    if isinstance(v, bool):
        return v
    if isinstance(v, str) and v.lower() in ("true", "false"):
        return v.lower() == "true"
    raise _bad("active must be true or false.")


def _address(v: Any) -> str:
    """The address to use, from an emails list (or one address): the primary, else the first."""
    entries = [e if isinstance(e, dict) else {"value": e} for e in (v if isinstance(v, list) else [v])]
    chosen = next((e for e in entries if e.get("primary") in (True, "true", "True")), entries[0] if entries else {})
    return _words(chosen.get("value"), "An email address", 320).lower()


def _set(u: dict[str, Any], path: str, value: Any) -> None:
    """One attribute of a person. What is not kept here (a job title, a phone number) is passed by."""
    low = path.lower()
    if low == "username":
        u["user_name"] = _words(value, "userName", 320)
    elif low == "externalid":
        u["external_id"] = _words(value, "externalId") or None
    elif low == "displayname":
        u["display_name"] = _words(value, "displayName")
    elif low == "active":
        u["active"] = _switch(value)
    elif low == "name" and isinstance(value, dict):
        for k, v in value.items():
            _set(u, f"name.{k}", v)
    elif low == "name.givenname":
        u["given_name"] = _words(value, "givenName")
    elif low == "name.familyname":
        u["family_name"] = _words(value, "familyName")
    elif low in ("emails", "emails.value") and value:
        u["email"] = _address(value)


def user_from(body: dict[str, Any]) -> dict[str, Any]:
    """A person as sent whole (POST and PUT)."""
    u: dict[str, Any] = {
        "user_name": "", "external_id": None, "email": "", "given_name": "", "family_name": "", "display_name": "",
        "active": True,
    }  # fmt: skip
    for key, value in body.items():
        _set(u, key, value)
    return _whole(u)


def _whole(u: dict[str, Any]) -> dict[str, Any]:
    if not u["user_name"]:
        raise _bad("userName is required.")
    u["email"] = u["email"] or u["user_name"].lower()
    if not _EMAIL.fullmatch(u["email"]):
        raise _bad("The person needs an email address: in emails, or as their userName.")
    return u


def _operations(body: dict[str, Any]) -> list[tuple[str, str | None, Any]]:
    given = body.get("Operations")
    if not isinstance(given, list) or not given or len(given) > 1000:
        raise _bad("Send the changes as a list of Operations.", "invalidSyntax")
    out = []
    for o in given:
        op = str(o.get("op", "")).lower() if isinstance(o, dict) else ""
        if op not in ("add", "replace", "remove"):
            raise _bad("Each operation is add, replace or remove.", "invalidSyntax")
        path = o.get("path")
        if path is not None and not isinstance(path, str):
            raise _bad("That path cannot be read.", "invalidPath")
        out.append((op, path or None, o.get("value")))
    return out


def _attribute(path: str) -> str:
    """The attribute a path names, without its schema or which of several entries it means."""
    m = _PATH.fullmatch(re.sub(r"^urn:ietf:params:scim:schemas:core:2\.0:(User|Group):", "", path, flags=re.I))
    if not m:
        if path.lower().startswith("urn:"):
            return ""  # another schema's attribute (enterprise user): not kept here
        raise _bad("That path cannot be read.", "invalidPath")
    return m.group(1) + (f".{m.group(4)}" if m.group(4) else "")


def patched_user(before: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    u = dict(before)
    for op, path, value in _operations(body):
        if path is None:
            if op == "remove" or not isinstance(value, dict):
                raise _bad("Say which attribute to change.", "noTarget")
            for k, v in value.items():
                _set(u, _attribute(k), v)
            continue
        name = _attribute(path)
        if op == "remove":
            if name.lower() in ("username", "active"):
                raise _bad(f"{name} cannot be removed.", "mutability")
            if name.lower() not in ("emails", "emails.value"):
                _set(u, name, None)
        else:
            _set(u, name, value)
    return _whole(u)


# ── people ─────────────────────────────────────────────────────────────────────

_PERSON = """s.id::text as id, s.user_id::text as user_id, s.user_name, s.external_id, s.email,
             s.given_name, s.family_name, s.display_name, s.active, s.created_at, s.updated_at"""


def _meta(kind: str, r: dict[str, Any], base: str) -> dict[str, Any]:
    return {
        "resourceType": kind,
        "created": to_iso_string(r["created_at"]),
        "lastModified": to_iso_string(r["updated_at"]),
        "location": f"{base}/{kind}s/{r['id']}",
    }


def user_out(r: dict[str, Any], groups: list[dict[str, Any]], base: str) -> dict[str, Any]:
    name = " ".join(x for x in (r["given_name"], r["family_name"]) if x)
    return {
        "schemas": [USER],
        "id": r["id"],
        **({"externalId": r["external_id"]} if r["external_id"] else {}),
        "userName": r["user_name"],
        "name": {"givenName": r["given_name"], "familyName": r["family_name"], "formatted": name},
        "displayName": r["display_name"] or name or r["user_name"],
        "emails": [{"value": r["email"], "type": "work", "primary": True}],
        "active": r["active"],
        "groups": [{"value": g["id"], "display": g["display_name"], "type": "direct"} for g in groups],
        "meta": _meta("User", r, base),
    }


async def get_user(session: AsyncSession, org_id: str, scim_id: str, *, hold: bool = False) -> dict[str, Any]:
    row = await _one(
        session,
        f"""select {_PERSON} from scim_users s where s.id = cast(:i as uuid) and s.org_id = cast(:o as uuid)
            {"for update" if hold else ""}""",
        i=scim_id,
        o=org_id,
    )
    if not row:
        raise ScimError(404, "No such person.")
    return row


async def _groups_of(session: AsyncSession, ids: list[str]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {i: [] for i in ids}
    for r in await _all(
        session,
        """select m.scim_user_id::text as person, g.id::text as id, g.display_name, g.external_id
             from scim_group_members m join scim_groups g on g.id = m.group_id
            where m.scim_user_id = any(cast(:i as uuid[])) order by g.display_name""",
        i=ids,
    ):
        out[r["person"]].append(r)
    return out


async def show_user(session: AsyncSession, org_id: str, scim_id: str, base: str) -> dict[str, Any]:
    r = await get_user(session, org_id, scim_id)
    return user_out(r, (await _groups_of(session, [r["id"]]))[r["id"]], base)


def _filter(given: str | None, columns: dict[str, str]) -> tuple[str, dict[str, Any]]:
    """The one kind of filter directories look people and groups up with: an attribute, eq, a value."""
    if not given:
        return "true", {}
    m = _FILTER.fullmatch(given)
    column = columns.get(m.group(1).lower()) if m else None
    if not m or not column:
        raise _bad('Only filters of the form userName eq "…" are supported.', "invalidFilter")
    return f"lower({column}) = lower(:f)", {"f": re.sub(r"\\(.)", r"\1", m.group(2))}


async def list_users(
    session: AsyncSession, org_id: str, given: str | None, start: int, count: int, base: str
) -> dict[str, Any]:
    where, args = _filter(
        given,
        {"username": "s.user_name", "externalid": "s.external_id", "id": "s.id::text", "emails.value": "s.email",
         "emails": "s.email"},
    )  # fmt: skip
    source = f"from scim_users s where s.org_id = cast(:o as uuid) and {where}"
    total = await _one(session, f"select count(*)::int as n {source}", o=org_id, **args)
    rows = await _all(
        session,
        f"select {_PERSON} {source} order by s.created_at, s.id limit :n offset :skip",
        o=org_id,
        n=count,
        skip=start - 1,
        **args,
    )
    groups = await _groups_of(session, [r["id"] for r in rows])
    return listing([user_out(r, groups[r["id"]], base) for r in rows], total["n"] if total else 0, start)


def listing(resources: list[dict[str, Any]], total: int, start: int) -> dict[str, Any]:
    return {
        "schemas": [LIST],
        "totalResults": total,
        "startIndex": start,
        "itemsPerPage": len(resources),
        "Resources": resources,
    }


def _full_name(u: dict[str, Any]) -> str:
    return (u["display_name"] or " ".join(x for x in (u["given_name"], u["family_name"]) if x))[:200]


async def _check_address(session: AsyncSession, org_id: str, email: str) -> dict[str, Any]:
    settings = await identity.of_workspace(session, org_id)
    if settings["domains"] and domain_of(email) not in settings["domains"]:
        raise _bad("That email address is not in the workspace's allowed domains.")
    return settings


async def _name_taken(session: AsyncSession, org_id: str, user_name: str, but: str | None = None) -> bool:
    return bool(
        await _one(
            session,
            """select 1 as x from scim_users where org_id = cast(:o as uuid) and lower(user_name) = lower(:n)
                and id is distinct from cast(cast(:b as text) as uuid)""",
            o=org_id,
            n=user_name,
            b=but,
        )
    )


async def add_user(session: AsyncSession, org_id: str, u: dict[str, Any], by: str) -> str:
    settings = await _check_address(session, org_id, u["email"])
    taken = ScimError(409, "That person is already here.", "uniqueness")
    if await _name_taken(session, org_id, u["user_name"]):
        raise taken
    account = await _one(session, "select id::text as id from users where lower(email) = :e", e=u["email"])
    if account and await _one(
        session,
        "select 1 as x from scim_users where org_id = cast(:o as uuid) and user_id = cast(:u as uuid)",
        o=org_id,
        u=account["id"],
    ):
        raise taken
    user_id = (
        str(account["id"])
        if account
        else await identity.make_account(session, org_id, u["email"], _full_name(u), settings["default_role"])
    )
    if not u["active"]:
        await _not_the_owner(session, org_id, user_id, u, by)
    row = await _one(
        session,
        """insert into scim_users (org_id, user_id, user_name, external_id, email, given_name, family_name,
                                   display_name, active)
           values (cast(:o as uuid), cast(:u as uuid), :user_name, :external_id, :email, :given_name, :family_name,
                   :display_name, :active) returning id::text as id""",
        o=org_id,
        u=user_id,
        **u,
    )
    assert row is not None
    await write_audit(
        session, org_id, None, by, "Added a person from the directory", "user", user_id,
        {"member": u["email"], "active": u["active"]},
    )  # fmt: skip
    if u["active"]:
        await _bring_in(session, org_id, user_id, u, settings, by)
    else:
        await leave(session, org_id, user_id)
    return str(row["id"])


async def _bring_in(
    session: AsyncSession, org_id: str, user_id: str, u: dict[str, Any], settings: dict[str, Any], by: str
) -> None:
    if await identity.add_member(session, org_id, user_id, settings["default_role"]):
        await write_audit(
            session, org_id, None, by, "Joined workspace", "user", user_id,
            {"member": u["email"], "role": settings["default_role"], "through": "the directory"},
        )  # fmt: skip
    # An invitation to somebody who is in has nothing left to offer.
    await _do(
        session,
        """update invitations set status = 'accepted', accepted_at = now(), accepted_by = cast(:u as uuid)
            where org_id = cast(:o as uuid) and lower(email) = :e and status = 'pending' and not as_owner""",
        o=org_id,
        e=u["email"],
        u=user_id,
    )


async def _not_the_owner(session: AsyncSession, org_id: str, user_id: str, u: dict[str, Any], by: str) -> None:
    owner = await _one(session, "select owner_id::text as id from orgs where id = cast(:o as uuid)", o=org_id)
    if owner and owner["id"] == user_id:
        await session.rollback()  # nothing of the request is kept, but that it was asked for is
        await write_audit(
            session, org_id, None, by, "Refused to end the owner's access", "user", user_id, {"member": u["email"]}
        )
        await session.commit()
        raise ScimError(403, OWNER)


async def change_user(session: AsyncSession, org_id: str, scim_id: str, u: dict[str, Any], by: str) -> None:
    """Carries out what the directory now says about a person."""
    before = await get_user(session, org_id, scim_id, hold=True)
    user_id = before["user_id"]
    if before["active"] and not u["active"]:
        await _not_the_owner(session, org_id, user_id, u, by)
    if await _name_taken(session, org_id, u["user_name"], scim_id):
        raise ScimError(409, "Another person here has that userName.", "uniqueness")
    settings = (
        await _check_address(session, org_id, u["email"])
        if u["email"] != before["email"]
        else await identity.of_workspace(session, org_id)
    )
    await _correct(session, org_id, user_id, before, u, by)
    await _do(
        session,
        """update scim_users set user_name = :user_name, external_id = :external_id, email = :email,
                  given_name = :given_name, family_name = :family_name, display_name = :display_name,
                  active = :active, updated_at = now() where id = cast(:i as uuid)""",
        i=scim_id,
        **{
            k: u[k]
            for k in ("user_name", "external_id", "email", "given_name", "family_name", "display_name", "active")
        },
    )
    if before["active"] and not u["active"]:
        await end_access(session, org_id, user_id, u["email"], by)
    elif u["active"] and not before["active"]:
        await write_audit(
            session, org_id, None, by, "Restored a person's access", "user", user_id, {"member": u["email"]}
        )
        await _bring_in(session, org_id, user_id, u, settings, by)
        await sync_roles(session, org_id, [scim_id], by)


async def _correct(
    session: AsyncSession, org_id: str, user_id: str, before: dict[str, Any], u: dict[str, Any], by: str
) -> None:
    """A changed name or address, carried to the account when this workspace made it."""
    name, was = _full_name(u), _full_name(before)
    if name == was and u["email"] == before["email"]:
        return
    if u["email"] != before["email"] and await _one(
        session,
        "select 1 as x from users where lower(email) = :e and id <> cast(:u as uuid) and exists"
        " (select 1 from users m where m.id = cast(:u as uuid) and m.managed_by_org = cast(:o as uuid))",
        e=u["email"],
        u=user_id,
        o=org_id,
    ):
        raise ScimError(409, "Another account has that email address.", "uniqueness")
    row = await _one(
        session,
        """update users set email = :e, name = case when :n = '' then name else :n end
            where id = cast(:u as uuid) and managed_by_org = cast(:o as uuid) returning id""",
        e=u["email"],
        n=name,
        u=user_id,
        o=org_id,
    )
    if row:
        await write_audit(
            session, org_id, None, by, "Updated a person from the directory", "user", user_id,
            {"member": u["email"], **({"was": before["email"]} if u["email"] != before["email"] else {})},
        )  # fmt: skip


async def end_access(session: AsyncSession, org_id: str, user_id: str, email: str, by: str) -> None:
    await leave(session, org_id, user_id)
    await write_audit(session, org_id, None, by, "Ended a person's access", "user", user_id, {"member": email})


async def remove_user(session: AsyncSession, org_id: str, scim_id: str, by: str) -> None:
    before = await get_user(session, org_id, scim_id, hold=True)
    await _not_the_owner(session, org_id, before["user_id"], before, by)
    if before["active"]:
        await end_access(session, org_id, before["user_id"], before["email"], by)
    await _do(session, "delete from scim_users where id = cast(:i as uuid)", i=scim_id)
    # While the directory lists them as switched off their API keys are refused (app/api/public_api.py).
    # Nothing lists them now, so the keys end here.
    await _do(
        session,
        """update api_keys set revoked_at = now()
            where org_id = cast(:o as uuid) and created_by = cast(:u as uuid) and revoked_at is null""",
        o=org_id,
        u=before["user_id"],
    )
    await write_audit(
        session, org_id, None, by, "Removed a person from the directory", "user", before["user_id"],
        {"member": before["email"]},
    )  # fmt: skip


async def sync_roles(session: AsyncSession, org_id: str, scim_ids: list[str] | None, by: str) -> None:
    """Gives people (None: everyone the directory looks after) the role their groups now give them."""
    settings = await identity.of_workspace(session, org_id)
    rows = await _all(
        session,
        """select id::text as id, user_id::text as user_id from scim_users
            where org_id = cast(:o as uuid) and active
              and (cast(:i as uuid[]) is null or id = any(cast(:i as uuid[])))""",
        o=org_id,
        i=scim_ids,
    )
    groups = await _groups_of(session, [r["id"] for r in rows])
    for r in rows:
        names = tuple(n for g in groups[r["id"]] for n in (g["display_name"], g["external_id"]) if n)
        role = identity.role_for(settings, names)
        if role:
            await identity.set_role(session, org_id, r["user_id"], role, by)


# ── groups ─────────────────────────────────────────────────────────────────────


async def _members(session: AsyncSession, group_id: str) -> list[dict[str, Any]]:
    return await _all(
        session,
        """select s.id::text as id, s.user_name from scim_group_members m join scim_users s on s.id = m.scim_user_id
            where m.group_id = cast(:g as uuid) order by s.user_name""",
        g=group_id,
    )


def group_out(r: dict[str, Any], members: list[dict[str, Any]] | None, base: str) -> dict[str, Any]:
    return {
        "schemas": [GROUP],
        "id": r["id"],
        **({"externalId": r["external_id"]} if r["external_id"] else {}),
        "displayName": r["display_name"],
        **(
            {}
            if members is None
            else {
                "members": [
                    {"value": m["id"], "display": m["user_name"], "$ref": f"{base}/Users/{m['id']}"} for m in members
                ]
            }
        ),
        "meta": _meta("Group", r, base),
    }


_GROUP = "id::text as id, display_name, external_id, created_at, updated_at"


async def _group(session: AsyncSession, org_id: str, group_id: str, *, hold: bool = False) -> dict[str, Any]:
    row = await _one(
        session,
        f"""select {_GROUP} from scim_groups where id = cast(:i as uuid) and org_id = cast(:o as uuid)
            {"for update" if hold else ""}""",
        i=group_id,
        o=org_id,
    )
    if not row:
        raise ScimError(404, "No such group.")
    return row


async def show_group(session: AsyncSession, org_id: str, group_id: str, base: str, *, members: bool = True) -> dict:
    r = await _group(session, org_id, group_id)
    return group_out(r, await _members(session, group_id) if members else None, base)


async def list_groups(
    session: AsyncSession, org_id: str, given: str | None, start: int, count: int, base: str, *, members: bool
) -> dict[str, Any]:
    where, args = _filter(given, {"displayname": "display_name", "externalid": "external_id", "id": "id::text"})
    source = f"from scim_groups where org_id = cast(:o as uuid) and {where}"
    total = await _one(session, f"select count(*)::int as n {source}", o=org_id, **args)
    rows = await _all(
        session,
        f"select {_GROUP} {source} order by created_at, id limit :n offset :skip",
        o=org_id,
        n=count,
        skip=start - 1,
        **args,
    )
    return listing(
        [group_out(r, await _members(session, r["id"]) if members else None, base) for r in rows],
        total["n"] if total else 0,
        start,
    )


def _ids(value: Any) -> list[str]:
    """The people a members value names."""
    entries = value if isinstance(value, list) else [value]
    out = []
    for e in entries:
        v = e.get("value") if isinstance(e, dict) else e
        if not isinstance(v, str) or not re.fullmatch(r"[0-9a-fA-F-]{36}", v):
            raise _bad("Name each member by their id here.")
        out.append(v.lower())
    if len(out) > 5000:
        raise ScimError(413, "Send at most 5,000 members at a time.")
    return list(dict.fromkeys(out))


async def _put_in(session: AsyncSession, org_id: str, group_id: str, ids: list[str]) -> None:
    known = {
        r["id"]
        for r in await _all(
            session,
            "select id::text as id from scim_users where org_id = cast(:o as uuid) and id = any(cast(:i as uuid[]))",
            o=org_id,
            i=ids,
        )
    }
    if len(known) != len(ids):
        raise _bad("One of the members is not a person here.")
    await _do(
        session,
        """insert into scim_group_members (group_id, scim_user_id)
           select cast(:g as uuid), unnest(cast(:i as uuid[])) on conflict do nothing""",
        g=group_id,
        i=ids,
    )


async def _take_out(session: AsyncSession, group_id: str, ids: list[str] | None) -> None:
    await _do(
        session,
        """delete from scim_group_members where group_id = cast(:g as uuid)
            and (cast(:i as uuid[]) is null or scim_user_id = any(cast(:i as uuid[])))""",
        g=group_id,
        i=ids,
    )


async def _group_name(session: AsyncSession, org_id: str, given: Any, but: str | None = None) -> str:
    name = _words(given, "displayName")
    if not name:
        raise _bad("displayName is required.")
    if await _one(
        session,
        """select 1 as x from scim_groups where org_id = cast(:o as uuid) and lower(display_name) = lower(:n)
            and id is distinct from cast(cast(:b as text) as uuid)""",
        o=org_id,
        n=name,
        b=but,
    ):
        raise ScimError(409, "There is already a group with that name.", "uniqueness")
    return name


async def add_group(session: AsyncSession, org_id: str, body: dict[str, Any], by: str) -> str:
    name = await _group_name(session, org_id, body.get("displayName"))
    row = await _one(
        session,
        """insert into scim_groups (org_id, display_name, external_id) values (cast(:o as uuid), :n, :e)
           returning id::text as id""",
        o=org_id,
        n=name,
        e=_words(body.get("externalId"), "externalId") or None,
    )
    assert row is not None
    ids = _ids(body["members"]) if body.get("members") else []
    if ids:
        await _put_in(session, org_id, row["id"], ids)
        await sync_roles(session, org_id, ids, by)
    await _group_audit(session, org_id, by, "Added a directory group", row["id"], name, len(ids))
    return str(row["id"])


async def _group_audit(
    session: AsyncSession, org_id: str, by: str, action: str, group_id: str, name: str, people: int
) -> None:
    await write_audit(session, org_id, None, by, action, "user", None, {"name": name, "people": people, "id": group_id})


async def change_group(
    session: AsyncSession, org_id: str, group_id: str, body: dict[str, Any], by: str, *, whole: bool
) -> None:
    g = await _group(session, org_id, group_id, hold=True)
    before = {m["id"] for m in await _members(session, group_id)}
    if whole:
        changes: list[tuple[str, str | None, Any]] = [
            ("replace", "displayName", body.get("displayName")),
            ("replace", "externalId", body.get("externalId")),
            ("replace", "members", body.get("members") or []),
        ]
    else:
        changes = _operations(body)
    for op, path, value in changes:
        if path is None:
            if op == "remove" or not isinstance(value, dict):
                raise _bad("Say which attribute to change.", "noTarget")
            for k, v in value.items():
                await _one_change(session, org_id, g, op, k, v)
        else:
            await _one_change(session, org_id, g, op, path, value)
    await _do(
        session,
        """update scim_groups set display_name = :n, external_id = :e, updated_at = now()
            where id = cast(:i as uuid)""",
        n=g["display_name"],
        e=g["external_id"],
        i=group_id,
    )
    after = {m["id"] for m in await _members(session, group_id)}
    # A renamed group may give another role to everyone in it.
    await sync_roles(session, org_id, sorted(before | after), by)
    await _group_audit(session, org_id, by, "Changed a directory group", group_id, g["display_name"], len(after))


async def _one_change(session: AsyncSession, org_id: str, g: dict[str, Any], op: str, path: str, value: Any) -> None:
    m = _PATH.fullmatch(re.sub(r"^urn:ietf:params:scim:schemas:core:2\.0:Group:", "", path, flags=re.I))
    name = m.group(1).lower() if m else ""
    if name == "displayname":
        if op == "remove":
            raise _bad("displayName cannot be removed.", "mutability")
        g["display_name"] = await _group_name(session, org_id, value, g["id"])
    elif name == "externalid":
        g["external_id"] = _words(value, "externalId") or None if op != "remove" else None
    elif name == "members" and m:
        one = [m.group(3).lower()] if m.group(3) and (m.group(2) or "").lower() == "value" else None
        if op == "remove":
            await _take_out(session, g["id"], _ids(one) if one else _ids(value) if value else None)
            return
        if op == "replace":
            await _take_out(session, g["id"], None)
        ids = _ids(value) if value else []
        if ids:
            await _put_in(session, org_id, g["id"], ids)
    elif name not in ("schemas", "id", "meta"):
        raise _bad("That path cannot be read.", "invalidPath")


async def remove_group(session: AsyncSession, org_id: str, group_id: str, by: str) -> None:
    g = await _group(session, org_id, group_id, hold=True)
    people = [m["id"] for m in await _members(session, group_id)]
    await _do(session, "delete from scim_groups where id = cast(:i as uuid)", i=group_id)
    await sync_roles(session, org_id, people, by)
    await _group_audit(session, org_id, by, "Removed a directory group", group_id, g["display_name"], len(people))
