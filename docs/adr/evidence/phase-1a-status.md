# Phase 1a: weekly status

Branch `agent_studio_og_latest_code_v2`, pushed for CI validation only (not a release). Plan: [phase-1a-plan.md](phase-1a-plan.md).

---

## Week 1 (to 2026-12-10)

### Summary

Seven of the eight workstreams are complete. WS6 is in progress: the replay gate is built and
runs on both runtimes, but the grader and the Finance suites have not moved yet. Nothing has
run in GitHub CI yet, because nothing has been pushed. Everything below was verified locally,
on `agent_studio_v2` and in a clean environment (`.venv-1a`) synced from the lock.

**Unchanged for users:**
- ADK is off by default (`ADK_RUNTIME_ENABLED=false`), so no live agent can run on it.
- No Phase 1b work has started.
- Every hard gate is still open: Tech Architect sign-off, Claude validation, the full
  equivalence run, action log completion, and the outcome-check UI.

### Workstream status

| WS | Status | Commit | What landed |
|---|---|---|---|
| WS0 CI baseline | Done | `5fc80cc` | Lint, format and type errors fixed. Two tests that depended on row order now sort explicitly. |
| WS1 ADK dependency | Done | `ae0e7ed` | `google-adk==2.15.1` is in the app's lock. The held packages are listed as `constraint-dependencies` (websockets<16, tenacity<9.2, opentelemetry ≤1.45.2 and its 0.66b2 companions), and a test fails if any of them moves. Imports of `google.adk`/`google.genai` are banned outside `app/adk/`. A weekly `pip-audit` job runs; the audit is clean. |
| WS2 Lock strategy | Done | `aa392c7` | `backend/README.md` documents the holds and the ADK upgrade procedure. |
| WS3 Runtime switch | Done | `0d9898c` | Landed before WS1, as decided. With the switch off, both dispatch points refuse an ADK run: the run fails with a reason and an audit entry, and publishing an ADK spec is refused. 7 tests. |
| WS4 Migrations | Done | `7c23bac` | 0005 adds `usage_events.replayed`; 0006 adds `adk_sessions` and `adk_events`. Both are expand-only. The CI round trip runs `downgrade 0004`, then `upgrade head`. `agent_studio_v2` is at 0006 and adopted the spike's tables in place (same schema). |
| WS5 Replay marker | Done | `6df46e8` | Replays are marked: cost 0, kept out of limits, the Usage page and the CSV; a replayed run is priced at 0. A replay claims its cassette from `pending/` by matching its first request, so concurrent runs are safe. |
| WS6 Evals and CI replay | **Done** (part 2: see the update below) | `3eb9613`, `612c33c`, `5acd2c9` | `backend/evals/` and a new `evals` CI job, which is ADK-on, strict, with the network off. Each cassette is replayed on the runtime that recorded it and on the other one. The first case (`smoke/S01`) passes all four combinations, and a corrupted cassette fails them. **Remaining:** the grader and the Finance suites move here, and the workspace fixture gains the suites' files, so the recorded A cases can replay. |
| WS7 Tool classes | Done | `47cd400` | `app/tools/classes.py`: one entry per tool, with effect, idempotency, concurrency, action-log flag, `verify_hint` and planned class. A test fails if any tool is unclassified or inconsistent. `write_file` and `present_result` are under the action log (decision 3). Nothing reads the concurrency class yet, so execution stays sequential (decision 5). |

**Tests:**
- full suite in `.venv-1a`: 1,718 passed (before WS6 and WS7);
- affected subsets since then: 320 passed;
- `ruff` and `mypy` (app + evals) are clean.

### Exit criteria (plan §7)

| # | Criterion | State |
|---|---|---|
| 1 | CI green on all jobs | Met: run 48523642908 (see the CI update below). |
| 2 | ADK pinned, holds, import ban | Met |
| 3 | R8 audit and weekly job | Met (clean) |
| 4 | Switch off by default, tested at both dispatch points and publish | Met |
| 5 | 0005/0006 in CI with round trips; adoption on `agent_studio_v2` | Adoption met. The round trip is written into CI but has not run there yet. |
| 6 | Zero-cost replay, outside limits | Met |
| 7 | `replay-classic` and `replay-cross` running in CI and required; coverage plan tied to R6 | Jobs written. They become required once they have run green on GitHub (branch protection is an admin setting). Coverage is one scripted case until R6. |
| 8 | Tool classes as data, with the completeness test | Met |
| 9 | No user-facing ADK change; no Phase 1b | Met |

