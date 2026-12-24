"""Whose data the current work may touch, and which rows are whose.

Every query names its workspace itself; nothing here changes what one returns. This says the
same thing a second time, in one place, so it can be checked: `ROWS` gives each table's rule (a
Postgres row-level security policy could use it as it stands), and the context says which
workspace a request or a run is working for. app/db/rls_audit.py compares the two.

A request works for the workspace its person is looking at, a run for the workspace it belongs
to. Work for no single workspace (signing in, the scheduler, recovery) has no context and is not
checked. The few things a person does across workspaces say so where they do it, with the reason:

    with cross_workspace("a share is offered to another workspace"):
"""

import functools
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from typing import Any, NamedTuple


class Scope(NamedTuple):
    org_id: str | None = None
    # Why the work may reach other workspaces, when it may.
    across: str | None = None
    # Who is asking, when a person is: some rows are theirs whatever workspace they look at.
    user_id: str | None = None


_NOBODY = Scope()  # work for no single workspace
_scope: ContextVar[Scope] = ContextVar("tenancy_scope", default=_NOBODY)


def scope() -> Scope:
    return _scope.get()


def enter(org_id: str, user_id: str | None = None) -> None:
    """From here to the end of this request (or task), the work is for this workspace."""
    _scope.set(Scope(org_id, user_id=user_id))


@contextmanager
def workspace(org_id: str, user_id: str | None = None) -> Iterator[None]:
    token = _scope.set(Scope(org_id, user_id=user_id))
    try:
        yield
    finally:
        _scope.reset(token)


@contextmanager
def cross_workspace(reason: str) -> Iterator[None]:
    assert reason.strip(), "Say why this may reach other workspaces."
    token = _scope.set(_scope.get()._replace(across=reason))
    try:
        yield
    finally:
        _scope.reset(token)


