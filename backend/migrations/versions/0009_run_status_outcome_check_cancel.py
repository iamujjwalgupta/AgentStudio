"""Two run statuses: awaiting_outcome_check (a person is asked "Did this happen?",
ADR-006 §2.4) and cancelled (ADR-005 §2.7), and runs.cancel_requested_at.

The status check is re-created. Whatever its name, the one check on runs.status is
dropped, and the new one is added NOT VALID, then validated, so the exclusive lock is
brief. Nothing writes the new values yet.

The downgrade refuses while any run has a new status, rather than rewriting history.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-10
"""

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

OLD = "'running','awaiting_approval','completed','failed','rejected'"
NEW = OLD + ",'awaiting_outcome_check','cancelled'"


def _replace_status_check(values: str) -> None:
    op.execute(
        """do $$
           declare c text;
           begin
             for c in select conname from pg_constraint
                       where conrelid = 'runs'::regclass and contype = 'c'
                         and pg_get_constraintdef(oid) like '%status%'
             loop
               execute format('alter table runs drop constraint %I', c);
             end loop;
           end $$"""
    )
    op.execute(f"alter table runs add constraint runs_status_check check (status in ({values})) not valid")
    op.execute("alter table runs validate constraint runs_status_check")


def upgrade() -> None:
    _replace_status_check(NEW)
    op.execute("alter table runs add column if not exists cancel_requested_at timestamptz")


def downgrade() -> None:
    op.execute(
        """do $$ begin
             if exists (select 1 from runs where status in ('awaiting_outcome_check','cancelled')) then
               raise exception 'Runs are waiting on an outcome check or were cancelled: finish or remove them '
                               'before downgrading 0009';
             end if;
           end $$"""
    )
    op.execute("alter table runs drop column if exists cancel_requested_at")
    _replace_status_check(OLD)
