# Phase 0 status: go/no-go after Spikes 1–3

Date: 2026-12-10. Evidence: [spike-1.md](spike-1.md), [spike-2.md](spike-2.md),
[spike-3.md](spike-3.md), [equivalence-trial_balance-provisional.md](equivalence-trial_balance-provisional.md).

## Criteria (phase-0-plan.md §3)

| # | Criterion | Result | Status |
|---|---|---|---|
| G1 | Agent A completes on ADK, on Gemini and Claude | Gemini: 10/10. Claude: not run (no Anthropic key in the test workspace). | **Gemini met; Claude open** |
| G2 | Tool calls, parallel calls and usage carried | Gemini: 159 live calls, none lost; tokens 0% off; parallel calls covered offline and in Spike 2's scripted runs. | **Gemini met; Claude open** |
| G3 | Projection deterministic; run page reads | Identical on every run in Spikes 1–3, including resumed and recovered runs. | **Projection met; screen check open** |
| G4 | Pause, persist, resume in another process; approve once; reject passes the note | Passes on tool confirmation and on the long-running fallback; also live on gemini-2.5-pro (B08 19/19). | **Met** |
| G5 | No action runs twice across the kill points | 4 kill points × 2 mechanisms, plus 2 on a live recording: each action ran exactly once. | **Met** |
| G6 | Replay deterministic on both runtimes | 8/8 strict replays identical, network off, including cross-runtime. | **Met** |
| G7 | Equivalence on Agent A within ADR-003 tolerances | Provisional pass on k = 1 (cost ×1.12, latency ×1.18, success equal). The five-repeat run was deferred by decision. | **Provisional** |
| G8 | The adapter stays an adapter | No control-plane contract changed. Main-line edits are limited to:<br>• two dispatch lines, in `advance()` and `resume_after_approvals`;<br>• the recorder hook in `model_step`;<br>• one run-binding line. | **Met, with a note** |

**Reading:** no criterion has failed, and no stop condition applies.
- **Fallback path:** G1/G2 pass on Gemini only.
- **Still open before a full Go:**
  - the Claude half (G1/G2);
  - the run-page screen check (G3);
  - the five-repeat equivalence run (G7, about $3.50).

## Blockers to adopting ADK

None found in the runtime itself. Three items must be settled before ADK code leaves the
spike:
1. **Dependency resolution.** google-adk 2.15.1 downgrades the app's locked websockets,
   opentelemetry and tenacity versions (Spike 1). This needs a decision before the lockfile
   changes.
2. **The Claude half** of G1/G2 is unproven. It needs an Anthropic key in the test workspace.
3. **The action log (ADR-006) is a prerequisite** for any gated or side-effecting agent on ADK,
   not a later hardening step, because ADK re-executes confirmed calls on resume.

## Differences from classic that need architectural changes

| Difference | Why it matters | Change |
|---|---|---|
| **A paused ADK run is an ADK session,** resumed by invocation id. A resumable `App` is required. | The session must outlive the process. | Session and event tables through Alembic (ADR-002 §2.5); `PlatformSessionService` is proven. |
| **ADK re-executes confirmed tools at least once** on resume. Parallel confirmations are saved as one event. | A crash would repeat side effects. | The action log is required for every side-effecting tool on ADK (ADR-006 §2.1). |
| **Outcome checks** for uncertain actions. | A person must answer "did it happen?" before the run continues. | Additive `approvals.kind` and a run status `awaiting_outcome_check` (ADR-006 §2.4). Pause through confirmation, not an exception. |
| **Resume and recovery dispatch per runtime.** | `resume_after_approvals` and the sweeper must hand an ADK run to ADK. | A per-runtime `resume(run)` on the executor interface (ADR-005). |
| **Driver state lives outside ADK:**<br>• failure counters;<br>• notes;<br>• the budget grace step. | It must survive a pause. Raw strings broke JSONB (NUL). | A typed, JSONB-safe driver-state record per run. |
| **ADK runs parallel calls concurrently** (Spike 1). | Some tools share run state. | A per-tool concurrency rule; the spike serialises calls per run. |

### Differences handled inside the adapter (no architectural change)

- **The identity sentence** ADK adds to the instruction: stripped.
- **ADK's instruction templating:** bypassed with an instruction callable.
- **End-of-turn checks:** sent by the driver as user turns.
- **Gemini wire details:**
  - the function-call id is dropped;
  - the thought-signature base64 alphabet differs.

  Both are normalised in the canonical digest, and Gemini accepts either form.
- **Tool-modified arguments in the model's history:** the adapter now matches classic. Whether
  to keep this behaviour is a product decision.

## ADR changes proposed

- **ADR-002:**
  - **§2.3:** identity-sentence strip and instruction callable (from Spike 1).
  - **§2.5:** the platform session service is viable, so drop the fallback; tables come from
    Alembic; a single writer per run is guaranteed by the run lease.
  - **§2.7:**
    - a resumable `App` is required;
    - confirmation is primary and the long-running tool is a proven fallback;
    - the gate lives in `PlatformTool`;
    - ADK's decision is checked against the platform's approval record;
    - there is a second dispatch point, in `resume_after_approvals`.
  - **End-of-turn checks** are driver duties, and so is a per-tool concurrency rule.
- **ADR-003:** a strict cross-runtime replay is a cheap CI equivalence check. Live statistics
  stay the sign-off evidence, because single runs vary (A01 scored 8 to 13 out of 13 across five
  recordings).
- **ADR-004:**
  - **§2.3:** strict mode uses a canonical digest (UUIDs masked, provider call ids dropped,
    base64 alphabet normalised), and it works across runtimes.
  - **§2.4:** the cassette keeps `digest` and `canonical`; replay preserves object identity
    between tool input and provider parts.
  - Decide how replayed usage is metered.
- **ADR-005:** a per-runtime `resume`. Recovery claims an expired lease, then resumes.
- **ADR-006:**
  - the action log is mandatory on ADK;
  - parallel confirmed calls are re-run together;
  - outcome checks pause without raising;
  - four kill points tested.

## Spend

| Item | Spend | Running month total |
|---|---|---|
| Month start | | $20.19 of the $25 cap |
| A01 recordings (six) | $0.21 | |
| B08 live run (gemini-2.5-pro) | $0.50 | |
| **Total on 2026-12-10** | **about $0.71** | **about $20.90** |

All other runs were replays or scripted, with no provider spend.
