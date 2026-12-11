# ADR-005: Runtime-agnostic execution interface and a Postgres queue

| | |
|---|---|
| Status | Proposed, amended after Phase 0: accepted by the programme 2026-12-10, Tech Architect sign-off pending |
| Decides | How runs are started, resumed and cancelled, independently of the runtime that executes them; where they execute; how they survive a process restart |
| Depends on | None; ADR-006 runs inside it. ADK resume is validated by Spike 2; the queue by Phase 1's kill tests |

## 1. Context

Today:
- **Starting a run:**
  - `start_run` inserts the run and either awaits `advance()` (public API with
    `wait_for_completion`) or hands it to `dispatch()`;
  - `dispatch()` creates an in-process `asyncio` task (`app/engine/orchestrator.py:283`).
  - Team runs (`swarm.py`) and child runs (`invoke_agent`) start the same way.
- **The scheduler** (`app/engine/scheduler.py`) calls `start_run` in-process.
- **Deciding an approval:** `POST /api/approvals/{id}` awaits `resume_after_approvals` inside
  the request (`app/api/approvals.py:123`). The decision's HTTP request stays open until the
  resumed run pauses or finishes.
- **A run holds a lease** (`runs.locked_at`, 5 minutes, renewed by a heartbeat). An expired
  lease lets another worker claim the run, but **nothing claims it**: a run whose process died
  stays `running` and is flagged "stuck" after 30 minutes.
- **There is no cancellation.**

The ADK runtime (ADR-002) must plug into the same lifecycle, and resume through ADK's session
rather than through `advance()`.

## 2. Decision (recommended)

### 2.1 Two layers

```
             Control plane (API routes, scheduler, approvals, child runs, sweeper)
                                   │  start / resume / cancel
                                   ▼
                    ┌──────────── Executor ────────────┐   where and when a run executes
                    │  inline backend   postgres backend│
                    └───────────────┬──────────────────┘
                                    │  execute / resume   (in the claiming process)
                     ┌──────────────┴──────────────┐
                     ▼                             ▼
             ClassicRuntime                   AdkRuntime              what executes it
     (today's advance / resume_after_       (app/adk, ADR-002)
      approvals, unchanged inside)
```

```python
class Runtime(Protocol):
    name: str                                    # "classic" | "adk"
    async def execute(self, run: RunRef, ctx: ExecContext) -> Outcome: ...
    async def resume(self, run: RunRef, resume: Resume, ctx: ExecContext) -> Outcome: ...

class Executor(Protocol):
    async def start(self, run_id: str, *, wait: bool = False) -> None: ...
    async def resume(self, run_id: str, resume: Resume, *, wait: bool = False) -> None: ...
    async def cancel(self, run_id: str, by: Actor) -> None: ...
```

- **`Outcome`** is one of: `completed`, `failed`, `awaiting_approval`, `awaiting_outcome_check`
  (ADR-006), `cancelled`, or `yielded` (lease handed back for a long run).
- **`Resume`** carries why the run continues: approval decisions, an outcome-check answer, a
  follow-up message, or crash recovery.
- **The runtime is chosen from the run's spec** (`runtime`, absent = `classic`) when the run
  is created, and stored on the run. Every later resume uses the same runtime.
- **`ClassicRuntime`** is a thin wrapper: `execute` calls `advance`, and `resume` calls
  `resume_after_approvals`. Its insides do not change in Phase 1.

### 2.2 Backends

| Backend | Behaviour | Default |
|---|---|---|
| `inline` | Exactly today's semantics: `start` dispatches an in-process task (or awaits it when `wait=True`); `resume` from the approval route awaits as today | **Yes** |
| `postgres` | `start` / `resume` / `cancel` insert a job; workers claim and execute; `wait=True` polls the run's status until it leaves `running`, or until a timeout | Opt-in per environment (`EXECUTION_BACKEND=postgres`) |
| `cloudtasks` | — | **Deferred** (roadmap §4) |

**One deliberate behaviour change under `postgres`:**
- The approval route returns as soon as the decision is recorded and the resume job is queued,
  instead of holding the request open (a finding of the earlier security review).
- Its answer has the same shape: `resumeError` is `null`. Resume failures are reported on the
  run, as they already are.

### 2.3 The job table