### Risks

| Risk | Impact | Mitigation and owner |
|---|---|---|
| **CI has never run these changes.** Linux, the Postgres service, `uv sync --locked`, the round trip and the new `evals` job are all untested on GitHub. | Exit criteria 1, 5 and 7 cannot be signed off. | Push the branch when you approve it, then fix whatever the first run finds. Owner: engineering. |
| Replay coverage is one scripted case. | `replay-cross` proves the mechanism, not equivalence on the Finance agents. | The A cases are recorded during R6 (equivalence run). WS6 part 2 makes them replayable. |
| **Gated cases cannot replay on ADK in CI yet.** The ADK runtime's approval path writes to the spike's `action_log` table, which no migration creates (it is 1b). | B and C cases (AP duplicate, bank rec) can be replayed on classic only. | 1b's `action_log` migration. Until then those cases run classic-only, and the gap is visible. |
| The canonical form changed this week: platform-made call ids are masked, and unsigned Gemini parts are ignored. | Phase 0 cassettes (kept outside the repo) may no longer replay strictly after their first call. | They are throwaway; R6 re-records. No committed cassette is affected. |
| The ADK packages' effect on image size is unmeasured. There is no Docker here. | Slower deploys and cold starts. | CI's image job now writes the size to the job summary. Review it on the first run. |
| The local `test_migrate` fails because of the spike-only tables (`action_log`, `spike_effects`) on `agent_studio_v2`. | Noise in local runs only. CI's database is empty. | Clears at teardown (R15). |

### Dependency issues

- **Your `backend/.venv` is not synced to the new lock.** The ADK tests and
  `test_dependency_holds` fail there until you run `uv sync` in `backend/`, which installs ADK
  and sets the held packages to their held versions. This is expected; I did not change your
  environment.
- **`pip-audit` over the full export is clean** (including uvloop and httpx2-jsfetch, which
  the first pass had left out).
- **No hold has moved.** ADK 2.15.1 still caps websockets at <16, tenacity at <9.2.0, and
  OpenTelemetry at ≤1.45.2.

### Proposed ADR changes (for the Tech Architect's sign-off)

