"""Approvals of a second kind: the outcome check, "Did this happen?" (ADR-006 §2.4,
amendment 2). Every existing and every ordinary approval is kind 'action'.

Decision 6: the legacy Next.js app reads and writes this table on a shared database. It
would show an outcome check as an approval and record Approve or Reject as the answer. A
trigger refuses any insert or update that makes or touches an outcome check, unless the
transaction says it is the Python app (set_config('agent_studio.writer', 'python', true),
local to the transaction). Ordinary approvals are not affected, and deletes are not guarded
(runs and workspaces still cascade).

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-10
"""

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # A constant default: no table rewrite (PostgreSQL 11 and later).
    op.execute("alter table approvals add column if not exists kind text not null default 'action'")
    op.execute("alter table approvals drop constraint if exists approvals_kind_check")
    op.execute("alter table approvals add constraint approvals_kind_check check (kind in ('action','outcome_check'))")
    op.execute(
        """create or replace function approvals_outcome_check_guard() returns trigger
           language plpgsql as $$
           begin
             if (new.kind = 'outcome_check' or (tg_op = 'UPDATE' and old.kind = 'outcome_check'))
                and coalesce(current_setting('agent_studio.writer', true), '') <> 'python' then
               raise exception 'Outcome checks can only be created and answered in the Agent Studio app '
                               'that raised them.'
                 using errcode = 'insufficient_privilege';
             end if;
             return new;
           end $$"""
    )
    op.execute("drop trigger if exists approvals_outcome_check_guard on approvals")
    op.execute(
        """create trigger approvals_outcome_check_guard before insert or update on approvals
           for each row execute function approvals_outcome_check_guard()"""
    )


def downgrade() -> None:
    op.execute(
        """do $$ begin
             if exists (select 1 from approvals where kind = 'outcome_check') then
               raise exception 'Outcome checks exist: answer or remove them before downgrading 0008';
             end if;
           end $$"""
    )
    op.execute("drop trigger if exists approvals_outcome_check_guard on approvals")
    op.execute("drop function if exists approvals_outcome_check_guard()")
    op.execute("alter table approvals drop constraint if exists approvals_kind_check")
    op.execute("alter table approvals drop column if exists kind")
