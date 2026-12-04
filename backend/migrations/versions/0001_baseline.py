"""Baseline: the schema as the Next.js app defines it today (db/schema.sql).

On a new, empty database `alembic upgrade head` creates everything. On a database
the Next.js app already set up, do NOT upgrade: mark it as at the baseline with
`alembic stamp 0001` (the tables are already there). `python -m app.db.migrate`, which
deploys run, makes that choice itself, after checking the tables are all there.

sql/0001_baseline.sql is a frozen copy of db/schema.sql. It still contains the
one-time backfills under review as Batch 1 step 5 (C4); on an empty database they
insert nothing. Schema changes from here on are new migrations, not edits here.

Revision ID: 0001
Revises:
Create Date: 2026-12-02
"""

from pathlib import Path

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    sql = (Path(__file__).resolve().parents[1] / "sql" / "0001_baseline.sql").read_text(encoding="utf-8")
    # Many statements and literal % signs: run through the raw psycopg connection,
    # where a query without parameters is sent as-is.
    op.get_bind().connection.driver_connection.execute(sql)  # type: ignore[union-attr]


def downgrade() -> None:
    raise NotImplementedError("The baseline cannot be undone. Restore from a backup instead.")
