"""The action log (ADR-006 §2.2): one row per side-effecting tool call, keyed by the run and
the call, written before the call runs and again when it ends. A call that is retried is
recognised by its key, so it runs at most once (Phase 1b, app/engine/actions.py).

The columns are those of the Phase 0 spike's table, which this adopts unchanged where it
already exists (the Phase 0 test workspace in agent_studio_v2). Nothing reads it until the
engines call app/engine/actions.py.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-10
"""

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """create table if not exists action_log (
             id uuid primary key default gen_random_uuid(),
             run_id uuid not null references runs(id) on delete cascade,
             org_id uuid not null references orgs(id) on delete cascade,
             tool text not null,
             tool_call_id text not null,
             idempotency_key text not null unique,
             state text not null check (state in ('intended','done','failed','uncertain',
                                                  'confirmed_done','confirmed_not_done')),
             request_digest text not null,
             result_ref jsonb,
             error text,
             created_at timestamptz not null default now(),
             updated_at timestamptz not null default now())"""
    )
    # An adopted table must be the one this would have built: refuse anything else.
    op.execute(
        """do $$
           declare n int;
           begin
             select count(*) into n from information_schema.columns
              where table_schema = current_schema() and table_name = 'action_log'
                and column_name in ('id','run_id','org_id','tool','tool_call_id','idempotency_key','state',
                                    'request_digest','result_ref','error','created_at','updated_at');
             if n <> 12 or (select count(*) from information_schema.columns
                             where table_schema = current_schema() and table_name = 'action_log') <> 12 then
               raise exception 'action_log exists with other columns than ADR-006 2.2: adopt it by hand';
             end if;
           end $$"""
    )
    op.execute("create index if not exists action_log_run on action_log (run_id)")
    # Recovery looks for calls that started and never finished.
    op.execute(
        "create index if not exists action_log_open on action_log (state) where state in ('intended','uncertain')"
    )


def downgrade() -> None:
    op.execute("drop table if exists action_log")
