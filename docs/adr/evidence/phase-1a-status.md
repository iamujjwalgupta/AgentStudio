# Phase 1a: weekly status

Branch `agent_studio_og_latest_code_v2`, not pushed. Plan: [phase-1a-plan.md](phase-1a-plan.md).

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
| WS6 Evals and CI replay | **In progress** | `3eb9613` (part 1) | `backend/evals/` and a new `evals` CI job, which is ADK-on, strict, with the network off. Each cassette is replayed on the runtime that recorded it and on the other one. The first case (`smoke/S01`) passes all four combinations, and a corrupted cassette fails them. **Remaining:** the grader and the Finance suites move here, and the workspace fixture gains the suites' files, so the recorded A cases can replay. |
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

### Next week

1. WS6 part 2:
   - promote the grader with its tests;
   - move the Finance suites to `evals/suites/` with their owners;
   - load the suites' files into the workspace fixture.
2. With your go-ahead, push the branch so CI runs, then fix whatever it finds.
3. R6 and R5 when the budget allows and the Anthropic key is available. R6 records the A
   cases into `evals/cassettes/`.