1. **ADR-006 §2.3:**
   - `write_file`, `present_result` and `invoke_agent` are not idempotent today. They become
     **C-int** (deduplicated by lookup in the platform's own tables) after their Phase 1b
     change; `query_files` is **A**.
   - Add C-int to the class table.
   - The action log covers every side-effecting tool, gated or not (decision 3).
2. **ADR-002:**
   - Governance stays in the adapter. The ADK plugin is an observer tripwire only
     (decision 1).
   - Add concurrency classes P/R/X and the rule that a turn runs concurrently only when every
     call is P (decision 5).
3. **ADR-004:**
   - The canonical form masks platform-made call ids and ignores unsigned Gemini parts.
   - Cassettes are claimed from `pending/` by first request (`next.json` is removed).
   - Replays are metered at zero cost, marked, and kept out of limits.
4. **ADR-005:** `ADK_RUNTIME_ENABLED` is the kill switch. It is off by default and turns off
   new ADK dispatch without a code deploy.
5. **ADR-003:** `replay-cross` (strict, network off, both directions) is a required CI gate.

### Corrections to earlier documents

- **The readiness review said `app/adk` was type-clean. It was not:** a clean environment
  found 2 mypy errors in `app/adk/llm.py`, which the cross-environment check had missed. Both
  are fixed in WS1.
- **The 0006 adoption is simpler than planned.** The spike's tables have exactly the
  migration's schema, so `create … if not exists` adopts them in place. No copy step is needed.
- **The migration round trip is CI-only.** On `agent_studio_v2` a downgrade would drop the
  Phase 0 ADK sessions, so it is never run there.

### Update: first CI runs (2026-12-10, after the push)

The branch was pushed for validation, not release. It took two fixes to go green.

**Result:** CI run 48523642908 on `2a06c07` passed every job:
- Test and build;
- Backend: lint, types, migrations, the migration round trip, tests;
- Frontend;
- New stack image;
- **Evals (replay gate)**.

The dependency audit passed on its first run, on `0c5fc48`.

| # | Failure (run 48522821544, `0c5fc48`) | Class | Fix |
|---|---|---|---|
| 1 | Frontend type check: `process` and `node:url` were unknown | **Pre-existing defect**, exposed by an **environment difference**. The frontend took `@types/node` from the Next.js app's `node_modules` one folder up, which CI's frontend job does not install. | `6e2771e`: declare `@types/node` 22.20.1 in `frontend/`. Lock-only change. |
| 2 | New stack image: the build failed | **The same defect as 1.** The image's web stage runs `tsc --noEmit` on `frontend/` alone. | Fixed by `6e2771e`. The image builds, starts and serves. |
| 3 | Backend type check: `subprocess.CREATE_NO_WINDOW` (`app/tools/file_sql.py`) | **Pre-existing** (`7f8d1b9`, before Phase 1a), exposed by an **environment difference**. Linux's typeshed has no such name, and mypy does not skip a platform check written as an inline conditional. WS0 had checked types on Windows only. | `2a06c07`: written as an `if` statement. Same behaviour. mypy is clean for Linux, Windows and macOS. |
| — | Evals job skipped | Not a failure: the job waits for Backend. | Ran and passed once Backend was green. |

**No Phase 1a defect and no flaky test so far.** The 1,700-odd backend tests ran on Linux for
the first time and all passed.

| Check | Shown in CI |
|---|---|
| Lock behaviour | `uv sync --locked` passes in all three Python jobs and in the image (`--no-dev`). The hold test is part of the backend tests. |
| Migration round trip | `downgrade 0004`, then `upgrade head`, on the empty database: passed. |
| Replay gate | `smoke/S01` replayed on classic and ADK, from both recordings, strict, network off: passed. |
| Image size | The step ran and writes the size to the job summary. It is not readable through the API without signing in; see the run's summary page. |
| ADK default | Off. It is switched on only in the `evals` job's environment and in the local recorder (test database). |

Exit criteria 1, 5 and 7 are now met. For 7, `evals` still needs to be marked **required** in
branch protection, which is an admin setting.

### Update: WS6 part 2 (2026-12-10)

WS6 is complete. Phase 1b has not started. ADK is still off by default, and no agent was
switched to it.

| Ask | Result | Commit |
|---|---|---|
| 1. Move the grader into `backend/evals` | `evals/grade.py`, usable on any database (`gather`, `report`, `grade_run`, a CLI). `phase0/grade.py` is a thin wrapper, so the Phase 0 scripts still work. 17 new tests cover its rules (`tests/test_evals_grade.py`). | `612c33c` |
| 2. Move the Finance suites | `evals/suites/{trial_balance,ap_duplicate,bank_rec}/`: the agent, the cases, the case files and keys. Each has a README naming its owner (Finance) and listing its cases; a test keeps the READMEs in step. | `612c33c` |
| 3. Organise the suites for replay | Every suite case (27) is a replay case: the suite's agent, the case's input, skills and uploaded files are staged in a fresh workspace. Scheduled agents replay as manual runs. Ledger cases are refused with a clear reason until Phase 1b. | `5acd2c9` |
| 4. Run the flow through the new structure | `trial_balance/A01` was recorded from Phase 0's real Gemini runs on both runtimes. The gate replays each recording on both runtimes, strict, and requires the recorded grade (classic 12/13, ADK 13/13). Re-recording from the Phase 0 replies reproduced the original grades exactly. | `5acd2c9` |
| 5. CI and network independence | The network is now refused at two layers: the app's HTTP client, and name resolution for any host but loopback and the test database. A test proves the second guard. CI result below. | `5acd2c9` |

**Phase 1b inputs** (planning documents only, nothing implemented; `631f09f`):
- **[tool-inventory.md](tool-inventory.md):** final.
  - §5 is the classification table, and a test fails if it drifts from `classes.py`.
  - §6 lists which tools may run in parallel and which stay sequential.
- **[action-log-plan.md](action-log-plan.md):** the action-log implementation plan:
  - recovery per class;
  - the per-tool changes;
  - migrations 0007–0010;
  - the test matrix;
  - a ten-step sequence with exit criteria;
  - five decisions needed before step 1.

**Parallel execution, in short:**
- **May run in parallel (8, class P):** `web_search`, `fetch_url`, `read_document`, `load_skill`,
  `github_read_file`, `jira_search_issues`, `kv_get` and `sql_query`. Each has a caveat on
  per-connection caps or spend.
- **Must stay sequential:**
  - R: `query_files`, `write_file`, `present_result`, `invoke_agent`;
  - X: `kv_set`, `s3_upload_file`, `send_email`, `http_request`, `jira_create_issue`,
    `github_create_issue`, `post_message`, `post_teams_message`, `sql_execute`;
  - every unrated MCP tool.
- **Evidence:** only 3.9% of tool-using turns in the 81 Phase 0 recordings were all-P, mostly
  `load_skill` with `read_document` at the start of a run. The gain is about one tool latency per
  run. The recommendation is sequential-only through Phase 1b, then the rule behind an off-by-default
  setting in Phase 2.

**Findings:**
- **A grader bug, fixed:** tool precision divided by zero when every tool a run used was off
  the agent's spec. The Phase 0 grades are unaffected: re-grading all 50 saved reports gives the
  same results.
- **Model variance is large.** A01 graded between 6/13 and 13/13 across Phase 0's Gemini Flash
  runs. The gate checks that the platform reproduces a recording exactly. Quality is R6's job,
  not the gate's.
- **Classic loses its call ids on a mid-turn crash.** The state is saved only after a turn's
  tools have run, so the action log's key would not survive. The plan adds a state save before
  logged calls (action-log plan §1, decision 4).

**Tests:**
- full suite in `.venv-1a`: **1,752 passed**;
- `ruff`, format and `mypy` (app and evals, for Linux) are clean.

**CI:** run 48535739526 on `631f09f` passed every job (Test and build, Backend, Frontend, New
stack image, Evals). The evals job ran with the network guard on and no model key.
- Its replay step took 15 s, against 9 s with S01 alone, which is consistent with the four A01
  replays now in the gate.
- The job's log is not readable through the API without signing in. The test list is on the
  run page (`-rA`).
- No failures, so nothing to classify.

### Phase 1a status at the end of WS6

- **All eight workstreams are done.**
- **Exit criteria 1–9 are met**, with one exception: the "required" part of criterion 7 is an
  admin setting in branch protection.

| Open item | Owner | Blocks |
|---|---|---|
| Mark `evals` as a required check in branch protection | Repository admin | Exit criterion 7 (formally) |
| Read the image size on the CI run's summary page (not readable through the API without signing in) | Engineering | Nothing; it is a review item |
| R6, the full equivalence run: records A02–A10 and the C cases into `evals/cassettes/` | Engineering, when the budget allows | The equivalence hard gate. Replay coverage stays at S01 plus A01 until then. |
| R5, Claude validation (needs the Anthropic key) | Engineering | The Claude validation hard gate |
| Tech Architect sign-off: the ADR changes above, and the action-log plan §9 decisions | Tech Architect | Starting Phase 1b implementation |
| Outcome-check UX decisions D1, D3, D4, D5 | Product | Action-log plan step 8 |
| B cases (AP duplicate) replay: needs the ledger fixture in CI and the `action_log` table | Phase 1b, step 9 | Gated-suite replay coverage |
| Local `test_migrate` fails on `agent_studio_v2` (spike tables) | Phase 1b, step 10 | Nothing in CI |
| Your `backend/.venv` is not synced to the lock (`uv sync` in `backend/`) | You | Local ADK tests only |

### Readiness for Phase 1b planning

**Ready to plan.** The inputs Phase 1b needs exist, are reviewed against the code, and are
locked by tests where they can be:
- the final tool classes;
- the action-log plan, which covers both runtimes;
- the parallel and sequential split;
- an evals gate that will take the gated suite as soon as the ledger fixture and `action_log`
  exist;
- migration numbers reserved (0007–0010).

**Before Phase 1b implementation starts** (not before planning):
- the Tech Architect's sign-off on the ADR-006 corrections and the plan's five decisions;
- product's answers on the outcome-check UX.

**Not needed for 1b, but needed before any user-facing ADK adoption** (unchanged):
- R6 (the full equivalence run);
- R5 (Claude validation);
- action-log completion;
- the outcome-check UI.

**Risks to carry into 1b planning:**
- **The classic engine changes too.** The action log and the state save before logged calls
  apply to classic, so 1b alters the production path for every agent. The full suite and the
  evals gate cover it, but the equivalence run should follow it.
- **Recovery is noisy until steps 5 and 6.** A tool is treated as its current class until its
  change lands, so a crash raises outcome checks, for example for `write_file`. Land steps 3–5
  close together.
- **A shared database must tolerate the new values:** `approvals.kind` and the
  `awaiting_outcome_check` run status, for any other app that reads it.

### Next week

1. With your approval: Phase 1b planning, from the action-log plan and the inventory. No
   implementation until the sign-offs above.
2. R6 and R5 when the budget allows and the Anthropic key is available.
3. An admin marks `evals` as required.
