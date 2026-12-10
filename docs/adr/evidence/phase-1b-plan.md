# Phase 1b: implementation package, for Tech Architect review

Date: 2026-12-10. Status: **for review before coding starts. Nothing in this document is
implemented.** Decisions and sign-off: [phase-1b-signoff.md](phase-1b-signoff.md). Phase 1a is complete and accepted. ADK stays off by default (`ADK_RUNTIME_ENABLED`),
and no agent runs on it for users.

**What Phase 1b delivers** (from the Phase 0 close-out, re-cut by the Phase 1a decisions):
1. The ADR-006 action log on **both runtimes**, for every side-effecting tool, gated or not.
2. Outcome checks ("Did this happen?") end to end: storage, API, inbox and run-page UI.
3. The ADR-005 execution interface: `start`/`resume`/`cancel` per runtime, the Postgres queue
   and worker (opt-in), the recovery sweeper, and Cancel.
4. The per-tool changes that make recovery quiet: action keys on the platform's own rows,
   `Message-ID`, `Idempotency-Key`, and Jira/GitHub markers.
5. Kill tests at the four standard points on both runtimes, and the gated eval suite (AP
   duplicate) replayed in CI.

**Not in Phase 1b:**
- any user-facing ADK run (Phase 2 for ungated agents, Phase 3 for gated);
- parallel tool execution (Phase 2; [tool-inventory.md](tool-inventory.md) §6);
- the tripwire plugin and the extraction of the end-of-turn checks from `advance` (Phase 2,
  [governance-location.md](governance-location.md));
- MCP tool rating (Phase 4).

**Inputs:**
- [action-log-plan.md](action-log-plan.md): mechanism, per-class recovery, per-tool changes;
- [tool-inventory.md](tool-inventory.md): the final classes, test-locked to
  `app/tools/classes.py`;
- [governance-location.md](governance-location.md): governance stays in the adapter boundary;
- ADR-005 and its four amendments: resume per runtime, sweeper recovery, lease as single
  writer, Cancel;
- ADR-006 and its four amendments: mandatory log, outcome checks as an approval kind, the
  standard kill points, `verify_hint`;
- [outcome-check-ux-draft.md](outcome-check-ux-draft.md);
- [spike-code-triage.md](spike-code-triage.md): what is rewritten and what is promoted.

---

## 1. Facts this plan rests on (checked against the code, 2026-12-10)

| # | Fact | Consequence for the plan |
|---|---|---|
| F1 | **Classic has no automatic recovery today.** A run whose process dies stays `running` with an expired lease. Nothing resumes it. | Today's real failure is a stuck run, not a duplicate. **Duplicates start when recovery starts** (the ADR-005 sweeper). So the action log must be in place, on both runtimes, **before** the sweeper is switched on. |
| F2 | **Classic saves a turn's state only after all its tools have run** (`advance`, the `_save_state` after the tool loop). | The model's call ids are lost on a mid-turn crash, so the action key would not survive. Classic must save the state before running a logged call (action-log plan §1). |
| F3 | **Approved actions are keyed already.** `resume_after_approvals` runs the payload of a row that carries `tool_use_id`. | Gated calls get a stable key with no engine change. |
| F4 | **ADK stores the function-call event before the tool runs** (Spike 2). | ADK keys are stable as they are. |
| F5 | **The Next.js app reads the same `runs` and `approvals` tables**, in its approvals inbox (`src/app/api/approvals/route.ts`) and run routes. Its `db/schema.sql` is `create … if not exists`, so it never re-adds the old status check. | New status values and the new approval kind are visible to it. An outcome check would appear in the Next.js inbox as an ordinary approval, with Approve and Reject (§5, risk R4). |
| F6 | **Volume of logged calls** in the 81 Phase 0 recordings: `query_files` with `save_as` 598, `write_file` 123, `present_result` 82, `sql_execute` 26. That is about 10 logged calls per run. | Two log writes per call, plus one state save per turn that has a logged call. Negligible against model latency. The internal tools dominate, so they must recover quietly (C-int) early. |
| F7 | `runs.spec` is a per-run snapshot and already carries `runtime`. | ADR-005's "runtime stored on the run" needs no new column. |

---

## 2. The stages

**Sizes** are engineer-days for one engineer who knows the codebase, including tests and review
fixes. **Every migration is expand-only.** No stage changes what a user sees until stage 6.

