"""Observability (Workstream I): what a workspace is told needs attention.

alert_rules: a workspace's own rules (app/domain/alert_rules.py); the defaults without a row.
health_alerts: each thing found (app/repositories/operations.py findings), from when it was found
until it is no longer so; one open row for each, whoever finds it.

And an index for reading a run's approvals, which every run page and the figures do.

Additive. The figures themselves are read from the records there already are.

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-23
"""

from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """create table if not exists alert_rules (
             org_id uuid primary key references orgs(id) on delete cascade,
             rules jsonb not null default '{}'::jsonb,
             updated_by uuid references users(id) on delete set null,
             updated_at timestamptz not null default now())"""
    )
    op.execute(
        """create table if not exists health_alerts (
             id uuid primary key default gen_random_uuid(),
             org_id uuid not null references orgs(id) on delete cascade,
             kind text not null,
             target text not null,
             agent_id uuid references agents(id) on delete cascade,
             run_id uuid references runs(id) on delete cascade,
             detail text not null default '',
             found_at timestamptz not null default now(),
             notified_at timestamptz,
             resolved_at timestamptz,
             acknowledged_at timestamptz,
             acknowledged_by uuid references users(id) on delete set null,
             acknowledged_by_name text)"""
    )
    op.execute(
        """create unique index if not exists health_alerts_open on health_alerts (org_id, kind, target)
            where resolved_at is null"""
    )
    op.execute("create index if not exists idx_health_alerts_org on health_alerts (org_id, found_at desc)")
    op.execute("create index if not exists idx_approvals_run on approvals (run_id)")


def downgrade() -> None:
    op.execute("drop index if exists idx_approvals_run")
    op.execute("drop table if exists health_alerts")
    op.execute("drop table if exists alert_rules")
