# Phase 1 readiness checklist

Date: 2026-12-10. Status: **final for the Phase 1a start.** Updated after the programme's
second decision of the day.

**Status:**
- **Phase 0:** accepted as Go with conditions.
- **Phase 1a:** approved to start. **Implementation-ready, not started.** Plan:
  [phase-1a-plan.md](phase-1a-plan.md).
- **Phase 1b, gated-agent migration and any user-facing ADK rollout:** **not approved.**

**Inputs:**
- [phase-0-closeout.md](phase-0-closeout.md);
- the ADR amendments (ADR-001 to ADR-006);
- [run-page-verification.md](run-page-verification.md);
- [outcome-check-ux-draft.md](outcome-check-ux-draft.md);
- [tool-inventory.md](tool-inventory.md);
- [spike-code-triage.md](spike-code-triage.md);
- [governance-location.md](governance-location.md);
- [phase-1a-plan.md](phase-1a-plan.md).

**The "Blocking" column:**
- **Blocks 1a:** must be closed before Phase 1a work starts.
- **Blocks 1b:** must be closed before Phase 1b work starts.
- **Go-live gate:** must be closed before **any agent is switched to ADK for users.**
- **Non-blocking:** housekeeping, or work inside a phase.

**Owners** are suggested roles. Replace them with names.

---

## 1. Decisions recorded (2026-12-10)

| # | Decision | Recorded in |
|---|---|---|
| 1 | Accept the ADR amendments as proposed, pending Tech Architect sign-off | ADR-001 to ADR-006, status lines and amendments |
| 2 | Governance rules stay in the adapter boundary | ADR-002 amendment 4; justification in [governance-location.md](governance-location.md) |
| 3 | Replay usage is metered at zero cost | ADR-004 amendment; implemented in 1a (WS5, with migration 0005) |
| 4 | Dependency Option A, with the held versions documented explicitly | ADR-001 amendment; [phase-1a-plan.md](phase-1a-plan.md) WS1 and WS2 |
| 5 | ADK tool execution is sequential until tools are classified for concurrency | ADR-002 amendment 2; classes proposed in [tool-inventory.md](tool-inventory.md) |
| 6 | The action log is mandatory for every ADK agent with side effects | ADR-006 amendment 1. The inventory shows this includes ungated agents (`write_file`, `present_result`). |
| 7 | **Start Phase 1a.** Keep Claude validation and the full equivalence run as gates before any user-facing ADK rollout. Do not begin Phase 1b, gated-agent migration or any user-facing ADK rollout. | This document; [phase-1a-plan.md](phase-1a-plan.md) |

**Go-live gates,** all required before any agent is switched to ADK for users:

| Gate | Item | Condition |
|---|---|---|
| Claude validation | R5 | C3 |
| Full equivalence run | R6 | C4 |
| Tech Architect sign-off | R1 | C6 |
| Action log complete | R10 | C2 |
| Run page complete for outcome checks (added by the run-page check) | R9 | C5 |

---

## 2. Completed

| Item | Evidence |
|---|---|
| Spikes 1–3 (G1 on Gemini, G3 projection, G4–G6) and provisional G7 | spike-1/2/3.md, phase-0-status.md, equivalence-trial_balance-provisional.md |
| Close-out package | phase-0-closeout.md |
| ADR amendments written (P1, pending sign-off) | ADR-001 to ADR-006 |
| **Dependency Option A proved** in a scratch environment: 15 added, 10 changed. Full suite **1705 passed, 3 failed** (the known 3). With ADK's real types, `mypy app` finds **no errors in `app/adk/`**. | ADR-001 amendment; phase-1a-plan.md WS1 |
| **Run-page verification** on ADK records: pass, except pending outcome checks, which crash the run page and the inbox (the expected UX gap) | run-page-verification.md |
| Outcome-check UX and approval flow drafted | outcome-check-ux-draft.md |
| **Tool inventory:** risk, effect, idempotency and concurrency class for all 21 tools | tool-inventory.md |
| **Spike-code triage:** harden, rewrite, promote or archive for every spike file | spike-code-triage.md |
| **Governance location:** final recommendation, adapter boundary plus an observer tripwire | governance-location.md |
| **Phase 1a implementation plan:** dependencies, lock strategy, runtime switch, migrations, replay hardening, CI replay jobs, tests, rollback | phase-1a-plan.md |

---

## 3. Remaining items

