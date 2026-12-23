"""Enterprise sign-in and platform governance (Workstream H).

Sessions: auth_sessions, one row for each sign-in, so that one can be ended. `everywhere` is a
password sign-in; `org_ids` are the workspaces whose own identity provider signed the person in.

A workspace's identity (its owner decides): workspace_identity (OpenID Connect, who may join, which
groups give which role), sso_identities (who a provider's subject is here), scim_tokens,
scim_users, scim_groups, scim_group_members.

The platform: platform_admins, platform_settings (one row), org_controls (suspension and the
spending limit of one workspace), platform_audit_events, support_access (leave a workspace gives
platform administrators to read its runs, for a time).

Additive: users gains disabled_at, sessions_valid_from and managed_by_org; invitations gains
as_owner. With nothing in the new tables everything works as before.

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-23
"""

from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None

TABLES = (
    """create table if not exists auth_sessions (
         id uuid primary key,
         user_id uuid not null references users(id) on delete cascade,
         method text not null check (method in ('password', 'sso')),
         everywhere boolean not null,
         org_ids uuid[] not null default '{}',
         ip text not null default '',
         user_agent text not null default '',
         created_at timestamptz not null default now(),
         last_seen_at timestamptz not null default now(),
         expires_at timestamptz not null,
         revoked_at timestamptz,
         revoked_why text,
         platform_token_hash text,
         platform_until timestamptz)""",
    "create index if not exists idx_auth_sessions_user on auth_sessions (user_id, created_at desc)",
    "create index if not exists idx_auth_sessions_expires on auth_sessions (expires_at)",
    """create table if not exists workspace_identity (
         org_id uuid primary key references orgs(id) on delete cascade,
         sign_in_name text unique,
         issuer text,
         client_id text,
         client_secret_enc text,
         enabled boolean not null default false,
         required boolean not null default false,
         trust_email boolean not null default false,
         let_in text not null default 'members' check (let_in in ('members', 'domains')),
         domains text[] not null default '{}',
         default_role text not null default 'builder' check (default_role in ('builder', 'approver')),
         groups_claim text not null default 'groups',
         role_groups jsonb not null default '{}'::jsonb,
         updated_by uuid references users(id) on delete set null,
         updated_at timestamptz not null default now())""",
    """create table if not exists sso_identities (
         id uuid primary key default gen_random_uuid(),
         org_id uuid not null references orgs(id) on delete cascade,
         issuer text not null,
         subject text not null,
         user_id uuid not null references users(id) on delete cascade,
         email text not null default '',
         created_at timestamptz not null default now(),
         last_used_at timestamptz not null default now(),
         unique (org_id, issuer, subject),
         unique (org_id, issuer, user_id))""",
    """create table if not exists scim_tokens (
         id uuid primary key default gen_random_uuid(),
         org_id uuid not null references orgs(id) on delete cascade,
         name text not null,
         prefix text not null,
         token_hash text not null unique,
         created_by uuid references users(id) on delete set null,
         created_by_name text not null default '',
         created_at timestamptz not null default now(),
         last_used_at timestamptz,
         revoked_at timestamptz)""",
    """create table if not exists scim_users (
         id uuid primary key default gen_random_uuid(),
         org_id uuid not null references orgs(id) on delete cascade,
         user_id uuid not null references users(id) on delete cascade,
         user_name text not null,
         external_id text,
         email text not null,
         given_name text not null default '',
         family_name text not null default '',
         display_name text not null default '',
         active boolean not null default true,
         created_at timestamptz not null default now(),
         updated_at timestamptz not null default now(),
         unique (org_id, user_id))""",
    "create unique index if not exists uniq_scim_users_name on scim_users (org_id, lower(user_name))",
    """create table if not exists scim_groups (
         id uuid primary key default gen_random_uuid(),
         org_id uuid not null references orgs(id) on delete cascade,
         display_name text not null,
         external_id text,
         created_at timestamptz not null default now(),
         updated_at timestamptz not null default now())""",
    "create unique index if not exists uniq_scim_groups_name on scim_groups (org_id, lower(display_name))",
    """create table if not exists scim_group_members (
         group_id uuid not null references scim_groups(id) on delete cascade,
         scim_user_id uuid not null references scim_users(id) on delete cascade,
         primary key (group_id, scim_user_id))""",
    "create index if not exists idx_scim_group_members_user on scim_group_members (scim_user_id)",
    """create table if not exists org_controls (
         org_id uuid primary key references orgs(id) on delete cascade,
         suspended_at timestamptz,
         suspended_why text not null default '',
         suspended_by uuid references users(id) on delete set null,
         monthly_usd numeric(12,2) check (monthly_usd >= 0),
         updated_at timestamptz not null default now())""",
    """create table if not exists platform_admins (
         user_id uuid primary key references users(id) on delete cascade,
         granted_by uuid references users(id) on delete set null,
         granted_by_name text not null default '',
         granted_at timestamptz not null default now())""",
    """create table if not exists platform_settings (
         id boolean primary key default true check (id),
         policy jsonb not null default '{}'::jsonb,
         updated_by uuid references users(id) on delete set null,
         updated_at timestamptz not null default now())""",
    # No references: what was done stays on record when the person or the workspace is gone.
    """create table if not exists platform_audit_events (
         id bigint generated always as identity primary key,
         at timestamptz not null default now(),
         actor_id uuid,
         actor_name text not null,
         action text not null,
         entity text not null,
         entity_id text,
         org_id uuid,
         org_name text,
         detail jsonb not null default '{}'::jsonb)""",
    "create index if not exists idx_platform_audit_at on platform_audit_events (at desc, id desc)",
    """create table if not exists support_access (
         id uuid primary key default gen_random_uuid(),
         org_id uuid not null references orgs(id) on delete cascade,
         status text not null default 'requested' check (status in ('requested', 'approved', 'declined', 'ended')),
         reason text not null,
         requested_by uuid references users(id) on delete cascade,
         requested_by_name text not null,
         created_at timestamptz not null default now(),
         decided_by uuid references users(id) on delete set null,
         decided_by_name text,
         decided_at timestamptz,
         expires_at timestamptz,
         constraint support_access_ends check (status <> 'approved' or expires_at is not null))""",
    "create index if not exists idx_support_access_org on support_access (org_id, created_at desc)",
)

NAMES = (
    "support_access", "platform_audit_events", "platform_settings", "platform_admins", "org_controls",
    "scim_group_members", "scim_groups", "scim_users", "scim_tokens", "sso_identities", "workspace_identity",
    "auth_sessions",
)  # fmt: skip


def upgrade() -> None:
    op.execute("alter table users add column if not exists disabled_at timestamptz")
    op.execute("alter table users add column if not exists sessions_valid_from timestamptz")
    op.execute("alter table users add column if not exists managed_by_org uuid references orgs(id) on delete set null")
    op.execute("alter table invitations add column if not exists as_owner boolean not null default false")
    for statement in TABLES:
        op.execute(statement)


def downgrade() -> None:
    for table in NAMES:
        op.execute(f"drop table if exists {table}")
    op.execute("alter table invitations drop column if exists as_owner")
    for column in ("managed_by_org", "sessions_valid_from", "disabled_at"):
        op.execute(f"alter table users drop column if exists {column}")