### Stage 0: sign-offs (no code)

| | |
|---|---|
| **Work** | The Tech Architect reviews this package, the ADR-005 and ADR-006 amendments, and the decisions in §7. Product answers the outcome-check UX decisions D1–D5. |
| **Effort** | Reviewer time only: about 1 day for the Tech Architect, 1 hour for product. |
| **Exit** | §7 answered in writing. Changes to this plan folded in before stage 1 starts. |

### Stage 1: schema expand (migrations 0007–0010)

| | |
|---|---|
| **Work** | `0007_action_log`, `0008_approval_kind`, `0009_run_status_outcome_check_cancel`, `0010_action_keys` (§4). Adoption on `agent_studio_v2`: the spike's `action_log` is renamed, 0007 applied, and the Phase 0 rows copied. Rehearsed on a copy first, like 0006. |
| **Effort** | 2.5–3.5 days, including Decision 6's marker and trigger |
| **Rollback** | Each has a tested downgrade, CI-only. In any shared database, rollback means reverting the code and leaving the schema: every addition is nullable, defaulted or unused. 0009's downgrade refuses to run while any run is in a new status, rather than rewriting history. |
| **Tests** | The CI round trip (downgrade, then `upgrade head`) on an empty database. A test that the current engine's inserts still succeed: approvals without `kind`, documents and deliverables without keys. A constraint test: every existing status still accepted. |
| **Risks** | 0009 replaces a check constraint on `runs`. It takes a short exclusive lock, so it is added `NOT VALID`, then validated. |

### Stage 2: the shared action log (`app/engine/actions.py`)

| | |
|---|---|
| **Work** | The runtime-neutral module from the spike-code triage. `perform(run, tool, call_id, args, run_tool)`; key = `sha256(run_id:call_id)[:32]`; recovery per `class_of(tool).idempotency`; `result_ref` with DLP applied, capped at 20,000 characters. Kill points become a fault-injection hook passed through `Deps`, set only by tests. `spike_effects` stays a test double. **Interim recovery for class D is fail-closed:** an action found *intended* ends the run `failed`, with a message naming the action and its `verify_hint`. It never re-runs. Outcome checks replace this in stage 5 (decision 2, §7). |
| **Effort** | 4–5 days |
| **Rollback** | Not yet called by anything. Revert freely. |
| **Tests** | The module crash matrix: each class (A, B, C, C-int, D) × each kill point (before *intended*, after *intended*, after execute, after *done*) × resume. Expected: one effect for A, B, C and C-int; fail-closed for D, never a second effect. Plus a test that a rejected call never reaches `perform` (H5). |
| **Risks** | Misclassification. Mitigated by the test-locked classes, and by "unrated = D" for anything new. |

### Stage 3: classic on the action log

| | |
|---|---|
| **Work** | (a) Save the state after a model reply that contains a logged call, before running it (F2). (b) The tool loop's ungated path through `perform`. (c) `resume_after_approvals` through `perform`. Gating, rehearsal (dry-run), preflight checks and DLP are unchanged. The log wraps only the moment an allowed call is carried out. |
| **Effort** | 3–4 days |
| **Rollback** | Code revert. Rows already written stay and are ignored. No user-visible change, except that a crashed D action now fails the run with a clear message instead of possibly running twice on a manual retry. |
| **Tests** | Classic crash matrix on `write_file` (ungated, D until stage 4) and `sql_execute` (gated, D). A test that a crash after the reply resumes with the same call ids. Full suite. Evals gate: the committed cassettes must still replay strictly, because the extra state save changes no model request. |
| **Risks** | **This changes the production engine for every agent** (R1). Mitigation: the full suite, the evals gate, and a re-run of the Phase 0 lighthouse cases on classic (replay, no spend) before merge. |

### Stage 4: internal tool conversions (C-int)

| | |
|---|---|
| **Work** | `write_file` → `documents.action_key`; `present_result` → `deliverables.action_key`; `invoke_agent` → `runs.parent_action_key`. Each looks its key up before writing and returns the existing row if found. Their `planned` class moves into `idempotency` in `classes.py`; the inventory's §5 table and its test move with it. |
| **Effort** | 3–4 days |
| **Rollback** | Code revert. The tool falls back to class D behaviour: fail-closed on recovery, never a duplicate. |
| **Tests** | Kill matrix per tool: a crash after execute resumes **with one file, one deliverable, one child**, and no fail and no check. `invoke_agent`: the child is found and awaited, not restarted. |
| **Risks** | `write_file` derives its path from a timestamp. The lookup must match on the key, never the path, or a retry after a minute writes a second file. Covered by a test. |

