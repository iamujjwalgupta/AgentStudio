# Phase 1 readiness checklist

Date: 2026-12-10.

**Status:**
- **Phase 0:** accepted as **Go with conditions**.
- **Phase 1:** **not started.** Broad implementation waits for a formal start decision.

**Inputs:**
- [phase-0-closeout.md](phase-0-closeout.md): conditions C1–C6 and prerequisites P1–P10;
- the ADR amendments ("Amendments after Phase 0" in ADR-001 to ADR-006);
- [run-page-verification.md](run-page-verification.md);
- [outcome-check-ux-draft.md](outcome-check-ux-draft.md).

**How to read the "Blocking" column:**
- **Blocks start:** must be closed before the formal Phase 1 start decision.
- **Blocks start (by instruction):** the programme asked for it before implementation. It does
  not change the architecture, because a fallback is already decided. It could be moved to its
  real gate without adding architectural risk.
- **Blocks later gate:** must be closed before the named later point, not before start.
- **Non-blocking:** housekeeping, or part of Phase 1 work itself.

**Owners** are the roles suggested in the close-out. Replace them with names at the start meeting.

---

## 1. Decisions recorded (2026-12-10)

| # | Decision | Where it is recorded |
|---|---|---|
| 1 | Accept the ADR amendments as proposed, pending Tech Architect sign-off | Status line and amendments section of ADR-001 to ADR-006 |
| 2 | Governance rules stay in the adapter boundary | ADR-002 §2.6, amendment |
| 3 | Replay usage is metered at zero cost | ADR-004, amendment |
| 4 | Dependency strategy Option A, with the downgraded versions documented | ADR-001, amendment (dependency table) |
| 5 | ADK tool execution is sequential by default until tools are classified for concurrency | ADR-002 §2.4, amendment |
| 6 | The action log is mandatory for every ADK agent with side effects | ADR-006, amendment |

---

## 2. Completed

| Item | Evidence | Closes |
|---|---|---|
| Spikes 1–3: ADK runs the platform's agents through our model layer, tools, approvals and records; pause and resume across processes; no double execution through a crash; deterministic replay on both runtimes; strict cross-runtime replay | spike-1.md, spike-2.md, spike-3.md, phase-0-status.md | G1 (Gemini), G3 (first half), G4–G6 |
| Provisional equivalence for Agent A, k = 1, 10 cases per runtime | equivalence-trial_balance-provisional.md | G7, provisional |
| Close-out package | phase-0-closeout.md | |
| ADR amendments written | ADR-001 to ADR-006 | P1, pending sign-off |
| **Dependency Option A proved in a scratch environment.** Joint resolution anchored to the current lock: 15 packages added; websockets 17.4 → 15.0.1; tenacity 9.2.1 → 9.1.4; OpenTelemetry 1.45.3 → 1.45.2 (and 0.66b3 → 0.66b2). App code imports none of these directly. Full suite: **1705 passed, 3 failed.** The 3 failures are the known pre-existing ones: two unrelated to ADK, and `test_migrate`, which fails because of the Phase 0 spike tables in the test database. | ADR-001, amendment | P2, except the branch commit |
| **Run-page verification on ADK records.** All run states render like classic. Pending outcome checks crash the run page and the inbox (the expected UX gap). | run-page-verification.md | C5 for ungated agents and for approval states; P10 |
| Outcome-check UX and approval flow drafted ("Did this happen?") | outcome-check-ux-draft.md | P4b, draft. Decisions D1–D5 are open. |
| Tool-filled arguments shown to the model, as classic does | ADR-002 §2.3, amendment | P4a |
| Replay metering decided (zero cost) | Decision 3 | P4c (build is Phase 1a) |

---

## 3. Remaining conditions and items

