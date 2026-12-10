"""ADK sessions in the platform's Postgres (ADR-002 §2.5, amendment 3).

An ADK run's session is the run's (session id = run id): adk_sessions holds its state and
adk_events every event ADK appended, in order, written before ADK moves on, so a paused or
crashed run carries on in another process from what was stored. One writer per run, the
run's lease holder (ADR-005).

The columns are those of the Phase 0 spike's tables, which this adopts unchanged where they
already exist (the Phase 0 test workspace in agent_studio_v2). Unused wherever
ADK_RUNTIME_ENABLED is off.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-10
"""

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """create table if not exists adk_sessions (
             id text primary key,
             app_name text not null,
             user_id text not null,
             state jsonb not null default '{}',
             created_at timestamptz not null default now(),
             updated_at timestamptz not null default now())"""
    )
    op.execute(
        """create table if not exists adk_events (
             session_id text not null references adk_sessions(id) on delete cascade,
             seq int not null,
             event jsonb not null,
             created_at timestamptz not null default now(),
             primary key (session_id, seq))"""
    )
    op.execute("create index if not exists idx_adk_sessions_app_user on adk_sessions (app_name, user_id)")


def downgrade() -> None:
    op.execute("drop table if exists adk_events")
    op.execute("drop table if exists adk_sessions")
