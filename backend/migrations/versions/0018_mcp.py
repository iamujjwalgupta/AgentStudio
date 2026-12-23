"""MCP servers and signing in to them (Workstream F, app/domain/mcp.py).

mcp_tools: the tools each server (a connection of kind "mcp") offers, as it last described them,
and what an admin decided about each. `digest` is of that description: an approval is for it, and
ends when it changes.

oauth_clients: how this installation is known to a server's sign-in service, one for each server.
oauth_tokens: one person's sign-in to one server. Goes with the client it was made with.
oauth_states: a sign-in in progress, taken once.

Every secret in them is sealed (app/security/crypto.py). Additive: no existing table changes.

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-23
"""

from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """create table if not exists mcp_tools (
             id uuid primary key default gen_random_uuid(),
             org_id uuid not null references orgs(id) on delete cascade,
             connection_id uuid not null references connections(id) on delete cascade,
             name text not null,
             tool_id text not null,
             title text not null,
             description text not null default '',
             input_schema jsonb not null,
             annotations jsonb not null default '{}'::jsonb,
             digest text not null,
             status text not null default 'new' check (status in ('new', 'approved', 'blocked', 'changed')),
             effect text check (effect in ('read', 'write', 'destructive')),
             repeatable boolean not null default false,
             offered boolean not null default true,
             previous jsonb,
             rated_by uuid references users(id) on delete set null,
             rated_at timestamptz,
             created_at timestamptz not null default now(),
             seen_at timestamptz not null default now(),
             constraint mcp_tools_approved_is_rated check (status <> 'approved' or effect is not null),
             unique (connection_id, name),
             unique (org_id, tool_id))"""
    )
    op.execute(
        """create table if not exists oauth_clients (
             connection_id uuid primary key references connections(id) on delete cascade,
             org_id uuid not null references orgs(id) on delete cascade,
             url text not null,
             redirect_uri text not null,
             service jsonb not null,
             client_id text not null,
             client_secret_enc text,
             auth_method text not null,
             created_at timestamptz not null default now())"""
    )
    op.execute(
        """create table if not exists oauth_tokens (
             id uuid primary key default gen_random_uuid(),
             org_id uuid not null references orgs(id) on delete cascade,
             connection_id uuid not null references oauth_clients(connection_id) on delete cascade,
             user_id uuid not null references users(id) on delete cascade,
             access_enc text not null,
             refresh_enc text,
             expires_at timestamptz,
             scope text,
             wanted_scope text,
             created_at timestamptz not null default now(),
             updated_at timestamptz not null default now(),
             unique (connection_id, user_id))"""
    )
    op.execute(
        """create table if not exists oauth_states (
             state_digest text primary key,
             org_id uuid not null references orgs(id) on delete cascade,
             user_id uuid not null references users(id) on delete cascade,
             connection_id uuid not null references connections(id) on delete cascade,
             verifier_enc text not null,
             scope text,
             created_at timestamptz not null default now(),
             expires_at timestamptz not null)"""
    )


def downgrade() -> None:
    for table in ("oauth_states", "oauth_tokens", "oauth_clients", "mcp_tools"):
        op.execute(f"drop table if exists {table}")