### Stage 5: approval changes and outcome checks (backend)

| | |
|---|---|
| **Work** | `approvals.kind = outcome_check`, replacing the spike's `outcome:<id>` prefix. `impact.outcomeCheck = {key, attemptedAt, approvedBy, verifyHint}`, with the hint filled from the arguments, DLP applied. Run status `awaiting_outcome_check`; the run pauses without an exception. Route: `{"outcome": "happened" \| "did_not_happen" \| "stop"}`. `{"decision": …}` is refused with 400 for this kind. No four-eyes. Only people who may decide approvals can answer. Audit and notifications. "Did not happen" re-runs once under the same key; "stop" maps to Cancel (stage 7) and until then to a failed run with the note. Resume on answer uses today's approval resume path, extended per runtime (ADR-005 amendment 1). **Behind `OUTCOME_CHECKS_ENABLED`, default off:** while off, D recovery stays fail-closed (stage 2). |
| **Effort** | 4–5 days |
| **Rollback** | Turn the setting off: back to fail-closed. Pending checks stay answerable, so nobody is stranded. |
| **Tests** | API: every answer; 409 on a double answer; 400 on Approve or Reject; permission; audit entries. Engine: answer → resume → *confirmed_done* or a re-run under the same key; a re-run that is itself interrupted raises a second check ("second attempt"); cancel while waiting closes the card. |
| **Risks** | The Next.js inbox (F5, R4). An old client answering with Approve and Reject is refused by the route, but the Next.js app has its own route. See decision 6. |

### Stage 6: outcome-check UI

| | |
|---|---|
| **Work** | The React app in `frontend/`: the inbox card (its own answers, never Approve/Reject; hint; what was attempted, when, by whom); a badge, sorted first; run-page states for `awaiting_outcome_check` and `cancelled`. Fix the known crash: the approval impact view reads `impact.rows` and `impact.changes`, which an outcome check does not have (run-page verification). Then the run-page re-check on outcome-check states (R9). When it passes, `OUTCOME_CHECKS_ENABLED` is turned on in test environments. |
| **Effort** | 5–7 days, frontend. It can start once stage 5's API contract is fixed, which is the end of stage 1's review. |
| **Rollback** | Turn the setting off. The UI then shows no new checks, and existing ones stay answerable. |
| **Tests** | Component tests for the card and the run-page states. The run-page verification checklist re-run. An accessibility pass on the new card. |
| **Risks** | This is a **hard gate** for user-facing ADK. It needs product sign-off, so schedule the review early. |

### Stage 7: execution interface, queue and recovery (ADR-005)

| | |
|---|---|
| **Work** | (a) The `Runtime` protocol: `ClassicRuntime` wraps `advance` and `resume_after_approvals`, unchanged inside; `AdkRuntime` wraps the spike driver (its rewrite is Phase 2). (b) The `Executor` with the `inline` backend as default, which keeps today's semantics, and the dispatch seams in `advance` replaced. (c) Migration `0011_run_jobs`, the `postgres` backend, and `python -m app.worker` with leases and heartbeat. (d) The recovery sweeper: a `recover` job for a `running` run with an expired lease. (e) Cancel: `cancel_requested_at` checked at each step boundary, pending approvals and checks withdrawn, status `cancelled`. *Done* actions are not undone, and the run page says so. Sources (UI, API, scheduler, approvals, child runs) move to `executor.*` (ADR-005 §2.8). |
| **Effort** | 8–10 days. This is the largest stage. |
| **Rollback** | `EXECUTION_BACKEND=inline` (the default) is today's behaviour. The sweeper runs only under `postgres`. Cancel is new and additive. |
| **Tests** | The executor contract on both backends. Two workers never run one run (the unique live-job index). Recovery: kill the worker at the four points, on both runtimes, through the sweeper; expected results as in stage 2, now including outcome checks. Cancel at each boundary. SIGTERM yield and resume. |
| **Risks** | R2: recovery is what makes *intended* rows appear in practice, so it must not be switched on in any shared environment before stages 3–6. Order enforced in §6. |

