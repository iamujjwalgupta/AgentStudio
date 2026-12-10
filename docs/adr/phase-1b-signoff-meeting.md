# Phase 1b sign-off meeting: Tech Architect package

Date: 2026-12-10. **For the Tech Architect.**

**Purpose:** one session that ends in one of three outcomes:
- **Approve:** stage 1 starts the next working day;
- **Approve with conditions:** stage 1 starts; the named items close by their deadlines;
- **Not yet:** the blockers are listed, with owners.

**Phase 1b is not started. Nothing below has been implemented.**

**Background reading** (optional, everything needed is summarised here):
- [phase-1b-review-package.md](phase-1b-review-package.md);
- [evidence/phase-1b-signoff.md](evidence/phase-1b-signoff.md);
- [evidence/phase-1b-plan.md](evidence/phase-1b-plan.md).

---

## 0. Agenda (about 2 hours)

| # | Item | Time | Section |
|---|---|---|---|
| 1 | Context: state, scope, what is not in 1b | 10 min | review package §1–3 |
| 2 | ADR amendments | 20 min | §1.1 |
| 3 | Decision 2 (ratify) and Decision 6 (decide) | 15 min | §1.2 |
| 4 | Migration review, 0007–0011 | 15 min | §1.3 |
| 5 | Tool inventory review (R3) | 15 min | §1.4 |
| 6 | Spike-code triage review (R12) | 10 min | §1.5 |
| 7 | Assumptions that would cause rework | 15 min | §3 |
| 8 | Staffing and calendar | 10 min | §1.6 |
| 9 | Decisions: approve today, or defer with a deadline | 10 min | §2 |
| 10 | Outcome and Day-1 go | 5 min | §6 |

**Invite:**
- the Tech Architect (decides);
- the programme owner (staffing, budget);
- the deploy owner, or their answer in advance (Decision 6, assumption A3);
- the lead engineer.
- Product is optional: its decisions can be deferred to week 3.

---

## 1. The review checklist

Each line is a yes or a no.
- A **no** on a line marked **(blocking)** makes the outcome "Not yet" for that area.
- Other **no**s become conditions with a deadline.

### 1.1 ADR amendments

| ✓ | Check | Evidence |
|---|---|---|
| ☐ | **(blocking)** ADR-006 amendments 1–4: the action log is mandatory on both runtimes, outcome checks are an approval kind, the four kill points, `verify_hint` for class D | ADR-006; Spike 2 |
| ☐ | **(blocking)** ADR-006 class corrections (Decision 1): `write_file` C-int; add `present_result`, `invoke_agent`, `query_files` | tool-inventory §2–3, §5 (test-locked) |
| ☐ | **(blocking)** ADR-005 amendments 1–4: `resume` per runtime, sweeper recovery, the lease as single writer, Cancel | ADR-005; Spike 2 |
| ☐ | **(blocking)** ADR-005 scope in 1b: interface, queue, worker, sweeper, Cancel (Decision 8) | signoff Decision 8 |
| ☐ | ADR-002 amendments, governance in the adapter. Needed by stage 9, week 5. | governance-location.md |
| ☐ | ADR-002 proposed: concurrency classes P/R/X. Phase 2; deferrable. | tool-inventory §6 |
| ☐ | ADR-001, ADR-003, ADR-004 amendments. Already in force from Phase 1a; ratify. | review package §4 |
| ☐ | The proposed changes (review package §4.2) are folded into the ADR files within a week of sign-off | — |

### 1.2 Decision 2 and Decision 6

| ✓ | Check | Evidence |
|---|---|---|
| ☐ | **(blocking)** Decision 2 ratified. The programme agreed it: until outcome checks are on, a crashed class-D action fails the run and is never re-run. | signoff §2 |
| ☐ | **(blocking)** Decision 6, the database part: the trigger in 0008 refuses outcome-check answers from anything but the Python route | signoff §3.3 (1) |
| ☐ | Decision 6, the Next.js guard, with its timing: before the first production deploy that includes 0008. Deferrable until then. | signoff §3.3 (2) |
| ☐ | Decision 6, the setting: `OUTCOME_CHECKS_ENABLED` stays off wherever Next.js serves the database until the guard is live | signoff §3.3 (3) |
| ☐ | **Fact to confirm (deploy owner):** has `deploy/4-deploy-stack.sh` been run on GCP, so that the new stack and Alembic already share the production database? It changes only the guard's timing. | signoff §3.2 |
| ☐ | The run-ownership rule between the two engines is noted as a production blocker, not a 1b one | signoff §3.5 |

### 1.3 Migration review