| # | Item | Owner | Effort | Blocking | Notes |
|---|---|---|---|---|---|
| R1 | **Tech Architect sign-off** on the six ADR amendments | Tech Architect | 0.5–1 day of review | **Blocks start** (C6) | The only architecture item still open. After sign-off, the status lines change to "Accepted". |
| R2 | **Outcome-check decisions D1–D5:** "Stop the run instead"; `verify_hint` mandatory; reminder intervals; typed note required on "No"; one inbox | Product + Finance owner | One 1-hour review | **Blocks start** | Decides the `approvals.kind` and API shape built in Phase 1b. The draft has a recommendation for each. |
| R3 | **Tool inventory:** an ADR-006 class (A–D) and a concurrency class for every side-effecting tool | Engineer + Tech Architect | 2–3 days | **Blocks start** | The action log scope (decision 6) and the sequential default (decision 5) both depend on this list. It also sets which tools need a `verify_hint`. |
| R4 | **Budget and Anthropic key.** About $4.10 of the $25 December cap is left. R5 and R6 together need about $7–12. Either raise the cap or schedule them after the January reset. | Programme owner | Admin only | **Blocks start (by instruction)** | `ANTHROPIC_API_KEY` is empty today, so R5 cannot run. |
| R5 | **Claude validation:** G1/G2 on Claude; Agent A's 10 cases on classic and on ADK; thinking blocks and `tool_use` ids; strict replay across runtimes | Engineer | 0.5–1 day, plus about $4–8 | **Blocks start (by instruction).** Its real gate is C3: any non-Gemini agent on ADK. | Uses the existing Phase 0 tooling. If it fails, the fallback is already decided: ADK serves Gemini only and other providers stay on classic. No Phase 1a or 1b item depends on the result. |
| R6 | **Full equivalence run, Agent A:** at least 15 cases, k = 3 per runtime (90 runs); strict replay of each case first (free) | Finance (cases) + engineer (run) | 1–2 days for Finance to write 5 cases; 0.5 day to run; about $3–4 | **Blocks start (by instruction).** Its real gate is C4: Agent A switched to ADK for users. | Agent B's run (about $45) belongs to the gated-agent phase, not here. |
| R7 | **Option A on a branch:** add the pin and `constraint-dependencies` to `pyproject.toml`; `uv lock`; full suite; smoke test one classic and one ADK run | Engineer | 0.5–1 day | Blocks later gate (C1: any ADK code in the app) | Already proved in a scratch environment. The committed version is Phase 1a item 1. |
| R8 | **Security check of the held versions:** websockets 15.0.1, tenacity 9.1.4, OpenTelemetry 1.45.2 | Engineer / security | 0.5 day | Blocks later gate (C1) | If an advisory affects us, Option B (overrides) is the named fallback. |
| R9 | **Outcome-check screen built** (Phase 1b item 4), then rows 9 and 10 of the run-page check re-run | Frontend lead + engineer | About 1–1.5 weeks | Blocks later gate: outcome checks enabled; any gated ADK agent visible to users (rest of C5) | Until then, outcome checks stay off on runs users can see. |
| R10 | **Action log on every side-effecting tool** (C2) | Engineer | Phase 1b item 2 | Blocks later gate: any gated agent on ADK | Scope comes from R3. |
| R11 | **Eval suites to 15+ cases:** A +5 (shared with R6), B +6, C +7 | Finance + engineer | 3–5 days for Finance in total | A's cases: part of R6. B and C: blocks later gate (their equivalence runs). | |
| R12 | **Spike code disposition:** harden `transport.py`, `sessions.py`, `project.py`; rewrite `runtime.py`, `actions.py` against ADR-005; tag the spike commits | Tech Architect | 0.5 day | **Blocks start** | Stops spike code from being treated as production code by default. |
| R13 | **CI environment:** Postgres service, Alembic schema, seeded test workspace with a dummy key, cassette policy | Engineer | 2–3 days | Non-blocking (Phase 1a item 3) | |
| R14 | **Alembic migrations:** `action_log`, `approvals.kind`, `awaiting_outcome_check`, `adk_sessions`, `adk_events` | Engineer | Phase 1b item 3 | Non-blocking (Phase 1 work) | The spike created these tables by hand in the test database only. |
| R15 | **Phase 0 test workspace teardown** | Engineer | 0.5 day | Non-blocking. Do it after R5, R6 and R9. | Drops the four spike tables, after which `test_migrate` passes again. Three runs are left waiting on purpose: `4a7ff3de` (ADK, awaiting approval), `f42263d4` (classic, awaiting approval), `e6c20d84` (ADK, outcome check pending). Keep them for R9's re-check, then decide or stop them. |

---

## 4. What the start decision needs

**Strictly by the close-out conditions,** the start decision needs four items. Each is a
review or a short task, not build work.

| Item | Effort |
|---|---|
| R1 | 0.5–1 day |
| R2 | 1 hour |
| R3 | 2–3 days |
| R12 | 0.5 day |

When these are closed, **no architectural question is open:**
- the runtime, the boundary, governance placement, replay, the execution interface and
  idempotency are all decided and amended;
- the Claude path has a decided fallback;
- every other remaining item is a gate on a later step, and the table names that gate.

**The programme's instruction adds R4–R6** (budget and key, the Claude validation and the full
equivalence run). The R4 key is the long pole; spend only becomes available in January.
Alternatives:
- start Phase 1a when R1–R3 and R12 are closed, and keep R5 and R6 as hard gates on C3 and C4.
  Phase 1a (dependencies, record/replay hardening, CI, the evals core) is runtime-neutral and
  does not depend on either result;
- or wait for R5 and R6 as instructed.

**Suggested sequence to a decision:**
1. **This week:**
   - R1 sign-off, R2 review and R12 (all short);
   - start R3, R7 and R8;
   - Finance starts the 5 extra A cases.
2. **When the key and budget arrive (R4):** R5 and R6, about 1–2 days in total.
3. **Formal Phase 1 start meeting:**
   - review this table;
   - confirm every "Blocks start" row is closed;
   - assign named owners.
