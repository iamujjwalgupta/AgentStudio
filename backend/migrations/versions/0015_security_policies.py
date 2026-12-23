"""What a workspace's admins decided about security (app/domain/security_policy.py): who may
change connections and apps, and what is masked in every run.

One row per workspace that has decided something. A workspace with no row has the defaults, which
for an existing workspace means nothing is masked beyond what each agent's own settings ask for.

Additive: nothing reads this in the Next.js app.

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-23
"""

from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """create table if not exists security_policies (
             org_id uuid primary key references orgs(id) on delete cascade,
             policy jsonb not null default '{}'::jsonb,
             updated_by uuid references users(id) on delete set null,
             updated_at timestamptz not null default now())"""
    )


def downgrade() -> None:
    op.execute("drop table if exists security_policies")
