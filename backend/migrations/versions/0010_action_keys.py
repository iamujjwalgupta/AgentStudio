"""The action key on the rows a tool writes in the platform's own tables, so a retried call
finds what it wrote instead of writing it again (class C-int, tool-inventory.md):
documents (write_file), deliverables (present_result), and a child run (invoke_agent,
runs.parent_action_key).

Nullable, so existing rows and current inserts are unaffected. Unique where set: one row
per key.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-10
"""

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

COLUMNS = (("documents", "action_key"), ("deliverables", "action_key"), ("runs", "parent_action_key"))


def upgrade() -> None:
    for table, column in COLUMNS:
        op.execute(f"alter table {table} add column if not exists {column} text")
        op.execute(
            f"create unique index if not exists {table}_{column} on {table} ({column}) where {column} is not null"
        )


def downgrade() -> None:
    for table, column in COLUMNS:
        op.execute(f"drop index if exists {table}_{column}")
        op.execute(f"alter table {table} drop column if exists {column}")
