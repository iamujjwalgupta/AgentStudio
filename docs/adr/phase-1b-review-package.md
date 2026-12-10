# ADK programme: consolidated review package (Phase 0 to Phase 1b sign-off)

Date: 2026-12-10. Branch `agent_studio_og_latest_code_v2`.

**For:** the Tech Architect's review and sign-off. Management: read
[executive-summary.md](executive-summary.md) first.

**State:**
- Phase 0 is accepted ("Go with conditions").
- Phase 1a is complete and accepted.
- The Phase 1b plan and sign-off package are ready for review.
- **No Phase 1b code has been written, ADK is off by default, and no agent runs on ADK for
  users.**

---

## 1. What to read, in order

| # | Document | What it is | Status |
|---|---|---|---|
| 1 | [executive-summary.md](executive-summary.md) | One page for management | New |
| 1a | [phase-1b-signoff-meeting.md](phase-1b-signoff-meeting.md) | **The sign-off meeting:** checklist, decisions to approve or defer, rework assumptions, Day-1 plan, reuse and archive | New |
| 2 | [evidence/phase-0-closeout.md](evidence/phase-0-closeout.md) | Phase 0 result: Go with conditions C1–C6; spike evidence; spend | Accepted |
| 3 | [evidence/phase-1a-status.md](evidence/phase-1a-status.md) | Phase 1a completion: eight workstreams, CI runs, exit criteria, open items | Accepted |
| 4 | [evidence/phase-1b-signoff.md](evidence/phase-1b-signoff.md) | **The decisions to sign:** summary, nine decisions, Decision 6 in detail, migration review, readiness score, sign-off sheet | For sign-off |
| 5 | [evidence/phase-1b-plan.md](evidence/phase-1b-plan.md) | Stages 0–11, migrations 0007–0011, order, risks, exit criteria | For sign-off |
| 6 | [evidence/action-log-plan.md](evidence/action-log-plan.md) | The action-log mechanism: per-class recovery, per-tool changes | Input to 5 |
| 7 | [evidence/tool-inventory.md](evidence/tool-inventory.md) | Final tool classes, test-locked to the code; parallel vs sequential | Needs review (R3) |
| 8 | [evidence/governance-location.md](evidence/governance-location.md) | Governance in the adapter, not an ADK plugin | Needs sign-off |
| 9 | [evidence/spike-code-triage.md](evidence/spike-code-triage.md) | Spike code: harden, rewrite, promote or archive | Needs review (R12) |
| 10 | [evidence/outcome-check-ux-draft.md](evidence/outcome-check-ux-draft.md) | The "Did this happen?" screen and flow | Needs product decisions |
| 11 | ADR-001 to ADR-006, "Amendments after Phase 0" sections | The architecture decisions | Needs sign-off |

---

## 2. Phase 0 close-out (summary)

**Result:** Go, with conditions, on Gemini. Each condition and where it now stands:

| # | Condition | Now |
|---|---|---|
| C1 | ADK in the app's lock with a chosen dependency strategy, full suite green | **Met** in Phase 1a: google-adk 2.15.1, three holds, import ban, weekly audit |
| C2 | The action log covers every side-effecting tool, before any gated agent runs on ADK | Phase 1b |
| C3 | Claude validation, or non-Gemini agents stay on classic | Open: no Anthropic key, and budget (R4/R5) |
| C4 | The full equivalence run per agent before it switches | Open (R6). Provisional pass for Agent A at k = 1 |
| C5 | Run page verified on ADK records | Met, except the outcome-check states (R9, Phase 1b) |
| C6 | ADR amendments approved before Phase 1 implementation | **Open: this review** |

**Proven in Phase 0:**
- equivalence on Agent A (10/10 on both runtimes);
- approvals across processes;
- no duplicate through a crash at four kill points;
- identical requests under strict replay, on both runtimes and across them.

---

## 3. Phase 1a completion (summary)

| Workstream | Result |
|---|---|
| WS0 CI baseline | Lint, types and tests green |
| WS1–WS2 ADK dependency and lock | In the lock, pinned, with holds, a banned-import rule and a weekly audit |
| WS3 Runtime switch | `ADK_RUNTIME_ENABLED`, off by default; refused at both dispatch points and at publish |
| WS4 Migrations | 0005 (replayed usage) and 0006 (ADK sessions); round trip in CI |
| WS5 Replay marker | Replays cost nothing and count against no limit |
| WS6 Evals and replay gate | Finance suites and the grader in `backend/evals`. Strict, network-off replay on both runtimes and across them. Grade must match. |
| WS7 Tool classes | All 21 tools classified in code; test-locked |

