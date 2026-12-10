"""What automatic recovery needs on a run (Phase 1b stage 6, app/engine/recovery.py).

runs.resumable: the run was started by this (Python) engine with the action log on, so every
call it makes is logged and a stopped run can be carried on without repeating one. False for
every existing run and for every run the legacy Next.js app starts on a shared database
(Decision 6), which recovery therefore never touches.

runs.recovery_attempts: how often recovery has taken the run over, so a run that keeps
stopping the worker is ended rather than retried for ever.

Constant defaults: no table rewrite (PostgreSQL 11 and later).

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-10
"""

from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("alter table runs add column if not exists resumable boolean not null default false")
    op.execute("alter table runs add column if not exists recovery_attempts integer not null default 0")
    # What recovery looks through every minute: only resumable runs that have not ended.
    op.execute(
        """create index if not exists runs_recoverable on runs (status)
           where resumable and status in ('running', 'awaiting_approval', 'awaiting_outcome_check')"""
    )


def downgrade() -> None:
    op.execute("drop index if exists runs_recoverable")
    op.execute("alter table runs drop column if exists recovery_attempts")
    op.execute("alter table runs drop column if exists resumable")