### Stage 8: external tool conversions

| | |
|---|---|
| **Work** | `send_email`: `Message-ID` derived from the key; it stays D. `http_request`: a connection setting "This API honours Idempotency-Key", default off; when on, the key is sent and the call is B for that connection. It lives in the connection's existing settings (no migration expected; confirmed at the start of the stage). `jira_create_issue`: label `as-<key>` plus a JQL lookup, D → C. `github_create_issue`: body marker `<!-- as:<key> -->` plus a search, D → C. |
| **Effort** | 3–4 days |
| **Rollback** | Per tool, by revert. Each falls back to D, which is safe. |
| **Tests** | Per tool against its test double: the header or label sent, the lookup finds the earlier issue, and the kill matrix. The `http_request` setting is honoured only for writes. |
| **Risks** | GitHub search is eventually consistent, so a lookup right after a create can miss it (R6). Mitigation: on a miss after an *intended* row older than a few seconds, retry the search before creating; otherwise fall back to an outcome check. |

### Stage 9: ADK on the shared layer (still off for users)

| | |
|---|---|
| **Work** | `PlatformTool` becomes a thin wrapper that calls the shared execution layer, for both the ungated and the gated paths (triage: rewrite). `app/adk/actions.py` is removed. Outcome checks on ADK use `kind` and the new status. The ADK switch stays off everywhere except the evals job. |
| **Effort** | 3–4 days. It can run alongside stage 7. |
| **Rollback** | Revert. ADK is not reachable by users. |
| **Tests** | The ADK crash matrix, the same cases as classic. The evals gate, cross-runtime strict replay. The Spike 2 scenarios rebuilt as tests. |
| **Risks** | ADK re-runs a confirmed call at least once on resume. The log must answer it from *done*, which the crash matrix covers. |

### Stage 10: evals and CI for the gated suite

| | |
|---|---|
| **Work** | A ledger database in the evals job's Postgres service. The harness stages it instead of raising `NeedsLedger`. Record the AP duplicate cases (B01–B09) from the Phase 0 recordings with `evals.record --from`, as A01 was. Invariants checked on every replay: no *intended* row for a rejected call (H5); no *done* gated action without an approved approval. The kill matrix joins CI. |
| **Effort** | 3–4 days |
| **Rollback** | CI-only. |
| **Tests** | This stage is the tests. |
| **Risks** | Recording B needs approvals scripted into the cases; the Phase 0 decisions exist for all nine. |

### Stage 11: teardown and exit

| | |
|---|---|
| **Work** | The spike tables are dropped on `agent_studio_v2` after a rehearsal (R15). This also clears the local `test_migrate` failure. ADR-005 and ADR-006 are updated to what was built. Exit review. |
| **Effort** | 1–2 days |
| **Rollback** | The rehearsal copy is kept until the exit review. |

**Total: about 40–52 engineer-days**, including 5–7 frontend days. With two backend
engineers and one frontend engineer, that is about **5 weeks**, which matches the close-out's
4–5 week estimate. The critical path is stages 1 → 2 → 3 → 5 → 6 → 7.

---

## 3. Which tools: first, highest risk, later

All 13 logged tools are wrapped by the log at once, in stage 3, because the wrapper is generic.
What is staged is each tool's **own change**, the one that makes its recovery quiet.

### 3.1 Convert first (stage 4)

| Tool | Why first |
|---|---|
| `write_file` | The most-used side-effecting tool after views (123 calls in Phase 0). It is used by all three lighthouse agents' deliverables, and runs ungated. Until converted, every crash after it fails the run. |
| `present_result` | Every completed run ends with it (82 calls). A duplicate shows the user two results. |
| `query_files` with `save_as` | 598 calls. Already class A (it upserts on run and name), so it needs **no change**: it is quiet from stage 3. |
| `invoke_agent` | A duplicate child duplicates **everything the child does**, including its own gated actions. Low volume today, but the highest blast radius of the internal tools. |

### 3.2 Highest risk (each class D, so an outcome check is their only recovery)