**Evidence:**
- CI runs 48523642908 and 48535739526: every job green;
- full suite 1,752 passed;
- no Phase 1a defect found by CI. The three CI-only failures were pre-existing or environment
  differences, all fixed.

**Open from 1a:**
- `evals` must be marked required in branch protection (an admin setting);
- the image size is to be read from the CI summary page.

---

## 4. ADR amendments

### 4.1 Recorded in the ADR files (each "pending Tech Architect sign-off")

| ADR | Amendments |
|---|---|
| ADR-001 | Go with conditions; ADK pinned (2.15.1), with an upgrade procedure; dependency strategy Option A (three holds) |
| ADR-002 | Models through `PlatformLlm`; tools sequential by default; sessions in Postgres; **governance in the adapter, not a plugin**; approvals by tool confirmation; the projector; driver duties |
| ADR-003 | A cheap strict-replay gate before live statistics; k ≥ 3 for sign-off; 15+ cases per lighthouse suite |
| ADR-004 | A canonical digest for strict mode; the cassette format; replays metered at zero cost; opt-in diagnostics |
| ADR-005 | `resume` dispatches per runtime; sweeper recovery; the lease as single writer; Cancel answers "Stop the run instead" |
| ADR-006 | The action log mandatory for side effects on both runtimes; outcome checks as an approval kind; the standard kill points; `verify_hint` for class D |

### 4.2 Proposed since, not yet written into the ADR files

| ADR | Proposed change | Source |
|---|---|---|
| ADR-002 | Concurrency classes P, R and X. A turn runs in parallel only if every call is P. | tool-inventory §1, §6 |
| ADR-003 | `replay-cross` (strict, network off, both directions) is a required CI gate | phase-1a-status |
| ADR-004 | The canonical form masks platform call ids and ignores unsigned Gemini parts. Cassettes are claimed by their first request. | phase-1a-status |
| ADR-005 | `ADK_RUNTIME_ENABLED` is the ADK kill switch. Phase 1b delivers the full scope: interface, queue, sweeper, Cancel (Decision 8). | phase-1a-status; signoff Decision 8 |
| ADR-006 | Class corrections: `write_file` is C-int; add `present_result`, `invoke_agent`, `query_files` (Decision 1). Interim fail-closed (Decision 2, **agreed**). Outcome-check rows guarded by a database trigger (Decision 6). | signoff §2 |

**Recommendation:** sign off 4.1 and 4.2 together. Fold 4.2 into the ADR files in the week
after sign-off, before stage 1 merges, so the ADRs describe what is built.

---

## 5. Readiness and blockers

**Phase 1b readiness: 62%** ([phase-1b-signoff.md](evidence/phase-1b-signoff.md) §5). It
rises to about 90% once the Tech Architect has signed off and reviewed the two inputs.

**Blockers to starting Phase 1b, in priority order:**
1. **Tech Architect sign-off:** the ADR amendments (§4) and Decisions 1, 3, 4, 7, 8 and 9.
2. **Decision 6 (revised):**
   - a trigger in 0008;
   - a Next.js guard before production;
   - outcome checks off until the guard is live.
   - Also confirm with the deploy owner whether `deploy/4-deploy-stack.sh` already runs the
     new stack on the shared production database.
3. **Reviews of the tool inventory (R3) and the spike-code triage (R12).**
4. **Staffing confirmed:** two backend engineers and one frontend engineer, about 5 weeks.
5. *(Needed by week 3)* Product decisions on the outcome-check screen (D1–D5).
6. *(Needed by week 4)* A test environment for the worker.
7. *(Housekeeping)* `evals` marked required.

---

## 6. Decision matrix

What must be done before each milestone:
- **●** blocks it;
- **○** is not required, but should be done first;
- **—** is not relevant.

**The milestones:**
- **Phase 1b start:** stage 1 begins.
- **ADK user rollout:** the first agent runs on ADK for users, Gemini only (Phase 2 for
  ungated agents, Phase 3 for gated).
- **Claude adoption:** agents on Claude models run on ADK. Claude on the classic engine is
  already supported and is not affected.
- **Production adoption:** Phase 1b and ADK behaviour enabled in the production GCP
  environment.