| ✓ | Check | Evidence |
|---|---|---|
| ☐ | **(blocking)** All five are expand-only. The rollback in a shared database is "revert the code, keep the schema". | plan §4 |
| ☐ | **(blocking)** 0009 (highest risk): the constraint is re-created `NOT VALID` then validated; the downgrade refuses while new statuses are in use; the 16 `runs.status` readers in Python are audited | signoff §4 |
| ☐ | 0008: the trigger cannot affect `kind = 'action'` rows, and its setting is transaction-local, so it is safe under connection pooling | signoff §4.2 |
| ☐ | 0010: lookups use `insert … on conflict`, never check-then-insert | signoff §4.2 |
| ☐ | 0011 lands with stage 7, not stage 1 | plan §4 |
| ☐ | An extra CI job runs the current release's tests against the migrated schema (old code, new schema) | signoff §4.2 |
| ☐ | Production data volume is known well enough to keep 0009 and 0010 in-transaction. Otherwise, index builds `CONCURRENTLY` (assumption A11). | — |

### 1.4 Tool inventory review (R3)

| ✓ | Check | Evidence |
|---|---|---|
| ☐ | **(blocking)** The class of each of the 21 tools, especially the corrections: `write_file`, `present_result`, `invoke_agent` C-int; `query_files` A; `kv_set` and `s3_upload_file` A | tool-inventory §5 |
| ☐ | **(blocking)** Unrated tools (MCP) are D + X by default | `classes.py` `UNRATED` |
| ☐ | `send_email` stays D even with a deterministic `Message-ID` | ADR-006 question 1 |
| ☐ | `http_request` is D unless the connection declares key support (Decision 3; deferrable to week 4) | signoff Decision 3 |
| ☐ | The `verify_hint` wording for the seven class-D tools | tool-inventory §3.4 |
| ☐ | The priorities: convert `write_file`/`present_result`/`invoke_agent` first; highest risk `sql_execute`, `send_email`, `http_request`; Jira/GitHub may wait | plan §3 |
| ☐ | Parallel execution stays Phase 2; sequential only through 1b | tool-inventory §6 |

### 1.5 Spike-code triage review (R12)

| ✓ | Check | Evidence |
|---|---|---|
| ☐ | **(blocking)** `app/adk/actions.py` is rewritten as the shared `app/engine/actions.py` (Decision 7). Kill points become a test-only hook; `spike_effects` stays a test double. | triage §1 |
| ☐ | **(blocking)** `app/adk/tools.py` is rewritten as a thin wrapper over the shared layer (stage 9). Its ungated path goes through the log. | triage §1 |
| ☐ | `app/adk/runtime.py`: wrapped by the ADR-005 interface in 1b (stage 7); rewritten in Phase 2 | triage §1; plan stage 7 |
| ☐ | Harden in Phase 2: `sessions.py`, `project.py`, `compile.py`, `llm.py` | triage §1 |
| ☐ | The tag `phase0-spikes` is created before stage 2 touches spike code. **It was planned but has not been created** (Day-1 item). | triage preamble |
| ☐ | The reuse and archive list in §5 below | §5 |

### 1.6 Staffing assumptions

| ✓ | Check | Note |
|---|---|---|
| ☐ | **(blocking)** Two backend engineers and one frontend engineer, for about 5 weeks | The 40–52 engineer-day estimate and the calendar assume this |
| ☐ | At least one backend engineer knows `orchestrator.advance` and the approval flow | Stage 3 changes the engine that runs every agent today |
| ☐ | A reviewer for engine and migration changes (Tech Architect or delegate), about 2–3 hours a week | Stages 1, 3 and 7 |
| ☐ | Product is available for a 1-hour UX decision by week 3, and the screen review in week 4 | Stages 5 and 6 |
| ☐ | Platform engineering provides a worker test environment by week 4 | Stage 7 |
| ☐ | **If only one backend engineer:** about 9–10 weeks. The critical path (stages 1 → 2 → 3 → 5 → 6 → 7) becomes serial. Decide now. | — |

---

## 2. Decisions: approve in the meeting, or defer

### 2.1 Must be approved in the meeting (stage 1 or 2 depends on them)