```sql
create table run_jobs (
  id            uuid primary key default gen_random_uuid(),
  run_id        uuid not null references runs(id) on delete cascade,
  org_id        uuid not null references orgs(id) on delete cascade,
  kind          text not null check (kind in ('start','resume','cancel','recover')),
  payload       jsonb not null default '{}',     -- the Resume details
  priority      smallint not null default 100,   -- lower first; interactive < scheduled < recovery
  available_at  timestamptz not null default now(),
  status        text not null default 'queued' check (status in ('queued','claimed','done','failed','dead')),
  attempts      int not null default 0,
  claimed_by    text, claimed_at timestamptz, lease_until timestamptz,
  trace         jsonb,                           -- trace context (ADR-010)
  error         text,
  created_at    timestamptz not null default now()
);
-- At most one live job per run: a run is never executed by two workers at once.
create unique index run_jobs_one_live on run_jobs (run_id) where status in ('queued','claimed');
create index run_jobs_ready on run_jobs (priority, available_at) where status = 'queued';
```

### 2.4 Claiming

**The claim** runs in one transaction:
- select the next ready job with `for update skip locked`;
- skip workspaces already at their **concurrency limit** (`count(claimed) < org limit`, default
  5, configurable);
- set it `claimed` with `lease_until = now() + 5 min`;
- take the run's existing lease (`runs.locked_at`).

**The two leases** move together:
- The worker's heartbeat renews both.
- A job whose lease expires is reclaimable.
- The run lease keeps its current meaning, so classic's own guard (claim only if `locked_at`
  is null or expired) stays correct.

**Waking workers:**
- `pg_notify('run_jobs')` on insert wakes idle workers.
- A 2-second poll is the fallback (`LISTEN` is not guaranteed across poolers).

### 2.5 The worker

- `python -m app.worker`, from the same codebase and image, with `N` concurrent slots
  (default 4).
- **On `SIGTERM`:** stop claiming, give running jobs 30 seconds, then release their leases as
  `yielded`. They are picked up again with their sessions intact.
- **The API process** can also host the worker in development (`WORKER_IN_API=true`), so one
  local process still works.

### 2.6 Recovery sweeper

Every minute, one worker (holding an advisory lock):
- finds runs in `running` whose run lease expired and that have no live job;
- inserts a `recover` job for each.

The runtime's `resume(recover)` continues from the last persisted state:
- **classic:** the saved `state`;
- **ADK:** the session.

It applies ADR-006 to any action left *intended*.

### 2.7 Cancellation

- `cancel` sets `runs.cancel_requested_at` (additive column) and queues a `cancel` job.
- A running runtime checks the flag at each step boundary, before every model and tool call.
- Pending approvals are withdrawn (`rejected` with the note "cancelled").
- The run ends `cancelled` (an additive status value).
- **Actions already *done* are not undone.** The run page says so.

### 2.8 Sources moved onto the executor

| Source | Today | After |
|---|---|---|
| Runs started from the UI, chat, apps | `dispatch` | `executor.start` |
| Public API (`wait=true`) | awaits `advance` | `executor.start(wait=True)` (polls under `postgres`) |
| Scheduler | `start_run` in-process | `executor.start` with scheduled priority |
| Approval decisions | awaits `resume_after_approvals` | `executor.resume` (awaits under `inline`, as today) |
| Team and child runs | in-process | `executor.start` for each child; the parent waits on child completion through its own resume |
| Signed inbound webhooks (new, roadmap) | — | `executor.start` |

## 3. Alternatives considered

