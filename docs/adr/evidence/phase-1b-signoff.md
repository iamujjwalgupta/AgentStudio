# Phase 1b: decision and sign-off package

Date: 2026-12-10. Status: **for Tech Architect and management sign-off. Phase 1b is not
started, and nothing here is implemented.**

Companion to [phase-1b-plan.md](phase-1b-plan.md) (the stages, migrations and order). This
package holds what must be agreed before stage 1:
- §1, a summary for architects and management;
- §2, the nine decisions, with Decision 6 in detail in §3;
- §4, a migration risk review;
- §5, a readiness score and the remaining blockers;
- §6, the sign-off sheet.

---

## 1. Executive summary

### Objective

Make every action an agent takes **safe to recover**, on both execution engines, before any
agent moves to the new ADK runtime. In practice:
1. **No action runs twice without anyone knowing.** That covers an email, a ledger update, a
   file or a result. Every side-effecting action is recorded before and after it runs.
2. **When the platform cannot tell whether an action happened, a person is asked**
   ("Did this happen?"), with a hint on where to check. The run waits for the answer, and the
   answer is audited.
3. **Crashed runs recover automatically,** and any run can be cancelled.
4. **The same guarantees on both runtimes,** proven by crash tests in CI.

### Why now

- Today a crashed run simply stops: it stays "running" until someone notices, and its work is
  lost.
- ADK, by design, re-runs a confirmed action when it resumes.
- Both problems must be solved before Phase 2 can put any agent on ADK for users. That is one
  of the go-live gates already agreed.

### Expected benefits

| Benefit | For whom |
|---|---|
| No silent duplicate emails, posts, ledger changes or deliverables after a failure | Finance users, their counterparties, auditors |
| Stuck runs recover by themselves, and people can cancel a run | Users and support |
| Every uncertain outcome is visible, answered by a named person, and audited | Risk, compliance, audit |
| Runs execute on a queue with per-workspace limits. An approval returns at once instead of holding the request open (a finding of the earlier security review) | Operations, scale |
| Unblocks Phase 2 (ungated agents on ADK) and Phase 3 (gated agents) | The programme |

### Effort and cost

| | |
|---|---|
| **Effort** | About 40–52 engineer-days, including 5–7 frontend days |
| **Duration** | About 5 weeks with two backend engineers and one frontend engineer |
| **Model spend** | None. All tests replay recordings, at zero cost. |
| **Reviewer time** | About 1 day for the Tech Architect; 1 hour for product (outcome-check screen) |

### Main risks

| Risk | Mitigation |
|---|---|
| Phase 1b changes the existing engine, which runs every agent today | Full test suite, the strict replay gate, and a replay of the Phase 0 lighthouse cases before each engine change merges |
| Automatic recovery switched on before the safety net is complete | Recovery is built last, and runs only under an opt-in setting enabled after the safety net and the screen are done |
| The legacy Next.js app shows outcome checks as ordinary approvals | One engine per database, enforced at migration time (§3) |
| Outcome checks pile up unanswered | Notifications and reminders, a badge in the inbox, and Cancel for stuck runs |
| The outcome-check screen's product review comes late | The screen is built against the API contract from week 1; the review is booked for week 3 |

### Go / no-go

**Go for stage 1 when all of these hold:**
1. The Tech Architect has signed off the ADR-005 and ADR-006 amendments and the nine
   decisions (§2).
2. The tool inventory (R3) and the spike-code triage (R12) are reviewed.
3. Two backend engineers and one frontend engineer are confirmed for about five weeks.
4. Decision 6's database rule is agreed. It is enforced by stage 1's migrations.

**No-go, or stop and review, during the phase if:**
- the full suite or the strict replay gate regresses after the engine changes (stage 3);
- the crash tests show a second effect for any tool;
- an outcome check can be raised where nobody can answer it;
- the outcome-check screen fails product review.

**Phase 1b is done when** all eight exit criteria in the plan (§8) hold:
- every side-effecting action goes through the log on both runtimes;
- the crash matrix is green in CI;
- outcome checks work end to end, with the screen signed off;
- recovery and Cancel are tested;
- the AP duplicate suite replays in CI;
- the migrations round-trip;
- the spike tables are gone;
- **ADK is still off for users.**

---