| # | Decision | Recommendation | Needed by |
|---|---|---|---|
| M1 | ADR-006 amendments 1–4 | Approve | Stage 2 (day 2) |
| M2 | Decision 1: tool-class corrections | Approve | Stage 2 |
| M3 | Decision 2: fail closed until outcome checks are on | Ratify (programme agreed) | Stage 2 |
| M4 | Decision 4: the existing engine saves its state before a logged call | Approve | Stage 2 (the key design), stage 3 |
| M5 | Decision 6, the database part: the trigger in 0008 | Approve | Stage 1 (day 1) |
| M6 | Decision 7: module location `app/engine/actions.py` | Approve | Stage 2 |
| M7 | Decision 8: ADR-005 full scope in 1b, with the slip rule (queue may slip, interface, Cancel and sweeper may not) | Approve | Calendar; stage 7 |
| M8 | ADR-005 amendments 1–4 | Approve | Stages 5 and 7 |
| M9 | Migration set 0007–0010 as designed (§1.3) | Approve | Stage 1 |
| M10 | Tool inventory (R3) and spike-code triage (R12) accepted | Accept | Stage 2 |
| M11 | Staffing as assumed, or a revised calendar | Confirm | Start date |

**If M1–M11 are approved, stage 1 starts the next working day.**

### 2.2 May be deferred (with a deadline)

| # | Decision | Recommendation | Latest | Owner |
|---|---|---|---|---|
| D-a | Decision 3: `http_request` key support off by default | Approve when convenient | Stage 8, week 4 | Tech Architect |
| D-b | Decision 5: outcome-check UX D1–D5 | As in the UX draft | Week 3 | Product |
| D-c | Decision 9a: "It did not happen" re-runs once at once, with a typed note for high-risk tools | Approve | Stage 5, week 3 | Tech Architect, Finance |
| D-d | Decision 9b: compensation for cancelled runs | Defer to Phase 3 | Phase 3 | Tech Architect |
| D-e | Decision 6, the Next.js guard and its timing | Approve | Before the first production deploy with 0008 | Tech Architect, deploy owner |
| D-f | The run-ownership rule between the two engines | Design before production | Before production adoption | Tech Architect |
| D-g | ADR-002 amendments (governance in the adapter) | Approve | Stage 9, week 5 | Tech Architect |
| D-h | ADR-002 proposed concurrency rule | Approve | Phase 2 | Tech Architect |
| D-i | Where the worker runs in production (Cloud Run settings; assumption A6) | Decide with platform engineering | Stage 7, week 4 | Tech Architect, platform |
| D-j | ADR-001/003/004 ratification | Ratify | Any time; in force since 1a | Tech Architect |

---

## 3. Assumptions that would cause significant rework if wrong

Ordered by the rework they would cause. "Check in the meeting" means someone present can
confirm it.

| # | Assumption | Confidence and evidence | If wrong | How to check |
|---|---|---|---|---|
| A1 | **A tool call's id is stable across a resume.** ADK persists the function-call event before the tool runs; classic will save its state before a logged call (Decision 4). | High for ADK (Spike 2 kill tests). Classic is designed, not built. | The idempotency key scheme (`sha256(run:call)`) fails. Stages 2–4 are reworked around a different key. | Stage 3's first test: crash after the reply, resume, same ids. Day 3–4. |
| A2 | **ADK stays at 2.15.1 for the whole phase.** Its at-least-once resume and event-before-tool order are as observed. | High: pinned, holds in the lock | An upgrade mid-phase could change resume behaviour; stage 9 and the ADK crash matrix are redone | Rule: no ADK upgrade during 1b. Check in the meeting. |
| A3 | **The new stack and Next.js may share the production database for a while** (`deploy/4-deploy-stack.sh`) | Medium: in the repo's design. Whether it is deployed is unknown. | If the stack is already live on the shared database, the Next.js guard (D-e) moves earlier. If a database split is planned instead, the guard is unnecessary. Small rework either way. | The deploy owner answers in the meeting. |
| A4 | **Outcome checks fit in `approvals` as a kind**, reusing the inbox, roles, notifications and audit (ADR-006 amendment 2) | Medium-high: the UX draft is built on it | If product or the architect wants a separate entity: stages 1, 5 and 6 are re-cut, about 1 week | Confirm in the meeting (M1). |
| A5 | **The tool classes are right**, especially `query_files` as A (it upserts on run and name) and `s3_upload_file` as A (a deterministic key) | High: read from the code, test-locked | A misclassified A tool is really D: more outcome checks, and a per-tool change, about 1–2 days each | The R3 review; the stage 4 and 8 kill tests |
| A6 | **The worker can run on the production platform** (Cloud Run): long-running runs with heartbeats, leases and a sweeper | **Medium-low: not yet examined.** Cloud Run services throttle CPU outside requests unless CPU is always allocated, and jobs have time limits. | Stage 7's `postgres` backend needs a different hosting shape: a separate always-on service, or a job-based worker. About 3–5 days. The `inline` default is unaffected. | D-i: platform engineering, before week 4 |
| A7 | **Governance stays in the existing engine for 1b.** The end-of-turn checks are extracted from `advance` in Phase 2, not 1b. | Medium: governance-location says 1b/2 | If the architect wants one shared governance module in 1b: +1–2 weeks, and stages 3 and 9 grow | Decide in the meeting (part of D-g). |
| A8 | **The outcome-check screen is built in the React app only** | Medium: depends on where users work during 1b | If users still work mainly in Next.js when checks go live, they need the screen there too (+1 week, in legacy code) | Tied to A3 and D-e. |
| A9 | **Child runs** (`invoke_agent`) keep in-process semantics under the `inline` backend; under `postgres` the parent waits through its own resume | Medium | The `invoke_agent` C-int design (stage 4) is redone for the queue: about 2 days | The stage 7 design review |
| A10 | **Production tables are small enough** for in-transaction migrations | Unknown for production. Small locally. | 0009's validation and 0010's index builds need `CONCURRENTLY` and a maintenance window: about 1 day plus ops time | Row counts from production (deploy owner) |
| A11 | **The Phase 0 recordings survive.** The AP duplicate cassettes (stage 10) are built from them, at no cost. | **At risk:** `backend/phase0/results/` is gitignored, 9.5 MB, on one machine only | Re-recording B01–B09 on both runtimes on gemini-2.5-pro costs about US$9, needs budget, and loses the Phase 0 baseline | Archive it now (§5.3) |
| A12 | **Staffing as in §1.6** | Unconfirmed | One backend engineer: about 9–10 weeks | M11 |