| Rank | Tool | Why |
|---|---|---|
| 1 | `sql_execute` | High-risk gate. It changes financial records in a ledger, with no key and no lookup. It is the lighthouse gated action (Agent B). Its `_execute_as_approved` check limits it to the approved rows, and a later candidate is automatic verification against those rows. |
| 2 | `send_email` | It reaches people outside the platform and cannot be recalled. SMTP does not deduplicate. The `Message-ID` change only makes a duplicate recognisable. |
| 3 | `http_request` (writes) | Arbitrary effects on arbitrary systems. It stays D unless a connection declares key support. |
| 4 | `post_message`, `post_teams_message` | Webhooks: no key, no lookup, visible to many people. |
| 5 | `invoke_agent` | Internal, but it cascades (above). C-int in stage 4. |

### 3.3 Can wait (not Phase 1b)

| Item | Until | Why it can wait |
|---|---|---|
| The 8 read tools (P) | Never logged | They change nothing. Their parallel execution is Phase 2. |
| `kv_set`, `s3_upload_file` | No change needed | Class A: a retry writes the same value or object. |
| `jira_create_issue`, `github_create_issue` C conversion | Optional in 1b (stage 8). Could move to Phase 3 | They are safe as D, with an outcome check. No lighthouse agent uses them. |
| `http_request` GET as P | Phase 2 | Needs the method known before scheduling. |
| `sql_execute` automatic verification | Phase 3 or later | Reduces outcome checks, but needs care, so it is designed with Agent B's migration. |
| MCP tools | Phase 4 | Unrated = D + X by default, already in code. |

---

## 4. Migrations

All are Alembic, expand-only, with a downgrade tested in CI. They are never run on
`agent_studio`.

| Migration | Change |
|---|---|
| `0007_action_log` | Table `action_log` as ADR-006 §2.2: `idempotency_key` unique, state check. Indexes on `(run_id)` and on `(state)` where `intended` or `uncertain`. **Refuses to run unless the database carries the `platform_engine = python` marker** (Decision 6). |
| `0008_approval_kind` | `approvals.kind text not null default 'action'`, check `in ('action','outcome_check')`. A trigger refuses changes to outcome-check rows unless the transaction sets `agent_studio.writer = 'python'` (Decision 6). |
| `0009_run_status_outcome_check_cancel` | The `runs.status` check re-created with `awaiting_outcome_check` and `cancelled` added (`NOT VALID`, then validated). `runs.cancel_requested_at timestamptz null`. |
| `0010_action_keys` | `documents.action_key`, `deliverables.action_key`, `runs.parent_action_key`: each nullable text, with a unique partial index `where … is not null`. |
| `0011_run_jobs` | Table `run_jobs` as ADR-005 §2.3, with the one-live-job-per-run unique index. |

### 4.1 Per migration: user impact, failure recovery, compatibility

| Migration | User impact | If it fails | Compatibility with the current engine (and the Next.js app) |
|---|---|---|---|
| **0007** | None. A new table nobody reads until stage 3. | One transaction: rolled back, fix and re-run. On `agent_studio_v2` it would fail on the spike's table, so the adoption procedure renames that first (rehearsed). | The current engine never touches it. The spike's ADK code writes the same columns, in the evals job only. The Next.js app ignores it. |
| **0008** | None until stage 5. Every existing approval reads as `action`. | One transaction. Adding a column with a constant default does not rewrite the table (PostgreSQL 11 and later). | The current engine inserts approvals without `kind`: the default applies, so it is unaffected. **The Next.js inbox lists every pending approval,** so a future outcome check would show there with Approve and Reject (decision 6). On `agent_studio_v2`, a data step (not the migration) sets `kind = 'outcome_check'` on the spike's `outcome:%` rows. |
| **0009** | None until a run enters a new status (stage 5 or 7). Then the React app shows it (stage 6). | One transaction. The constraint is re-added `NOT VALID`, then validated, so the exclusive lock is brief. The downgrade refuses while any run is `awaiting_outcome_check` or `cancelled`: finish or fail those runs first. Data is never rewritten silently. | The current engine never writes the new values, and every existing value stays valid. The Next.js app has no case for the new statuses: it would show the raw value, or nothing, for such runs (decision 6). `db/schema.sql` does not re-add the old check (F5). |
| **0010** | None until stage 4. Existing rows have no key. | One transaction. The tables are small today; on a large deployment, build the indexes `CONCURRENTLY` in a separate, non-transactional step. | Current inserts leave the keys null, and the unique partial indexes ignore nulls. No behaviour change. |
| **0011** | None while `EXECUTION_BACKEND=inline`, the default. | One transaction. Rollback: stay on `inline`. A failed worker deploy leaves queued jobs, which `inline` ignores and the next worker claims. | The current engine does not use it. The run lease (`runs.locked_at`) keeps its meaning, so classic's own claim guard stays correct (ADR-005 §2.4). |

