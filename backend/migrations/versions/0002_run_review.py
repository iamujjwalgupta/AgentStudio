"""Run review: whether a completed run's outputs agree with its records.

runs.review is null until a run is checked, then {"status": "passed" | "needs_review",
"issues": [{"check", "message"}], "checked": [...], "at": ...}. A run whose outputs
cannot be trusted until a person looks (figures no query returned, a copy that leaves
out other lines than reported, holds that differ from what was changed) is shown as
"Completed – needs review". See app/engine/review.py.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-04
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("alter table runs add column if not exists review jsonb")


def downgrade() -> None:
    op.execute("alter table runs drop column if exists review")
