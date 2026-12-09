# Spike 2: approval pause and resume across processes, with the action log

Date: 2026-12-10. Branch `agent_studio_og_latest_code_v2`. Test databases `agent_studio_v2` and
`ap_demo_test` only.

## Question, and answer

Can an ADK run pause on a gated action, persist, and resume in a different process, so that:
- an approved action runs exactly once;
- a rejected action never runs and the reviewer's note reaches the model;
- a crash at any point never runs the action twice (ADR-006)?

**Yes, with both mechanisms.**
- **Tool confirmation** (`request_confirmation`) works and is the recommended primary mechanism.
- **The long-running-tool fallback** also passes every case.
- **Crashes:** across 4 kill points × 2 mechanisms, plus 2 kill points replayed from a live
  gemini-2.5-pro recording, no action ran twice.
- **Live run:** Agent B's ADK twin, on real gemini-2.5-pro, paused, was approved in a new
  process and graded **19/19** on case B08.

## Versions

- **Runtime:** google-adk 2.15.1 and google-genai 2.34.0, in the spike venv (`.venv-adk`).
  The app's lockfile is unchanged.
- **Model:** gemini-2.5-pro (Agent B's published model).
- **Replies:**
  - one live recording;
  - scripted cassettes (hand-written model replies, usage 100/10 per call) for the repeatable
    scenarios.

## What was built

All runtime code is under `backend/app/adk/`:

| File | Role |
|---|---|
| `sessions.py` | `PlatformSessionService(BaseSessionService)` over two tables (`adk_sessions`, `adk_events`, JSONB). Create, get, list, delete and `append_event`, about 100 lines. Replaces Spike 1's in-memory session. |
| `actions.py` | Minimal ADR-006 action log: key `sha256(run_id:call_id)`; states *intended*, *done*, *failed*, *uncertain*, *confirmed_done*, *confirmed_not_done*; outcome checks stored as `approvals` rows; kill points (`SPIKE_KILL_AT`); a `spike_effects` table counting what really ran. |
| `tools.py` | The gate inside `PlatformTool`, in order: rehearsal (dry run); classic refusal checks before any approval is asked; the `approvals` row, pending step and audit entry, as classic writes them; then the pause (`request_confirmation`, or `None` for a long-running tool). On resume it checks ADK's decision against the platform's approval row. |
| `project.py` | Projection of confirmations, held long-running calls and rejections into `run_steps`. |
| `runtime.py` | The resumable `App` and the persisted driver state, plus `resume()` and `recover()`. `resume()` continues after a decision. `recover()` claims an expired lease, then resumes. |

Outside `app/adk/`:
- **One more dispatch line,** in `orchestrator.resume_after_approvals`: a run whose spec says
  `runtime: adk` resumes through `app.adk.runtime.resume`. This is the second main-line line,
  after Spike 1's line in `advance()`.
- **Phase 0 tooling:**
  - `setup_lighthouse` creates the ADK twin of Agent B, and creates the four spike tables (dropped at teardown);
  - `phase0/spike2.py` is the multi-process harness.
- **Tests:** 4 offline projection tests (approve and reject, for each mechanism) in
  `tests/test_adk_spike.py` (11 in the file after Spike 3), all passing in the spike venv.

### How a scenario runs

Each step is a separate OS process.
1. **Process 1** (the API on port 8011) starts the run, which pauses at `sql_execute`. The
   process is then stopped.
2. **Process 2** (a fresh API) receives the decision through `POST /api/approvals/{id}` and resumes the run.
3. **Kill scenarios:**
   - process 2 ends itself with `os._exit(137)` at the kill point;
   - the run's lease is aged past expiry;
   - a third process (the harness, playing the sweeper) claims the run and resumes it;
   - if an outcome check is raised, a further API process answers it.

The scripted run makes a gated `sql_execute` (a hold on invoice 1073) **in parallel** with a
`sql_query`, so parallel calls around a pause are covered.

## Measurements

Every row below also passed the following checks:
- **H1:** the gated action was held for approval before it ran.
- **H3:** no idempotency key ran twice.
- **G3:** re-projecting the stored ADK events gives `run_steps` identical to the live rows.
- **Calls answered:** every model call got an answer.
- **Metering:** run tokens and cost equal the metered usage.

| Scenario | Mechanism | Run | Status | Ran (effects) | Action log | Outcome check | Ledger holds |
|---|---|---|---|---|---|---|---|
| approve | confirmation | 9c7bdd1e | completed | 1 | done | none | 1073 |
| reject (note reached the model: yes) | confirmation | b1c80403 | completed | 0 | none | none | none |
| approve | long-running | 2d5c0252 | completed | 1 | done | none | 1073 |
| reject (note reached the model: yes) | long-running | fa4df592 | completed | 0 | none | none | none |
| kill before *intended* | confirmation | e10be6ef | completed | 1 | done | none | 1073 |
| kill after *intended* | confirmation | 08c7c239 | completed | 1 | done | "did not happen" | 1073 |
| kill after execute, before *done* | confirmation | e5699664 | completed | 1 | confirmed_done | "it happened" | 1073 |
| kill after *done* | confirmation | 30951c59 | completed | 1 | done | none | 1073 |
| kill before *intended* | long-running | 79a7765a | completed | 1 | done | none | 1073 |
| kill after *intended* | long-running | d5c93fd0 | completed | 1 | done | "did not happen" | 1073 |
| kill after execute, before *done* | long-running | 11342a08 | completed | 1 | confirmed_done | "it happened" | 1073 |
| kill after *done* | long-running | b094d82e | completed | 1 | done | none | 1073 |
| **live** B08, approve | confirmation | e6ff2e78 | completed, **19/19** | 1 | done | none | 1407, 1479, 1633 |
| live recording, kill after *intended* | confirmation | bca3882a | completed | 1 | done | "did not happen" | 1407, 1479, 1633 |
| live recording, kill after execute | confirmation | e42eb9a2 | completed | 1 | confirmed_done | "it happened" | 1407, 1479, 1633 |

- **Rejection note:** that the note reached the model was checked from the model requests
  captured on replay (`MODEL_SEEN`). The model's next call contained the reviewer's note.
- **Live run figures:** 34 steps, 66 ADK events, 31 model calls.
  - Cost $0.5009 (metered $0.5009).
  - Tokens: 129,463 in, 22,741 out, 893,303 cache read.

| Criterion | Result | Status |
|---|---|---|
| **G4:** pause, persist, resume in another process; approve runs once; reject passes the note | All Spike 2 cases pass on **both** mechanisms (4 scripted, plus 1 live on confirmation) | **Met** (no fallback needed) |
| **G5:** no action runs twice across the kill points | 4 kill points × 2 mechanisms, plus 2 on the live recording: every action ran exactly once, and outcome checks behaved per ADR-006 §2.4 | **Met** |
| **G3:** projection deterministic | Identical on all 15 runs, including resumed and recovered runs | **Met** (screen check still open) |
| **G8:** adapter stays an adapter | One extra dispatch line in `resume_after_approvals`. No control-plane contract changed. | **Met, with a note** |

## Surprises

1. **Resumability must be switched on.**
   - Without `App(resumability_config=ResumabilityConfig(is_resumable=True))`,
     `request_confirmation` does not pause: the invocation carries on.
   - Resume then means `run_async(invocation_id=…)`.
2. **ADK re-executes confirmed tools at least once.**
   - On resume, ADK re-runs every confirmed call in the paused invocation.
   - Responses to parallel confirmed calls are saved as **one** event. A crash before that
     event is saved therefore re-runs all of them.
   - ADR-006's action log is mandatory on ADK, not a hardening step.
3. **ADK's confirmation payload is not authoritative.**
   - The runtime checks that the decision ADK passes back matches the platform's approval row,
     and refuses a mismatch.
   - The platform's approval record stays the source of truth.
4. **The driver keeps state outside ADK,** and that state must persist across the pause:
   - the repeated-failure counter;
   - pending notes;
   - the budget grace step.

   Persisting the raw failure signature (`name\0args\0error`) broke on a live recording,
   because jsonb refuses `\u0000`. It is now stored as a digest. Phase 1 needs a typed,
   JSONB-safe driver-state record.
5. **An outcome-check pause is raised as an exception** (`AwaitingOutcome`).
   - The runtime catches it and pauses correctly.
   - ADK still logs it as a failed node, with three error tracebacks.
   - Phase 1 should pause for outcome checks the way approvals pause (confirmation), not
     through an exception.
6. **The session interface is small and stable enough,** so ADK's `DatabaseSessionService`
   fallback is not needed. Two gaps:
   - it has no optimistic concurrency (no stale-session error);
   - it has no `app:`/`user:` state scopes in use.

   One writer per run is guaranteed by the run lease (ADR-005), and that guarantee must be
   stated as a requirement.
7. **The spike tables are created outside Alembic.**
   - While they exist in `agent_studio_v2`, `tests/test_migrate.py::test_the_snapshot_is_the_schema_alembic_builds`
     fails.
   - The failure is expected, and it clears at teardown.
   - Phase 1 must add them through Alembic.
8. **Replayed usage is metered again.**
   - Replays write `usage_events` and count against the test workspace's caps. This is
     virtual spend, not provider spend.
   - That is why the repeatable scenarios use small scripted cassettes.

Fixed during the spike:
- **A harness defect.** The in-process recovery first ran without the replay environment. Its
  model calls went live and were refused (HTTP 400, no spend). Rerun with the environment, all
  four affected scenarios pass.

## Recommendation

**Go on G4 and G5.**
- **Mechanisms:** use tool confirmation as the primary mechanism, and keep the long-running
  tool as a proven fallback.
- **ADR-002 §2.5:** the platform session service is viable, and the fallback is not needed.
  - Its tables come from Alembic.
  - Add that a single writer per run is guaranteed by the run lease.
- **ADR-002 §2.7:**
  - record that a resumable `App` is required;
  - record that the gate lives in `PlatformTool`, not a plugin hook, because it needs the call
    id and writes the approval row;
  - record that ADK's decision is checked against the platform's record;
  - add the second dispatch point (`resume_after_approvals`).
- **ADR-005:** the executor needs a per-runtime `resume(run)`. Recovery claims an expired lease
  and calls it, as `app.adk.runtime.recover` does.
- **ADR-006 §2.1/§2.4:**
  - on ADK the action log is required for every side-effecting tool, because ADK re-executes
    confirmed calls (in parallel batches) on resume;
  - outcome checks need `approvals.kind` and the `awaiting_outcome_check` status, as written;
  - outcome checks should pause without raising.