**Order:** 0007–0010 land together in stage 1, inert. 0011 lands with stage 7, its only user.

---

## 5. Risks

| # | Risk | Likelihood / impact | Mitigation |
|---|---|---|---|
| R1 | Stage 3 changes the classic engine, the production path for every agent | Medium / high | Full suite, strict evals replay, and a replay of the Phase 0 lighthouse cases on classic before merge. The extra state save changes no model request, so cassettes still match. |
| R2 | Recovery is switched on (stage 7, `postgres`) before the log and outcome checks are in place | Low / high: duplicate external actions | The sweeper exists only in the `postgres` backend, and that backend is enabled only after stages 3–6 (§6). The plan's exit criteria check it. |
| R3 | A tool is misclassified as A–C when it is really D | Low / high | Classes are test-locked; unrated means D; kill matrix per tool; Tech Architect review of the inventory (R3 of readiness). |
| R4 | **The Next.js app shares the database** and shows outcome checks as approvals, and unknown statuses | Medium / medium | Decision 6: one engine per database, enforced by migration 0007, plus a database trigger on outcome-check rows ([phase-1b-signoff.md](phase-1b-signoff.md) §3). The Next.js resume already ignores runs in `awaiting_outcome_check`, so it cannot re-run an action. |
| R5 | Outcome checks pile up, or nobody answers | Medium / medium | Notifications and reminders (UX D3). A badge and sorted first. Cancel ends a stuck run. |
| R6 | GitHub search lags behind a create | Medium / low | Retry the lookup, then fall back to an outcome check (stage 8). |
| R7 | `result_ref` holds sensitive output | Low / medium | DLP applied; capped; deleted with the run (cascade). |
| R8 | Stage 7 is large and touches every entry point | Medium / medium | `inline` default keeps behaviour identical. Sources move one at a time, each with its own tests. The `postgres` backend is opt-in per environment. |
| R9 | Product review of the outcome-check UI is late | Medium / high: it blocks the go-live gate | Start the UI from the API contract during stage 2. Book the review for week 3. |

---

## 6. Recommended order

**action log → internal tool conversions → approval changes → outcome-check UI → runtime
resume changes → external tool conversions**

ADK is moved onto the shared layer alongside the resume work. The gated eval suite comes last.

| # | Item | Stage | Why at this point |
|---|---|---|---|
| 1 | **Action log** (module, then classic) | 2, 3 | Everything after it relies on it. It is also safe alone: fail-closed for D, so it can only turn a possible duplicate into a clear failure. |
| 2 | **Tool conversions, internal** (`write_file`, `present_result`, `invoke_agent`) | 4 | They carry most logged calls (F6). Converting them makes recovery quiet for the lighthouse agents before any recovery runs. |
| 3 | **Approval changes** (`approvals.kind`, the outcome-check API, refusing Approve/Reject for it, permissions, audit, resume on answer) | 5 | The backend of outcome checks, behind a setting that is off. The UI needs this contract fixed. |
| 4 | **Outcome-check UI** | 6 | Then the setting goes on in test environments. Outcome checks are never raised where nobody can answer them. |
| 5 | **Runtime resume changes** (ADR-005 interface, queue, sweeper, Cancel) | 7, with 9 alongside | **Last of the core, on purpose.** Recovery is what turns "a crash" into "an action found *intended*". It must find the log in place, the internal tools quiet, and a person able to answer for class D. "Stop the run instead" (D1) needs Cancel, which lands here; until then it fails the run. |
| 6 | **Tool conversions, external** | 8 | They only reduce outcome checks. Each tool is safe as D before its change. |
| — | ADK onto the shared layer | 9 | Alongside 5: it needs the shared layer (1–3), not the queue. It is not user-facing. |
| — | Gated suite in CI | 10 | Needs the log on ADK (9) and the ledger fixture. |

