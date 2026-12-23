"""Evaluations of any agent (Workstream C, app/evals/).

eval_cases: what an agent is asked, and the checks its answer must pass. Written by people in
the Evals tab, or taken from a past run (source_run_id).

eval_batches: one press of Run: a set of cases, on one or two variants of the agent (a version
or the draft, on Classic or ADK), recorded or live, with the most it may spend.

eval_results: one case on one variant in a batch, with every check's outcome in plain words.

eval_recordings: the model's replies and the data read during a case's last complete live run,
per case and agent spec, so the case can be run again at no cost with nothing contacted. The
data is `json`, not `jsonb`: the order of a reply's keys is part of what is replayed.

runs.eval_result_id: the evaluation a run belongs to (a delegated or team run too). Such a run
is left out of the run lists and counts, is never carried on by recovery, and only the
evaluation that started it can advance it (app/engine/orchestrator.py).

Additive: no existing row changes, and nothing reads these in the Next.js app.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-23
"""

from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """create table if not exists eval_cases (
             id uuid primary key default gen_random_uuid(),
             org_id uuid not null references orgs(id) on delete cascade,
             agent_id uuid not null references agents(id) on delete cascade,
             name text not null,
             message text not null default '',
             inputs jsonb not null default '{}'::jsonb,
             on_approval text not null default 'approve' check (on_approval in ('approve', 'reject')),
             approval_note text not null default '',
             answers jsonb not null default '{}'::jsonb,
             checks jsonb not null default '[]'::jsonb,
             enabled boolean not null default true,
             source_run_id uuid references runs(id) on delete set null,
             created_by uuid references users(id) on delete set null,
             created_at timestamptz not null default now(),
             updated_at timestamptz not null default now())"""
    )
    op.execute("create index if not exists idx_eval_cases_agent on eval_cases (agent_id, created_at)")
    op.execute(
        """create table if not exists eval_batches (
             id uuid primary key default gen_random_uuid(),
             org_id uuid not null references orgs(id) on delete cascade,
             agent_id uuid not null references agents(id) on delete cascade,
             mode text not null check (mode in ('recorded', 'live')),
             status text not null default 'running'
               check (status in ('running', 'passed', 'failed', 'stopped', 'cancelled', 'interrupted')),
             variants jsonb not null,
             max_usd numeric not null default 0,
             spent_usd numeric not null default 0,
             error text,
             started_by uuid references users(id) on delete set null,
             started_at timestamptz not null default now(),
             ended_at timestamptz,
             heartbeat_at timestamptz not null default now(),
             cancel_requested_at timestamptz)"""
    )
    op.execute("create index if not exists idx_eval_batches_agent on eval_batches (agent_id, started_at desc)")
    # One evaluation of an agent at a time, held by the database: two presses cannot both start.
    op.execute(
        "create unique index if not exists idx_eval_batches_running on eval_batches (agent_id) where status = 'running'"
    )
    op.execute(
        """create table if not exists eval_results (
             id uuid primary key default gen_random_uuid(),
             batch_id uuid not null references eval_batches(id) on delete cascade,
             case_id uuid references eval_cases(id) on delete set null,
             case_name text not null,
             case_data jsonb not null,
             variant text not null,
             position integer not null default 0,
             status text not null default 'pending'
               check (status in ('pending', 'running', 'passed', 'failed', 'error', 'outdated', 'skipped',
                                 'cancelled')),
             run_id uuid references runs(id) on delete set null,
             checks jsonb not null default '[]'::jsonb,
             reason text,
             spent_usd numeric not null default 0,
             run_cost_usd numeric not null default 0,
             tokens bigint not null default 0,
             steps integer not null default 0,
             started_at timestamptz,
             ended_at timestamptz)"""
    )
    op.execute("create index if not exists idx_eval_results_batch on eval_results (batch_id, position)")
    op.execute("create index if not exists idx_eval_results_case on eval_results (case_id)")
    op.execute(
        """create table if not exists eval_recordings (
             id uuid primary key default gen_random_uuid(),
             case_id uuid not null references eval_cases(id) on delete cascade,
             spec_hash text not null,
             case_hash text not null,
             data json not null,
             created_at timestamptz not null default now(),
             unique (case_id, spec_hash))"""
    )
    op.execute(
        "alter table runs add column if not exists eval_result_id uuid references eval_results(id) on delete cascade"
    )
    op.execute("create index if not exists idx_runs_eval on runs (eval_result_id) where eval_result_id is not null")


def downgrade() -> None:
    op.execute("drop index if exists idx_runs_eval")
    op.execute("alter table runs drop column if exists eval_result_id")
    for table in ("eval_recordings", "eval_results", "eval_batches", "eval_cases"):
        op.execute(f"drop table if exists {table}")