| # | Item | Status | Phase 1b start | ADK user rollout | Claude adoption | Production adoption |
|---|---|---|---|---|---|---|
| 1 | Tech Architect sign-off on the ADR amendments (R1, C6) | Open | ● | ● | ● | ● |
| 2 | Decisions 1, 3–9 (Decision 2 agreed) | Open | ● | ● | ● | ● |
| 3 | Tool inventory (R3) and spike-code triage (R12) reviewed | Open | ● | ● | ● | ● |
| 4 | Staffing for Phase 1b | Open | ● | — | — | — |
| 5 | Confirm whether the new stack runs on the shared production database | Open | ○ | — | — | ● |
| 6 | Outcome-check UX decisions D1–D5 (R2) | Open | ○ (needed by week 3) | ● | ● | ● |
| 7 | **Phase 1b complete:** action log on every side-effecting tool, on both runtimes (R10, C2) | Planned | — | ● | ● | ● |
| 8 | **Outcome-check UI** built and signed off; run page re-checked (R9) | Planned (1b) | — | ● | ● | ● |
| 9 | Recovery and Cancel (ADR-005) in place | Planned (1b) | — | ● | ● | ● |
| 10 | Eval suites at 15+ cases per lighthouse agent (R11) | Open | — | ● (for that agent) | ● | ● |
| 11 | Full equivalence run for the agent, k ≥ 3 (R6, C4) | Open | — | ● | ● (on Claude) | ● |
| 12 | Budget and Anthropic key (R4) | Open | — | ● (R6 needs spend) | ● | ○ |
| 13 | Claude validation: G1/G2, thinking blocks, ids, strict replay (R5, C3) | Open | — | ○ (Gemini-only is allowed) | ● | ○ |
| 14 | Phase 2 adapter hardening: `PlatformTool` rewrite, compiler checks, tripwire plugin, driver | Phase 2 | — | ● | ● | ● |
| 15 | Next.js guard deployed, or Next.js retired (Decision 6) | Planned | — | ○ | — | ● |
| 16 | Run-ownership rule between the two engines on a shared database (signoff §3.5) | Open | — | — | — | ● |
| 17 | Roadmap items in parallel with Phase 1: security items 1–3, the row-level security audit, OpenTelemetry (ADR-010) | Roadmap | — | ○ | — | ● |
| 18 | The worker deployed and operated in production (`EXECUTION_BACKEND=postgres`) | Phase 1b builds it | — | ○ | — | ● |
| 19 | `evals` required in branch protection | Open | ○ | ● | ● | ● |
| 20 | `ADK_RUNTIME_ENABLED` turned on for the target environment only | Off | — | ● (the final act) | ● | ● |

**Reading it:**
- **Phase 1b start** needs only items 1–4. Items 5 and 6 should follow quickly.
- Every later milestone needs Phase 1b complete (7–9).
- **ADK user rollout** also needs the equivalence evidence and Phase 2 (10–14).
- **Claude adoption** adds Claude validation (13).
- **Production** adds the coexistence and operations items (15–18).

---

## 7. Recommendation: when to start Phase 1b

**Start stage 1 immediately after the Tech Architect's sign-off session, provided that session
covers three things.** No further review round is needed.

1. **The ADR amendments and the decisions:** items 1 and 2 of the matrix. They are already
   packaged with recommendations, risks and fallbacks.
2. **The tool inventory and spike-code triage reviews** (R3, R12). Take them in the same
   session, about one extra hour. The first code of stage 2 is built directly from them.
3. **Decision 6, with the deploy owner present** or consulted beforehand. It is a 30-minute
   check: does `deploy/4-deploy-stack.sh` already run the new stack on the shared production
   database?
   - **If not,** nothing changes: the trigger lands in stage 1, and the Next.js guard before
     any production deploy.
   - **If yes,** the guard moves earlier: before the first production deploy that includes
     0008.

**These may follow without delaying stage 1:**
- product's outcome-check decisions (needed by week 3);
- the worker test environment (week 4);
- marking `evals` as required.

**Confirm staffing before the start date.** The 5-week estimate assumes two backend engineers
and one frontend engineer.

**Do not wait** for Claude validation, the full equivalence run, or the budget. They gate ADK
rollout and Claude adoption, not Phase 1b. Phase 1b needs no model spend.

---

## 8. What changed in this package since the sign-off package was pushed

- **Decision 6 is revised.**
  - **Before:** one engine per database, with a migration that refuses to run on a database
    Next.js serves.
  - **Now:** a trigger, a Next.js guard and a setting.
  - **Why:** the repository's production design (`deploy/4-deploy-stack.sh`) runs both apps
    on one shared database, so the first rule would have kept Phase 1b out of production until
    Next.js retires.
- **Corrected:** the sign-off package's statement that no Alembic migration has run on GCP.
  The repository does not record that, so it is now listed as a fact to confirm (item 5 of the
  matrix).
- **The readiness score is unchanged at 62%:** Decision 6 was already counted as open.
