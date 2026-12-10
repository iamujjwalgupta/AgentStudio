"""Which worker holds a run (Phase 1b stage 7, app/engine/orchestrator.py).

runs.lease_owner: a token written by every claim of a run (a worker starting it, a decision
carrying it on, recovery taking it over). The worker checks it before each model call, before
each logged action and when it saves the run's state, and its heartbeat checks it too: a worker
that stalled past its lease (a paused instance, a long blocking call) and lost the run to
another stops, instead of carrying on beside it.

Null on every existing run and on every run the legacy Next.js app works on; nothing reads it
there.

action_log.attempted_as: the idempotency class a call's first attempt ran under. A call can be
repeatable or not depending on its connection's settings (app/tools/call_class.py); should an
admin change them while a call's outcome is unknown, its repeat is never treated as safer than
its first attempt was (an attempt made without a marker cannot be found by looking for one).

No defaults: no table rewrite.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-10
"""

from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("alter table runs add column if not exists lease_owner uuid")
    op.execute("alter table action_log add column if not exists attempted_as text")


def downgrade() -> None:
    op.execute("alter table action_log drop column if exists attempted_as")
    op.execute("alter table runs drop column if exists lease_owner")
