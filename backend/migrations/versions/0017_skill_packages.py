"""Skills as packages with versions (Workstream E, app/domain/skill_package.py).

skill_versions: every release of a skill, never changed after. The row in `skills` stays what
agents use: the latest release. Saving a skill writes both, so agents get an edit on their next
run as before, and what they had before can be seen and brought back.

skill_blobs: the content of packages' files, once per workspace however many versions hold it.

skills.version: the release the row is. 0 for a row written by the Next.js app, which has no
versions; the next change here records it first.

Every skill there is becomes version 1, word for word. Additive: nothing in `skills` changes.

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-23
"""

from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("alter table skills add column if not exists version integer not null default 0")
    op.execute(
        """create table if not exists skill_versions (
             id uuid primary key default gen_random_uuid(),
             org_id uuid not null references orgs(id) on delete cascade,
             skill_id uuid not null references skills(id) on delete cascade,
             version integer not null check (version > 0),
             name text not null,
             label text not null,
             description text not null default '',
             instructions text not null,
             extra jsonb not null default '{}'::jsonb,
             files jsonb not null default '[]'::jsonb,
             note text not null default '',
             created_by uuid references users(id) on delete set null,
             created_at timestamptz not null default now(),
             unique (skill_id, version))"""
    )
    op.execute(
        """create table if not exists skill_blobs (
             org_id uuid not null references orgs(id) on delete cascade,
             sha256 text not null,
             content bytea not null,
             created_at timestamptz not null default now(),
             primary key (org_id, sha256))"""
    )
    op.execute(
        """insert into skill_versions (org_id, skill_id, version, name, label, description, instructions,
                                       created_by, created_at)
           select org_id, id, 1, name, label, description, instructions, created_by, updated_at
             from skills where version = 0
           on conflict (skill_id, version) do nothing"""
    )
    op.execute(
        """update skills s set version = 1
            where version = 0 and exists (select 1 from skill_versions v where v.skill_id = s.id and v.version = 1)"""
    )


def downgrade() -> None:
    op.execute("drop table if exists skill_versions")
    op.execute("drop table if exists skill_blobs")
    op.execute("alter table skills drop column if exists version")