| Alternative | For | Against | Verdict |
|---|---|---|---|
| Cloud Tasks only (the migration plan's assumption) | Managed; push-based; retries | No local emulator from Google; adds a second system of record for "what is pending"; production-only dependency on day one | Deferred, with a trigger (roadmap §4); the interface allows it |
| Celery / RQ / Arq with Redis | Mature | A new stateful dependency (Redis) for coordination the database already does; Redis TLS was already a finding | Rejected |
| Temporal | Durable workflows, exactly-once activities | A whole platform to run; large conceptual change; overlaps ADK and the run lifecycle | Rejected for now; revisit if workflows grow complex |
| Keep in-process tasks + a sweeper only | Smallest change | Web and run work still share a process; no fairness or cancellation; restarts still interrupt every run | Rejected (only partly fixes the problem) |
| A queue per runtime | — | Two lifecycles to maintain | Rejected: the point is one interface |

## 4. Consequences

**Positive.**
- Runs survive restarts.
- Web and run work can scale apart.
- Workspaces cannot starve each other.
- Cancellation exists.
- ADK plugs in without touching the lifecycle.
- Production needs only the database it already has.

**Negative.**
- A worker process to run and monitor.
- Polling for `wait=true` callers adds a little latency.
- Two backends must stay equivalent (one contract test suite runs against both).

**Changed behaviour (postgres only):** approval decisions no longer hold the request open.

## 5. Risks and mitigations

| Risk | Mitigation |
|---|---|
| A run executed twice at once | Unique live job per run; run lease; classic's own claim guard; load test of 200 runs |
| Postgres as a queue under load | Partial indexes; batch claims; measured in Phase 1 (target: 20 claims/second, p95 claim latency under 200 ms on the test database); the trigger to adopt Cloud Tasks if missed |
| Long runs holding slots | `yielded` outcome after a time slice; priority for interactive runs |
| Lost wake-ups | Polling fallback |
| Resume ordering (decision vs. resume job) | The decision is committed before the job is inserted, in the same transaction |

## 6. Evidence required for acceptance

- **Spike 2:** the ADK runtime's `resume` works from a new process after an approval (G4).
- **Phase 1 exit (confirms rather than gates acceptance):** kill tests at every step boundary;
  the 200-run load test; cancellation at each point; scheduler comparison with the queue on.

## 7. Tech Architect sign-off questions

1. **Queue:** do you accept a Postgres-backed queue as the target, including production, with
   Cloud Tasks only if its triggers are met?
2. **Approval route:** is it acceptable that, under the queue, deciding an approval returns
   before the run continues? This changes response timing but not the answer.
3. **Fairness:** is a default of 5 concurrent runs per workspace right? Should platform policy
   set it (initiative 11a)?
4. **Cancellation semantics:** actions already done are not undone, and pending approvals are
   withdrawn. Is that the right contract?
5. **Worker deployment (for later):** separate service, or the same service with a different
   entrypoint? It doesn't affect local work; record a preference now.

## Amendments after Phase 0

Accepted by the programme on 2026-12-10, **pending Tech Architect sign-off**. Evidence: `evidence/phase-0-closeout.md` and the spike reports it links.

1. **`resume(run)` dispatches on the run's runtime.** It is called after an approval, after an outcome check, and by recovery.
2. **Recovery:** the sweeper claims an expired lease, then calls the runtime's `resume`. Tested with ADK in Spike 2 at four kill points.
3. **The lease is the single-writer guarantee** that ADK's session store lacks (ADR-002 §2.5).
4. **Cancel** is also the "Stop the run instead" answer to an outcome check, pending decision D1 in `evidence/outcome-check-ux-draft.md`.

## Deviation in Phase 1b (2026-12-11)

**The `Executor` interface (§2.1–2.2), the job table (§2.3) and its separate worker (§2.5) were not built.** Decided by the programme on 2026-12-11.

**Why.** Recovery is already in the app (`backend/app/engine/recovery.py`, Phase 1b stage 6). A lease on the run (`runs.locked_at` + `runs.lease_owner`) gives one writer per run. The app instances share the backlog through `FOR UPDATE SKIP LOCKED` claims. A stopping instance hands its runs back, and each instance carries at most `RECOVERY_MAX_IN_FLIGHT` runs at once. That worker passed the recovery and load tests (`test_recovery*.py`) and the two-process local drill (`backend/drills/run.py`): 32 of 32 crashes recovered, no duplicates and no lock waits. A separate queue would duplicate the leases, claims and hand-back it already has.

**What still applies.** §2.4 claiming and §2.6 recovery, in the in-app form above. §2.7 cancellation is built on `runs.cancel_requested_at`, as written. Runs stop at a step boundary (`orchestrator.request_cancel`, `POST /api/runs/{id}/cancel`), and amendment 4 is built: "stop" at an outcome check ends the run `cancelled`.

**Revisit if** sources other than agent runs (§2.8) need durable dispatch, or one instance's in-flight cap stops covering the backlog.
