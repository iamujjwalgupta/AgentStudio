# Spike code triage: keep, harden or rewrite

Date: 2026-12-10. Readiness item R12. Status: **proposed, for Tech Architect review**.

**Rule:** spike code is not production code (phase-0-plan.md §5). Nothing here is promoted
as it is. Each file gets one verdict:
- **Harden:** the design is proven and the code is kept. It is reviewed, typed, tested to
  production standard, and its spike-only parts are removed.
- **Rewrite:** the behaviour is proven but the code's shape is wrong for production. It is
  re-implemented against the ADR interfaces. The spike file is the reference, and its tests
  are carried over.
- **Archive:** a tool for Phase 0 only. It stays in `backend/phase0/` under the tag until the
  Phase 0 workspace is torn down, and is then deleted.
- **Promote:** a Phase 0 tool that becomes part of the evals framework. It is moved and
  hardened.

**Before any change:** tag the current state as `phase0-spikes` (the five spike commits:
`0d3de9d`, `705d52f`, `4c762de`, `3d707fa`, and the setup commit `07734b0`). Every later
change can then be compared with what the spikes proved.

---

## 1. Runtime code (`backend/app/`)

| File | Lines | Verdict | Phase | Why | What hardening or rewriting involves |
|---|---|---|---|---|---|
| `app/llm/transport.py` | 281 | **Harden** | 1a | The record/replay seam is proven on both runtimes and across runtimes (strict replay). Its shape is right: below `model_step`, one seam for both runtimes. | Fix the 3 mypy errors (lines 191–200; CI is red on them today). Replace the `next.json` claim with an explicit per-run cassette binding: `next.json` races when two runs start at once, which CI would do. Add `StepOut.replayed` for zero-cost metering. Keep the production refusal. Move the `MODEL_SEEN` diagnostics behind a test-only flag. Add tests for concurrent runs. |
| `app/llm/step.py` (+13) | | **Keep** | | One call into the seam. | None. |
| `app/engine/orchestrator.py` (+15, three hooks) | | **Keep for now, replace in 1b** | 1b | `bind_run`, and the two `runtime == "adk"` dispatch points in `advance` and `resume_after_approvals`. | They are fine as the dispatch seam until the ADR-005 interface replaces them (`start`/`resume`/`cancel` per runtime). In 1a the import stays lazy, but becomes unconditional once ADK is in the lock. |
| `app/adk/sessions.py` | 129 | **Harden** | 2 (tables in 1b) | `PlatformSessionService` is proven across processes and crashes. | Tables from Alembic instead of `setup_lighthouse`. Add a unique `(session_id, seq)` constraint. Refuse `app:` and `user:` state explicitly; the platform's agents do not use it. Contract tests against ADK's `BaseSessionService`, re-run on every ADK upgrade. Document single-writer-by-lease. |
| `app/adk/project.py` | ~200 | **Harden** | 2 | The projector: `rows(events)` is pure and gave identical steps 10/10 (G3), live and re-projected. | Types and tests only. Its use of `orchestrator.add_step` stays. |
| `app/adk/compile.py` | 21 | **Harden** | 2 | It is small and correct. | Add a check that every tool is a `PlatformTool` and the model a `PlatformLlm`, refusing ADK built-in tools. This underpins the governance decision ([governance-location.md](governance-location.md)). Teams (`SequentialAgent` and others) come later. |
| `app/adk/llm.py` | 236 | **Harden, split in two** | 2 | The conversion (`to_messages`, `with_notes`, the identity strip, Gemini part pass-through, filled arguments) is proven by strict replay and should be kept as it is. | Move the governance it inlines into the shared rules module, which classic then calls too: limits, the step budget and grace step, metering. Keep the conversion. Add Claude and OpenAI conversion tests once R5 is done. |
| `app/adk/state.py` | 50 | **Rewrite** | 2 | `AdkRun` mixes dependencies, configuration and driver counters. | Amendment 7 asks for a **typed, JSONB-safe driver-state record**, shared in shape with classic's run state. |
| `app/adk/tools.py` | 135 | **Rewrite** | 1b/2 | `PlatformTool` is proven, but it holds logic that belongs in the shared tool layer: the gate, the failure counting, the dry-run behaviour. Its ungated path also bypasses the action log ([tool-inventory.md](tool-inventory.md) §3). | Becomes a thin `BaseTool` that calls the **shared tool execution layer** (ADR-002 §2.4). Classic calls the same layer. The gate, action log, failure counting, DLP and trimming are written once. |
| `app/adk/actions.py` | 261 | **Rewrite** as the shared action log | 1b | The state machine (intended → done/failed/uncertain → confirmed) is proven by the kill tests and is kept as the reference. But it is ADK-only, treats every call as class D, writes `spike_effects`, and ends the process with `os._exit`. | A runtime-neutral `app/engine/actions.py`, used by both runtimes, with per-class behaviour from the inventory. Kill points become a test-only fault-injection hook passed through `Deps`, not an environment variable that calls `os._exit` in app code. The outcome check gets `approvals.kind`. Its tests carry over. |
| `app/adk/runtime.py` | 480 | **Rewrite** | 1b/2 | The behaviour is proven (driving the Runner, pause and resume, recovery), but the shape is wrong for production: | `AdkRuntime` implementing the ADR-005 interface (`start`/`resume`/`cancel`). The end-of-turn checks are moved out of `advance` into a module both runtimes call. Events are stored in `adk_events` only. Outcome checks get the `awaiting_outcome_check` status. The approval mechanism is fixed at confirmation, with the long-running fallback behind a code switch and its tests kept. |
| | | | | (1) it imports five private helpers from `orchestrator` (`_heartbeat`, `_max_steps`, `_save_state` and others); | |
| | | | | (2) it **copies classic's end-of-turn checks**, so the two would drift; | |
| | | | | (3) it stores the whole event list in `runs.state` as well as in `adk_events`; | |
| | | | | (4) it pauses outcome checks as `awaiting_approval`; | |
| | | | | (5) it reads `ADK_APPROVAL` from the environment. | |
| `app/adk/__init__.py`, `README.md` | | **Rewrite** | 1a | They describe the spike venv. | Rewritten when ADK joins the lock (1a). |

