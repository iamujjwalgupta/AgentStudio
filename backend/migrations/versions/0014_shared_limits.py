"""Counters every instance of the API shares (app/security/limits.py): an agent's runs in the
last minute, and failed sign-ins. Until now each instance counted in its own memory, so two
instances allowed twice as much and a restart forgot a lock-out.

key names what is counted. For sign-ins it is a keyed hash, so the table holds no email address
or IP address. hits are the times counted; a row past expires_at says nothing any more and is
removed as others are added.

Additive: nothing reads this in the Next.js app.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-23
"""

from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """create table if not exists limit_counters (
             key text primary key,
             hits timestamptz[] not null default '{}',
             locked_until timestamptz,
             expires_at timestamptz not null)"""
    )
    op.execute("create index if not exists idx_limit_counters_expires on limit_counters (expires_at)")


def downgrade() -> None:
    op.execute("drop table if exists limit_counters")