| # | Item | Owner | Effort | Blocking | Status and notes |
|---|---|---|---|---|---|
| R1 | Tech Architect sign-off on the ADR amendments, with the corrections this work found (§4) | Tech Architect | 1 day of review | **Go-live gate.** Recommended before 1b starts, because 1b builds ADR-005 and ADR-006. | Open. 1a may proceed: if Option A were rejected, WS1 reverts cleanly (plan §5). |
| R2 | Outcome-check decisions D1–D5 | Product + Finance owner | 1-hour review | **Blocks 1b** (the outcome-check build) | Open. The draft recommends an answer for each. |
| R3 | Review of the tool inventory: classes, the `write_file`/`present_result` correction, `verify_hint` wording | Tech Architect + engineer | 0.5 day | **Blocks 1b** (the action log). For 1a it is recorded as data (WS7) and can change. | Proposed. |
| R4 | Budget and Anthropic key. About $4.10 of December's $25 is left; R5 and R6 need about $7–12. | Programme owner | Admin | Go-live gate (through R5 and R6) | Open. `ANTHROPIC_API_KEY` is empty. January is the expected window. |
| R5 | **Claude validation** (G1/G2 on Claude; thinking blocks; `tool_use` ids; strict cross-runtime replay) | Engineer | 0.5–1 day, plus about $4–8 | **Go-live gate** (C3) | Waiting for R4. The fallback is decided: Claude agents stay on classic. |
| R6 | **Full equivalence run, Agent A** (15+ cases, k = 3, 90 runs), recorded in `MODEL_MODE=record` so it also yields CI's cassettes | Finance (cases) + engineer | 1–2 days for Finance, 0.5 day to run; about $3–4 | **Go-live gate** (C4) | Waiting for R4 and R11. Better run after WS5, so recording uses the hardened seam. |
| R7 | Option A committed to the lock | Engineer | 1.5–2 days | Inside 1a (WS1) | Planned. |
| R8 | Security audit of the held versions, plus a weekly audit job | Engineer / Security | 0.5 day | Inside 1a (WS1). It must pass before WS1 merges. | Planned. |
| R9 | Outcome-check screen built, then the run-page check re-run on the outcome-check states | Frontend lead + engineer | About 1–1.5 weeks | **Go-live gate** for any run that can have an outcome check | Phase 1b. |
| R10 | **Action log on every side-effecting tool,** gated and ungated, on both runtimes, with the per-tool changes from the inventory (§3) | Engineer | Phase 1b, about 2 weeks including kill tests | **Go-live gate** (C2) | Phase 1b. |
| R11 | Eval suites to 15+ cases (A +5, B +6, C +7) | Finance + engineer | 3–5 days for Finance | A's cases: needed for R6. B and C: before their equivalence runs. | Open. It can start now. |
| R12 | Spike-code triage review | Tech Architect | 0.5 day | Non-blocking for 1a. 1a only hardens `transport.py`, which is uncontroversial. **Blocks 1b** (the rewrites). | Proposed. |
| R13 | CI environment for replays | Engineer | Inside 1a (WS6) | Inside 1a | Planned. |
| R14 | Migrations: 0005 and 0006 in 1a; `action_log`, `approvals.kind`, `awaiting_outcome_check` and the action-key columns in 1b | Engineer | 1a: 1–1.5 days | 1a part: inside 1a (WS4). 1b part: inside 1b. | Planned, approach in plan WS4. |
| R15 | Phase 0 workspace teardown | Engineer | 0.5 day | Non-blocking. Do it after R5, R6 and R9. | The three waiting runs (`4a7ff3de`, `f42263d4`, `e6c20d84`) are kept for R9. The spike tables `adk_*` are adopted by 0006 (WS4); `action_log` and `spike_effects` go at teardown. |
| R16 | **Runtime switch `ADK_RUNTIME_ENABLED`, off by default** | Engineer | 0.5 day | **Inside 1a, mandatory, landing with or before WS1** | **New.** The draft save route stores any spec key, so once ADK is installed a builder could publish an `adk` agent and run it. The switch prevents an unplanned user-facing rollout, and is the kill switch later. |
| R17 | **CI baseline is red today:** ruff (`tests/test_approvals.py:258`), mypy (3 errors in `transport.py`), and 2 known test failures to reproduce in a fresh database | Engineer | 0.5–1 day | First task of 1a (WS0) | **New,** found 2026-12-10. |

---

## 4. Corrections to the ADRs found by this work (for R1)

1. **ADR-006 §2.3:**
   - `write_file` is not naturally idempotent: each call adds a file and a `documents` row. It
     becomes C-int with an action key;
   - `present_result` (a `deliverables` row), `invoke_agent` (a child run) and
     `query_files save_as` are added to the table.
2. **ADR-006 amendment 1:** "agents with side effects" includes ungated agents. Agent A writes
   files and presents results, so the action-log go-live gate applies to it too.
3. **ADR-002 §2.1, §2.6, §3 and §5:** governance in the adapter. `plugin.py` becomes an
   observer tripwire. The plugin moves to the alternatives with reasons
   ([governance-location.md](governance-location.md) §5).
4. **ADR-002 §2.4:** add the concurrency classes P, R and X and the scheduling rule
   ([tool-inventory.md](tool-inventory.md) §1).
5. **ADR-005:** add the runtime switch as the platform's kill switch for ADK dispatch (R16).

---

## 5. Phase gates at a glance

| Gate | Needs | Status |
|---|---|---|
| **Start Phase 1a** | Decision 7; the plan | **Ready.** No open blockers. WS0 (R17) is the first task. |
| **Exit Phase 1a** | The plan's §7 exit criteria | Not started |
| **Start Phase 1b** | 1a exit; R1 (recommended); R2; R3; R12 | Open |
| **First user-facing ADK agent** | R1, R5, R6, R9 (where outcome checks can occur), R10; then the switch turned on for that environment only | Open |