---

## 4. Day-1 execution plan (the first working day after sign-off)

**Preconditions,** prepared before the meeting with no code:
- this package;
- the Phase 0 recordings archived (§5.3);
- the request for a worker test environment filed;
- `evals` marked required in branch protection (admin).

**Rules for the day:**
- Work on `agent_studio_og_latest_code_v2`, one commit per logical step, CI green on each push.
- Test databases only: `agent_studio_v2`, plus a disposable rehearsal copy.
- ADK stays off.

| When | Backend engineer 1 (stage 1) | Backend engineer 2 (stage 2 groundwork) | Frontend engineer (stage 6 groundwork) |
|---|---|---|---|
| **First hour** | Record the meeting's outcomes: ADR statuses set to Accepted, with the date, and the deferred items listed with deadlines in `phase-1b-plan.md`. Create the tags `phase0-spikes` (`cd01106`, the last commit before Phase 1a) and `phase1a-complete` (`16e54b7`, the final Phase 1a status). | Read the spike's `app/adk/actions.py` and its kill tests (the reference). Agree the `perform` signature and the fault-injection hook through `Deps` with engineer 1. | Read the outcome-check UX draft and the API contract (plan stage 5; UX draft §7). |
| **Morning** | Write `0007_action_log`, matching ADR-006 §2.2 and the spike's columns. Its round-trip test in CI. | **Status audit** for 0009: list the 16 `runs.status` comparisons in 8 files, and state what each should do with `awaiting_outcome_check` and `cancelled`. Commit it as a checklist in the plan. | Build the inbox card component against a mocked API: answers "It happened", "It did not happen", "Stop the run". The hint, the attempt and its time. |
| **Afternoon** | Write `0008_approval_kind` with the trigger. Tests: action rows unaffected; outcome-check rows refused without the setting and accepted with it; the setting does not outlive its transaction. | Crash-matrix harness skeleton: a test double per idempotency class, the four kill points, and a parametrised test that fails (red) until the module exists. | Run-page status chips for `awaiting_outcome_check` and `cancelled`, with the fallback for unknown statuses. |
| **End of day** | Rehearse the `agent_studio_v2` adoption on a disposable copy: rename the spike's `action_log`, apply 0007, copy its rows, mark the spike's outcome rows with `kind`. Write down the result. | Push the harness, red by design and marked expected-fail, so CI stays green. | Push the components behind no route yet. |

**Day-1 exit check:**
- 0007 and 0008 are in CI and round-trip;
- the adoption rehearsal is written up;
- the status audit is committed;
- the crash-matrix harness exists;
- the UI components exist;
- the tags are created;
- the ADR statuses are updated.

**Days 2–5 (stage 1 finish, stage 2):**
- Day 2: 0009 (with the status audit's tests) and 0010.
- Days 3–5: `app/engine/actions.py` against the harness until it is green; fail-closed for class D.
- In parallel: engineer 2 starts stage 3's state save (assumption A1's test first).

---

## 5. Reuse and archive

### 5.1 Phase 1a deliverables reused unchanged

