"""Files a run wrote belong to that run.

documents.run_id names the run that wrote a generated file (write_file), so the run
page and the conversation can show a run's files first, as its deliverables, instead
of leaving them to be found in the answer's text. Null for uploads, and for files
written before this column (those are still found through the run's steps).

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-04
"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("alter table documents add column if not exists run_id uuid references runs(id) on delete set null")
    op.execute("create index if not exists idx_documents_run on documents (run_id) where run_id is not null")


def downgrade() -> None:
    op.execute("drop index if exists idx_documents_run")
    op.execute("alter table documents drop column if exists run_id")
