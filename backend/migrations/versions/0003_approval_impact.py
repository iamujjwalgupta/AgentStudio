"""Approval impact: what a held database change would do, worked out by the platform.

approvals.impact holds, for a held sql_execute, the result of running the statement in
a transaction that is always rolled back: how many records it changes, which ones,
their values before and after, a total, and a plain-language summary ("Set payment
hold on 10 invoices"). The approval card leads with it; the SQL is a detail. When the
approved change runs, it must change exactly those records. See app/tools/impact.py.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-04
"""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("alter table approvals add column if not exists impact jsonb")


def downgrade() -> None:
    op.execute("alter table approvals drop column if exists impact")