## 2. The nine decisions

**Decision 2 is agreed** (programme, 2026-12-10). The other eight await the Tech Architect.

### Decision 1: the corrections to the tool classes in ADR-006

| | |
|---|---|
| **Recommended** | Accept them: `write_file` is C-int (deduplicated against the platform's own row once it carries the action key), not A; `present_result`, `invoke_agent` and `query_files` are added to the table. |
| **Rationale** | Read from the code: each `write_file` call adds a new file and a `documents` row, and each `present_result` adds a `deliverables` row. A retry duplicates them. The classes are already in code (`classes.py`) and locked to the inventory by a test. |
| **Risks** | A class that is wrong lets a duplicate through. The crash matrix per tool catches it. |
| **Fallback** | Treat the disputed tool as class D, which is safe but asks a person. Revisit with evidence. |

### Decision 2: fail closed until outcome checks are on **(agreed)**

| | |
|---|---|
| **Agreed** | Until outcome checks are enabled, an action that crashed and cannot safely be retried (class D) **fails the run**. The message names the action and where to check it. The action is never re-run automatically. |
| **Rationale** | It is never worse than today, where a crashed run is stranded. It lets the action log land before the screen exists. |
| **Risks** | A run fails that a person could have rescued, which is rare before automatic recovery exists (stage 7). The message tells the user what to check. |
| **Fallback** | None needed. Outcome checks replace this behaviour once `OUTCOME_CHECKS_ENABLED` is turned on after the screen passes review. |

### Decision 3: `http_request` keys are off by default

| | |
|---|---|
| **Recommended** | A per-connection setting, "This API honours Idempotency-Key", **default off**. When it is on, the action key is sent and a retry is safe. When it is off, the call is class D. |
| **Rationale** | Sending the header to an API that ignores it gives false safety. Only the connection's owner knows the target's behaviour. |
| **Risks** | Owners leave it off, so more outcome checks are raised. That is acceptable, because it is safe. |
| **Fallback** | Per-API defaults for well-known services, added later. |

### Decision 4: the existing engine saves its state before a logged call

| | |
|---|---|
| **Recommended** | Yes: one extra state write after a model reply that contains a logged call, before running it. |
| **Rationale** | Without it, the model's call ids are lost on a mid-turn crash, so the action key does not survive (plan F2). The cost is about one write per such turn. |
| **Risks** | It changes the existing engine. Covered by the full suite and the strict replay; the model's requests do not change. |
| **Fallback** | None that keeps the guarantee. Without the save, the existing engine's ungated actions could not be recovered safely. |

### Decision 5: the outcome-check screen (UX D1–D5)

| | |
|---|---|
| **Recommended** | As in the UX draft: |
| | D1: offer "Stop the run instead" (needs Cancel, stage 7; until then it fails the run with a note). |
| | D2: a hint is mandatory for class D. Already enforced by a test. |
| | D3: reminders after 4 hours, then daily. |
| | D4: a typed note on "No" for high-risk tools. |
| | D5: one inbox, with the checks badged and sorted first. |
| **Rationale** | One place to act. Guessing is discouraged. A rerun of a high-risk action leaves a written reason. |
| **Risks** | Reminder fatigue. The intervals can be configured. |
| **Fallback** | A separate "Checks" tab, if users miss them in the inbox. |

### Decision 6: the legacy Next.js app and outcome checks

| | |
|---|---|
| **Recommended** | **One engine per database, enforced at migration time,** plus a database guard. Details in §3. |
| **Rationale** | It needs no new Next.js work, it holds even for an old Next.js deployment, and it removes the whole class of cross-engine problems, not just this one. |
| **Risks** | It blocks running both apps on one database once that database is on Phase 1b's schema. That is deliberate. |
| **Fallback** | A minimal Next.js patch (§3.4), only if both apps must share an upgraded database before Next.js retires. |

### Decision 7: where the action-log module lives

| | |
|---|---|
| **Recommended** | `app/engine/actions.py`, as in the spike-code triage. |
| **Rationale** | It runs beside the engine and calls the tools, and both runtimes already import from `app/engine/`. |
| **Risks** | None material. |
| **Fallback** | `app/tools/action_log.py`; only the imports change. |

### Decision 8: how much of ADR-005 lands in Phase 1b

| | |
|---|---|
| **Recommended** | The full scope: the interface; the `inline` backend as default; the `postgres` queue and worker; the recovery sweeper; Cancel. |
| **Rationale** | Without the sweeper, crashed runs are never recovered, and the log's recovery is never exercised for real. The go-live gates assume recovery and Cancel exist. |
| **Risks** | It is the largest stage (8–10 days) and touches every entry point. `inline` stays the default, and sources move one at a time. |
| **Fallback** | If time runs short, the queue and worker slip to early Phase 2. **The interface, Cancel and the sweeper do not slip.** The sweeper can run in-process under `inline`. |

### Decision 9: the open questions in ADR-006

| | |
|---|---|
| **Recommended** | (a) "It did not happen" re-runs once at once, under the same key; for high-risk tools the typed note (D4) is the safeguard, with no second approver. (b) Compensation for cancelled runs (undoing *done* actions) is designed later, not in Phase 1b. |
| **Rationale** | (a) A second approver for a factual answer adds delay without adding control: the original action was already approved. (b) Compensation is per-target design work with no lighthouse need yet. |
| **Risks** | (a) A wrong "No" causes a duplicate. The typed note and the audit make it attributable. (b) Users may expect Cancel to undo. The run page states that it does not. |
| **Fallback** | (a) Require a second confirmation for `sql_execute` only, if Finance asks. (b) Compensating actions as a Phase 3 item. |

---

## 3. Decision 6 in detail: the legacy Next.js app

### 3.1 What actually happens today, read from its code

| Where | Behaviour | With an outcome check present |
|---|---|---|
| Inbox list (`src/app/api/approvals/route.ts`) | Lists every `pending` row of `approvals` for the workspace | **Shows the check as an ordinary approval, with Approve and Reject.** |
| Decision route (`src/app/api/approvals/[id]/route.ts`) | Accepts `approved` or `rejected`, applies four-eyes, records the decision, then calls `resumeAfterApprovals` | **Records a factual answer as an authorisation,** with the wrong rules (four-eyes, no typed note) and the wrong audit wording. |
| Resume (`src/lib/orchestrator.ts`, `resumeAfterApprovals`) | Moves the run out of `awaiting_approval`, then **runs every approved row's payload** | **It does nothing,** because the run's status is `awaiting_outcome_check`, not `awaiting_approval`, so its claim matches no row. The new status already stops the worst case: the legacy engine re-running the action. |
| Run pages and stream | Show the run's status and its approvals | An unknown status is shown raw or not at all. |

**Net effect if both apps share an upgraded database:**
- No duplicate execution.
- But a person can answer a factual question with "Approve" in the wrong app, under the wrong
  rules.
- The run stays waiting, because the Python engine is never told to resume.

This is one case of a wider, pre-existing hazard. Two engines deciding and resuming each
other's runs on one database is unsafe in general: today a Python-started run awaiting approval
can be resumed by the legacy TypeScript engine.

### 3.2 Where the two apps run today

- **GCP:** only the Next.js app is deployed, on its own database. Its deploy applies
  `db/schema.sql`. No Alembic migration has ever run there.
- **Local:** the Python backend shares `agent_studio` with Next.js (shared sign-in), but
  Alembic is never run on it. Migrations run only on `agent_studio_v2`, which Next.js does not
  use.
- **So today no database is both served by Next.js and on Phase 1b's schema.** The
  recommendation keeps it that way by rule, not by habit.

### 3.3 Recommended approach

**1. One engine per database, enforced by the migrations.**
- Migration 0007 refuses to run unless the database carries an explicit marker: a one-row
  table, `platform_engine` = `python`.
- The marker is written by a deliberate, documented step when a database is handed to the
  Python engine. It is never written on a database Next.js serves.
- A Next.js database therefore cannot reach Phase 1b's schema by accident, so outcome checks
  cannot exist where the legacy app runs.
- The test databases (`agent_studio_v2`, CI) get the marker in their setup.

**2. A database guard on outcome-check rows (defence in depth).**
- A trigger on `approvals` refuses any change to a row with `kind = 'outcome_check'` unless
  the transaction has set `agent_studio.writer = 'python'`.
- The Python outcome-check route sets it with `set_config(…, true)`, which is local to the
  transaction.
- Any other writer is refused by the database: a legacy app, a script, or a future client.
  Nothing is recorded.

**3. No change to the Next.js app.** This is consistent with the rule that new work happens in
the Python and React stack. Next.js keeps working unchanged on its own databases until it
retires.

**Why this rather than patching Next.js:**

| Option | Protects an old Next.js deploy? | New Next.js work | Covers the wider cross-engine hazard? |
|---|---|---|---|
| **A. One engine per database plus the trigger (recommended)** | Yes. The database enforces it. | None | Yes |
| B. Patch Next.js to filter `kind = 'action'` and refuse outcome checks | Only once deployed. GCP's schema job would also need the column, or the patched queries fail there. | About 1 day, plus a GCP deploy | No |
| C. A separate `outcome_checks` table | Yes | None | No. It also departs from ADR-006 amendment 2, and loses the shared inbox, notifications and roles. |

### 3.4 Fallback

**Only if** both apps must share a Phase 1b database before Next.js retires, patch Next.js
(option B):
- filter `kind = 'action'` in its three approval reads;
- refuse outcome checks in its decision route;
- show unknown run statuses as "Waiting".

Keep the trigger, write the marker, and record the exception.

### 3.5 Cost in Phase 1b

About half a day in stage 1: the marker check in 0007, the trigger in 0008, and their tests.

---

## 4. Migration review (0007–0011)

### 4.1 Summary

| Migration | Risk | Rollback | Why |
|---|---|---|---|
| 0007 `action_log` | Low (plus the marker check, §3) | **Easy:** drop the table | New table; only new code writes it. The risk is in the `agent_studio_v2` adoption of the spike's table, which is rehearsed. |
| 0008 `approvals.kind` plus the trigger | Medium | Medium: drop the trigger and the column, after confirming no outcome check is pending | Adds a guard to a table the live approval flow writes. A wrong trigger condition would block real approvals. |
| **0009 run statuses plus `cancel_requested_at`** | **Highest** | **Hardest:** the downgrade must refuse while any run uses a new status | Replaces the check constraint on `runs`, the busiest table. Every reader of `runs.status` must cope with two new values. |
| 0010 action keys | Low to medium | Easy: drop the columns and indexes (the keys are lost; recovery falls back to class D) | Nullable columns. The unique partial indexes must behave under concurrent inserts. |
| 0011 `run_jobs` | Low as a migration; medium in use | **Easiest:** inert under `EXECUTION_BACKEND=inline`; drop the table | Nothing writes it unless the `postgres` backend is chosen. The risk is in the worker code, not the schema. |

**Highest-risk migration: 0009.**
- **Rewriting a constraint on `runs`:**
  - it is added `NOT VALID`, then validated, to keep the exclusive lock brief;
  - otherwise it is a full scan under lock.
- **Readers of the status:**
  - Python: 16 references in 8 files that compare `runs.status`, for example limits, chats,
    the public API, run lists and child runs;
  - React: 22 references;
  - Next.js: 18 files.
  - Any of them that treats "not running and not awaiting approval" as "finished" will misreport
    a waiting or cancelled run.
- **An asymmetric rollback:** once a run is `awaiting_outcome_check` or `cancelled`, the old
  constraint cannot be restored without deciding what those runs become.

**Easiest rollback: 0011,** then 0007. Both are new tables that nothing existing depends on.
0011 is inert under the default backend.

### 4.2 Areas needing additional testing

| Area | Test to add | Migration |
|---|---|---|
| **Status completeness** | Audit every `runs.status` comparison (the 16 Python references above): a test that runs each list, count, limit and API path with runs in `awaiting_outcome_check` and `cancelled`, and checks they are reported as waiting or ended, never as running or failed | 0009 |
| Constraint under load | Validate while runs are being written, on a copy of `agent_studio_v2` with its rows | 0009 |
| Downgrade refusal | The downgrade raises a clear error when a run uses a new status, and succeeds once none does | 0009 |
| **Old code on the new schema** | Run the current release's test suite against the migrated schema, so that a deploy where the schema lands before the code is safe | 0007–0011 |
| Trigger correctness | Approvals of `kind = 'action'` are never affected. Outcome checks: refused without the writer setting, accepted with it, and the setting does not leak beyond its transaction (connection pooling) | 0008 |
| Marker check | 0007 refuses without `platform_engine`, and passes on the test databases and in CI | 0007 |
| Key races | Two concurrent recoveries of one action: exactly one row wins, through `insert … on conflict`, never check-then-insert | 0010 |
| Adoption rehearsal | On a copy of `agent_studio_v2`: rename the spike's `action_log`, apply 0007, copy the rows, mark the spike's outcome rows with `kind`, and check counts | 0007, 0008 |
| Cascades and retention | Deleting a run deletes its log rows and jobs; deleting a workspace deletes everything | 0007, 0011 |
| Queue index | Two workers never claim one run: the one-live-job unique index under contention | 0011 |

---

## 5. Readiness for Phase 1b

### 5.1 Score: 62%

The score measures readiness to start stage 1.

| Area | Weight | Score | Basis |
|---|---|---|---|
| Plans and analysis | 25 | 25 | The plan, action-log plan, tool inventory (test-locked), outcome-check UX draft, governance location, this package |
| Technical foundation from Phase 1a | 20 | 19 | CI green on every job, the replay gate, migrations to 0006, tool classes in code. Missing: `evals` marked required. |
| Architecture decisions and sign-off | 25 | 6 | Decision 2 agreed. The package is ready. Eight decisions and the ADR-005/006 amendments await review. |
| Reviews of the inputs (inventory R3, spike-code triage R12) | 10 | 3 | Both written; neither reviewed |
| Product decisions (UX D1–D5) | 5 | 1 | Recommendations exist; no answers yet |
| Delivery readiness (people, environments) | 15 | 8 | Test databases and CI are ready. Not confirmed: staffing; a test environment for the worker (needed in week 4); the database rule (Decision 6). |
| **Total** | **100** | **62** | |

**After the Tech Architect's sign-off and the two reviews,** the score rises to about 90%.
The rest is staffing and the worker test environment, which are needed by week 4, not day 1.

### 5.2 Remaining blockers, in priority order

| # | Blocker | Owner | Blocks | Effort |
|---|---|---|---|---|
| 1 | **Tech Architect sign-off:** ADR-005 and ADR-006 amendments (R1), plus Decisions 1, 3, 4, 7, 8 and 9 | Tech Architect | Stage 1 | About 1 day of review |
| 2 | **Decision 6: the one-engine-per-database rule.** Stage 1's migrations enforce it. | Tech Architect, with the programme owner | Stage 1 | Part of 1 |
| 3 | **Tool inventory review (R3)** and **spike-code triage review (R12)** | Tech Architect and an engineer | Stage 2 (the module is built from both) | About 1 day |
| 4 | **Staffing confirmed:** two backend engineers and one frontend engineer, about 5 weeks | Programme owner | The calendar | Admin |
| 5 | **Outcome-check UX decisions (Decision 5, R2)** | Product and the Finance owner | Stages 5 and 6 (week 3); not stage 1 | 1 hour |
| 6 | **A test environment for the worker** (`EXECUTION_BACKEND=postgres`) | Engineering, platform | Stage 7 (week 4) | About 1 day |
| 7 | `evals` marked required in branch protection | Repository admin | Nothing in 1b; closes Phase 1a criterion 7 formally | Minutes |

**Not blockers for Phase 1b**, but still gates before any user-facing ADK agent:
- the budget and the Anthropic key (R4);
- Claude validation (R5);
- the full equivalence run (R6).

---

## 6. Sign-off sheet

| Item | Decision | Name | Date |
|---|---|---|---|
| Phase 1b plan (stages, order, effort) | Approve / Change / Reject | | |
| ADR-005 amendments 1–4 | | | |
| ADR-006 amendments 1–4 and the class corrections (Decision 1) | | | |
| Decision 2: fail closed until outcome checks are on | **Agreed** | Programme | 2026-12-10 |
| Decisions 3, 4, 7, 8, 9 | | | |
| Decision 5: outcome-check UX D1–D5 | | Product | |
| Decision 6: one engine per database, plus the trigger | | | |
| Tool inventory (R3) and spike-code triage (R12) | | | |
| Staffing for about 5 weeks | | Programme owner | |
| **Go for stage 1** | Go / No-go | | |
