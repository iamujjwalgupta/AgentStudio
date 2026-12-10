"""Replayed model calls are marked, and cost nothing.

A run replayed from a recording (MODEL_MODE=replay; test and CI only, refused in
production) still records its usage, so tests and diagnostics see it. usage_events.replayed
marks those rows: they are written at zero cost and left out of usage limits and the Usage
page, which count tokens as well as dollars (docs/adr/ADR-004, amendment; Phase 1a WS5).

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-10
"""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # A constant default: a catalogue change on Postgres 11+, not a table rewrite.
    op.execute("alter table usage_events add column if not exists replayed boolean not null default false")
    op.execute("create index if not exists idx_usage_events_replayed on usage_events (org_id, at) where replayed")


def downgrade() -> None:
    op.execute("drop index if exists idx_usage_events_replayed")
    op.execute("alter table usage_events drop column if exists replayed")