**What may be built early:** stage 7's interface and `inline` backend (7a–b) change no
behaviour, so they can be built in parallel from week 3. The constraint is on **enabling
recovery** (the `postgres` backend and its sweeper) in any shared environment: not before
stages 3–6 are done.

**Why not the UI first?** It would have no API to call. And an outcome check raised before the
UI exists would strand a run, which is why the setting stays off until stage 6.

**Why not resume first?** It would start recovering crashed runs into a system that cannot yet
tell whether an action happened. That is the at-least-once behaviour ADR-006 rejects.

---

## 7. Decisions needed before stage 1

| # | Decision | Recommendation | From |
|---|---|---|---|
| 1 | Accept the ADR-006 class corrections: `write_file` C-int, not A; add `present_result`, `invoke_agent` and `query_files` | Yes | action-log plan §9 |
| 2 | **Interim fail-closed:** until outcome checks are on, a class-D action found *intended* fails the run with a clear message and its hint, and is never re-run | **Agreed by the programme, 2026-12-10** | New |
| 3 | `http_request` key support off by default, per connection | Yes | ADR-006 question 4 |
| 4 | Classic saves state before logged calls (one extra write per such turn) | Yes. Without it the key does not survive a crash (F2). | action-log plan §9 |
| 5 | Outcome-check UX D1–D5 | As recommended in the UX draft (D1 yes, D3 4 hours then daily, D4 yes, D5 one inbox; D2 is already enforced by a test) | UX draft §9 |
| 6 | **The Next.js app on a shared database** | **One engine per database, enforced by 0007 (a `platform_engine` marker), plus a trigger on outcome-check rows. No Next.js change.** Revised after reading the Next.js resume path; see [phase-1b-signoff.md](phase-1b-signoff.md) §3. | New (F5) |
| 7 | Module location: `app/engine/actions.py` (spike-code triage) rather than `app/tools/action_log.py` (action-log plan) | `app/engine/actions.py`. It runs beside the engine and calls tools. | Naming |
| 8 | ADR-005 in 1b: the full `postgres` backend and worker, or the interface and `inline` only, deferring the queue | The full scope as planned. The sweeper is what makes the log's recovery real, and the go-live gates assume it. If time is short, the queue may slip, but the interface and Cancel may not. | ADR-005 |
| 9 | ADR-006 questions still open: "It did not happen" for high-risk tools runs at once, or needs a second confirmation; compensation for cancelled runs | Runs at once, with the typed note (D4). Compensation is designed later, not in 1b. | ADR-006 §7 |

---

## 8. Exit criteria for Phase 1b

1. Every logged tool goes through `perform` on both runtimes. A test fails if a tool with
   `logged = True` can run outside it.
2. The kill matrix (four points × classes × both runtimes) is green in CI.
3. Outcome checks work end to end on both runtimes. The UI has passed product review and the
   run-page re-check (R9).
4. The internal tools recover quietly: one file, one deliverable, one child.
5. The executor is in place. The `inline` default is unchanged in behaviour. The `postgres`
   backend, sweeper and Cancel pass their tests and have been run in a test environment.
6. The gated suite (B01–B09) replays on both runtimes in the evals job, with H5 checked.
7. Migrations 0007–0011 round-trip in CI. The spike tables are gone from `agent_studio_v2`.
8. ADK is still off for users, and no agent has been switched.

**Unchanged go-live gates** for any user-facing ADK agent (Phase 2 onwards):
- Tech Architect sign-off;
- Claude validation (R5);
- the full equivalence run (R6);
- action-log completion (this phase);
- the outcome-check UI (this phase).

---

## 9. Calendar sketch (two backend engineers, one frontend engineer)

| Week | Backend 1 | Backend 2 | Frontend |
|---|---|---|---|
| 0 | Stage 0 reviews | Stage 0 reviews | UI design from the UX draft |
| 1 | Stage 1, then stage 2 | Stage 2 (crash-matrix harness) | Card and run-page components against a mocked API |
| 2 | Stage 3 | Stage 4 | (same) |
| 3 | Stage 5 | Stage 7a–b (interface, `inline`) | Stage 6, wired to stage 5; product review booked |
| 4 | Stage 8 | Stage 7c–e (queue, sweeper, Cancel) | Stage 6 fixes, run-page re-check |
| 5 | Stage 9 | Stage 10 | Buffer |
| 5+ | Stage 11, exit review | | |
