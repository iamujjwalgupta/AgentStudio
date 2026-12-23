"""What was noticed in the text a step brought in (run_steps.flags): wording that tries to give
the agent instructions, in words (app/security/untrusted.py). Null when nothing was.

Additive: the Next.js app does not write or read it.

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-23
"""

from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("alter table run_steps add column if not exists flags jsonb")


def downgrade() -> None:
    op.execute("alter table run_steps drop column if exists flags")