def across_workspaces[**P, R](reason: str) -> Callable[[Callable[P, Awaitable[R]]], Callable[P, Awaitable[R]]]:
    """cross_workspace for a whole function."""

    def of(work: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
        @functools.wraps(work)
        async def scoped(*args: P.args, **kwargs: P.kwargs) -> R:
            with cross_workspace(reason):
                return await work(*args, **kwargs)

        return scoped

    return of


def starting_a_run[**P, R](work: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
    """Work given its workspace by name (org_id=...), done for that workspace."""

    @functools.wraps(work)
    async def scoped(*args: P.args, **kwargs: P.kwargs) -> R:
        with workspace(str(kwargs["org_id"])):
            return await work(*args, **kwargs)

    return scoped


def driving_a_run[**P, R](work: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
    """Work on one run (deps, run_id, ...), done for the run's workspace whoever asked for it: a
    person, the scheduler or recovery. The run is looked up only while the audit is on."""

    @functools.wraps(work)
    async def scoped(*args: P.args, **kwargs: P.kwargs) -> R:
        deps: Any = args[0]
        if not deps.settings.rls_audit:
            return await work(*args, **kwargs)
        with cross_workspace("finding whose run this is"):
            run = await deps.one("select org_id::text as org_id from runs where id = cast(:r as uuid)", r=args[1])
        with workspace(run["org_id"]) if run else nullcontext():
            return await work(*args, **kwargs)

    return scoped


# The workspace, as a policy would read it.
ORG = "current_setting('app.org_id')::uuid"
PERSON = "nullif(current_setting('app.user_id', true), '')::uuid"
_OWN = f"org_id = {ORG}"


def _of(column: str, parent: str, key: str = "id") -> str:
    return f"{column} in (select {key} from public.{parent} where {_OWN})"


# Which rows of a table belong to the workspace.
ROWS: dict[str, str] = {
    **dict.fromkeys(
        (
            "action_log", "agent_eval_runs", "agent_eval_suites", "agents", "alert_rules", "api_keys", "approvals",
            "apps", "audit_events", "chats", "connections", "deliverables", "documents", "eval_batches",
            "eval_cases", "health_alerts", "invitations", "mcp_tools", "memberships", "notifications",
            "oauth_clients", "oauth_states", "oauth_tokens", "org_controls", "runs", "scim_groups", "scim_tokens",
            "scim_users", "security_policies", "skill_blobs", "skill_download_requests", "skill_versions", "skills",
            "sso_identities", "support_access", "usage_alerts", "usage_events", "usage_limits",
            "workspace_hidden_apps", "workspace_identity",
        ),
        _OWN,
    ),
    "orgs": f"id = {ORG}",
    "agent_versions": _of("agent_id", "agents"),
    "run_steps": _of("run_id", "runs"),
    "file_views": _of("run_id", "runs"),
    "adk_sessions": _of("id", "runs", "id::text"),
    "adk_events": _of("session_id", "runs", "id::text"),
    "connection_webhooks": _of("connection_id", "connections"),
    "eval_results": _of("batch_id", "eval_batches"),
    "eval_recordings": _of("case_id", "eval_cases"),
    "scim_group_members": _of("group_id", "scim_groups"),
    # Both sides see a share, and so does the person it is offered to, wherever they are.
    "agent_shares": f"(from_org_id = {ORG} or to_org_id = {ORG} or to_user_id = {PERSON})",
}  # fmt: skip

# Tables that belong to no one workspace, and why.
SHARED: dict[str, str] = {
    "users": "a person can belong to several workspaces; which, is in memberships",
    "limit_counters": "sign-in attempts and rate limits, by a digest or an agent's id",
    "alembic_version": "the schema's version",
    "auth_sessions": "a person's sign-ins, whichever workspaces each one opens",
    "platform_admins": "who runs the installation, which is no workspace's role",
    "platform_settings": "what holds for every workspace, set by the platform administrators",
    "platform_audit_events": "what platform administrators did; read by them alone",
}

# References that must stay inside one workspace: (what, query for the rows that do not).
REFERENCES: dict[str, str] = {
    "runs of another workspace's agent": "select r.id from runs r join agents a on a.id = r.agent_id "
    "where r.org_id <> a.org_id",
    "runs started by another workspace's run": "select r.id from runs r join runs p on p.id = r.parent_run_id "
    "where r.org_id <> p.org_id",
    "approvals of another workspace's run": "select ap.id from approvals ap join runs r on r.id = ap.run_id "
    "where ap.org_id <> r.org_id",
    "logged actions of another workspace's run": "select l.id from action_log l join runs r on r.id = l.run_id "
    "where l.org_id <> r.org_id",
    "deliverables of another workspace's run": "select d.id from deliverables d join runs r on r.id = d.run_id "
    "where d.org_id <> r.org_id",
    "files made by another workspace's run": "select d.id from documents d join runs r on r.id = d.run_id "
    "where d.org_id <> r.org_id",
    "chats with another workspace's agent": "select c.id from chats c join agents a on a.id = c.agent_id "
    "where c.org_id <> a.org_id",
    "usage of another workspace's agent": "select u.id from usage_events u join agents a on a.id = u.agent_id "
    "where u.org_id <> a.org_id",
    "evaluation cases of another workspace's agent": "select c.id from eval_cases c join agents a on a.id = c.agent_id "
    "where c.org_id <> a.org_id",
    "evaluation batches of another workspace's agent": "select b.id from eval_batches b "
    "join agents a on a.id = b.agent_id where b.org_id <> a.org_id",
    "versions of another workspace's skill": "select v.id from skill_versions v join skills k on k.id = v.skill_id "
    "where v.org_id <> k.org_id",
    "tools of another workspace's MCP server": "select t.id from mcp_tools t "
    "join connections c on c.id = t.connection_id where t.org_id <> c.org_id",
    "sign-ins to another workspace's MCP server": "select t.id from oauth_tokens t "
    "join connections c on c.id = t.connection_id where t.org_id <> c.org_id",
    "provisioned people in another workspace's group": "select g.id from scim_group_members m "
    "join scim_groups g on g.id = m.group_id join scim_users u on u.id = m.scim_user_id where g.org_id <> u.org_id",
    "agents using another workspace's connection": "select a.id from agents a cross join lateral "
    "jsonb_array_elements(case jsonb_typeof(a.draft_spec -> 'sources') when 'array' then a.draft_spec -> 'sources' "
    "else '[]'::jsonb end) s join connections c on c.id::text = s ->> 'connectionId' where c.org_id <> a.org_id",
    "agents using another workspace's skill": "select a.id from agents a cross join lateral "
    "jsonb_array_elements(case jsonb_typeof(a.draft_spec -> 'skills') when 'array' then a.draft_spec -> 'skills' "
    "else '[]'::jsonb end) s join skills k on k.id::text = s #>> '{}' where k.org_id <> a.org_id",
}