| Deliverable | Where | Used by |
|---|---|---|
| Record/replay transport (canonical digest, `pending/` claim, strict mode) | `app/llm/transport.py` | Every replay and the evals gate |
| Replay marker and zero-cost metering; migration 0005 | `app/repositories/usage.py`, `0005_usage_replayed` | Replays and stage 10 |
| ADK session tables; migration 0006 | `0006_adk_sessions` | ADK runs (evals only until Phase 2) |
| Runtime switch `ADK_RUNTIME_ENABLED` | `app/engine/runtime_choice.py` | The kill switch throughout |
| Dependency lock, holds, banned-import rule, weekly audit | `pyproject.toml`, `uv.lock`, CI | Throughout. No ADK upgrade during 1b (A2). |
| Evals snapshot, grader, network guard, smoke and A01 cassettes | `evals/snapshot.py`, `grade.py`, `offline.py`, `cassettes/` | Every stage's regression gate |
| CI jobs: lint, types, migrations round trip, tests, frontend, image, evals, audit | `.github/workflows/ci.yml` | Throughout |

### 5.2 Phase 1a deliverables reused and extended in 1b (not rewritten)

| Deliverable | Change in 1b | Stage |
|---|---|---|
| `app/tools/classes.py` and the inventory §5 test | `planned` moves into `idempotency` as each tool converts | 4, 8 |
| `evals/harness.py`, `cases.py` | Ledger staging replaces `NeedsLedger` | 10 |
| The evals CI job | A ledger database in its Postgres service | 10 |
| `orchestrator.py` dispatch seams (`runtime == "adk"`) | Replaced by the ADR-005 interface | 7 |

### 5.3 Phase 0 and spike artifacts

| Artifact | Verdict | When |
|---|---|---|
| **`backend/phase0/results/`** (gitignored, 9.5 MB: Phase 0 reports and 81 real-model recordings) | **Archive durably now**, for example as a zip in the project's storage bucket or attached to a release. It is the only copy, and stage 10 and R6 build from it. Synthetic data only. | **Before the meeting** |
| `phase0/replay.py`, `phase0/offline_api.py` | Archive: superseded by `evals/harness.py` and `evals/offline.py` | Delete at teardown (stage 11) |
| `phase0/adk_check.py`, `phase0/spike2.py` | Archive: the kill scenarios are rebuilt as stage 2 tests | Delete at stage 11 |
| `phase0/equivalence.py` | **Keep.** It is not yet promoted (Phase 1a moved the grader, not this). It produces the ADR-003 report for R6. Promote it into `evals/` before R6. | Before R6 |
| `phase0/lighthouse.py`, `run_case.py`, `setup_lighthouse.py`, `make_data.py`, `check_evals.py`, `export_fixtures.py`, `phase0/grade.py` (wrapper) | Keep: they drive live runs on the Phase 0 workspace for R5 and R6, and `--teardown` | Delete after R5, R6 and R9 (R15) |
| `app/adk/actions.py` | Reference for stage 2, then **deleted** | Stage 9 |
| `app/adk/tools.py` | Rewritten as a thin wrapper | Stage 9 |
| `app/adk/runtime.py`, `state.py` | Wrapped in 1b (stage 7); rewritten in Phase 2 | Phase 2 |
| `app/adk/sessions.py`, `project.py`, `compile.py`, `llm.py` | Kept; hardened in Phase 2. `sessions.py`'s docstring still says its tables come from `setup_lighthouse`; correct it when touched. | Phase 2 |
| `tests/test_adk_spike.py` | Kept; split in Phase 2 | Phase 2 |
| The spike tables `action_log` and `spike_effects` on `agent_studio_v2` | Adopted by 0007 (rehearsed on Day 1), then `spike_effects` dropped | Stages 1 and 11 |
| The three runs left waiting on `agent_studio_v2` (`4a7ff3de`, `f42263d4`, `e6c20d84`) | Keep for the R9 run-page re-check | Stage 6 |
| Documents: phase-0-plan, spike reports, phase-0-status, phase-0-closeout, phase-1a-plan and status | **Keep permanently** as evidence | — |
| `evidence/phase-1-readiness.md` | Mark as superseded by the review package (its R items are still referenced) | After the meeting |

---

## 6. Meeting outcome record

| Field | Entry |
|---|---|
| Date and attendees | |
| Outcome | Approve / Approve with conditions / Not yet |
| M1–M11 | Each: approved / changed (how) / not approved (why) |
| Deferred items (D-a to D-j) | Owner and deadline confirmed |
| Assumptions confirmed in the meeting | A2, A3, A4, A7, A12 |
| Conditions, if any | |
| Blockers, if "Not yet" | Each with an owner and a date |
| Stage 1 start date | |
| Signed | Tech Architect |