## 2. Tests

| File | Tests | Verdict |
|---|---|---|
| `tests/test_model_transport.py` | 10 | **Keep and extend** in 1a: concurrent runs, the replay flag, zero-cost metering. |
| `tests/test_adk_spike.py` | 11 (skipped in CI today: `importorskip("google.adk")`) | **Keep, then split.** It runs in CI from 1a, once ADK is in the lock. In Phase 2 it is split into `test_adk_llm`, `test_adk_project` and `test_adk_sessions`. The `importorskip` is removed, so a missing ADK fails the run instead of skipping it. |

## 3. Phase 0 tooling (`backend/phase0/`)

| File | Verdict | Phase | Notes |
|---|---|---|---|
| `replay.py` (263) | **Promote** into the evals framework (`app/evals/` or `backend/evals/`) | 1a | Strict and cross-runtime replay of a recorded run: the CI equivalence gate. |
| `equivalence.py` (340) | **Promote** | 1a | The ADR-003 report: pass rates, cost and latency deltas. |
| `grade.py` (577) | **Promote, hardened** | 1a | The rule grader. Its fixes from 2026-12-09 (number formats, Cr and crore) are kept, with tests. |
| `offline_api.py` (42) | **Promote** as a test fixture | 1a | The offline API that serves replays. |
| `data/agents/*.json`, `data/*/keys`, the CSVs | **Promote** as Finance-owned eval suites | 1a | They move to a suites folder with an owner per suite. They grow to 15+ cases each (R11). |
| `run_case.py`, `lighthouse.py`, `check_evals.py`, `export_fixtures.py` | **Promote the useful parts, archive the rest** | 1a | Running a case against the API becomes the evals runner. Workspace-specific code stays archived. |
| `setup_lighthouse.py`, `make_data.py` | **Archive** | | Needed until teardown (R15). `--teardown` removes the workspace and the spike tables. |
| `adk_check.py`, `spike2.py` | **Archive** | | Spike-specific checks and kill scenarios. The kill scenarios are re-built as tests on the shared action log (1b). |

## 4. Summary

| Verdict | Files | Lines (approx.) |
|---|---|---|
| Harden | `transport.py`, `sessions.py`, `project.py`, `compile.py`, `llm.py` (conversion part) | ~870 |
| Rewrite | `runtime.py`, `actions.py`, `tools.py`, `state.py`, `__init__`/README | ~930 |
| Promote | `replay.py`, `equivalence.py`, `grade.py`, `offline_api.py`, the eval data, parts of `run_case.py` | ~1,300 |
| Archive | `setup_lighthouse.py`, `make_data.py`, `adk_check.py`, `spike2.py`, and others | ~2,200 |

**Phase 1a touches only:**
- `transport.py` (harden);
- the promoted eval tooling;
- the ADK README;
- the import of `app/adk` under CI (type-checked and tested, not changed in behaviour).

Everything in `app/adk/` other than the README waits for 1b or 2.
