# Phase 0 close-out package

Date: 2026-12-10. Status: Phase 0 accepted as **Go with conditions**; this package is the
working recommendation. Phase 1 has **not** started.

Evidence:
- [spike-1.md](spike-1.md), [spike-2.md](spike-2.md), [spike-3.md](spike-3.md);
- [phase-0-status.md](phase-0-status.md);
- [equivalence-trial_balance-provisional.md](equivalence-trial_balance-provisional.md).

Follow-up, also 2026-12-10:
- [phase-1-readiness.md](phase-1-readiness.md): the programme's six decisions, and what is
  done and left before the Phase 1 start decision;
- [run-page-verification.md](run-page-verification.md): §5.3, done;
- [outcome-check-ux-draft.md](outcome-check-ux-draft.md): P4b, drafted.

Code is on `agent_studio_og_latest_code_v2`: commits `0d3de9d`, `705d52f`, `4c762de`, `3d707fa`,
`da18010`.

---

## 1. Final recommendation: **Go, with conditions**

**Why Go:**
- No go/no-go criterion failed, and no stop condition applies.
- **Proven on Gemini:**
  - ADK runs the platform's agents through our own model layer, tools, approvals and records;
  - approvals pause and resume across processes;
  - no action runs twice through a crash;
  - runs replay deterministically on both runtimes.
- **Fidelity:** given the same model replies, ADK sends the same requests as classic and records
  the same results.

**Why not unconditional:**
- Three items are unproven: Claude, the full equivalence run, and the run page on ADK records.
- One packaging decision (§4) must be made before ADK code joins the app's dependencies.

| # | Condition | Must be met before |
|---|---|---|
| C1 | A dependency strategy is chosen and the app's full suite is green with ADK in the lock (§4). | Any ADK code outside the spike venv |
| C2 | The action log (ADR-006) covers every side-effecting tool. | Any **gated** agent runs on ADK |
| C3 | Claude validation (G1/G2) passes, or non-Gemini agents stay on classic (the plan's fallback path). | Any non-Gemini agent runs on ADK |
| C4 | The full equivalence run passes for that agent (ADR-003 bar). | Any agent is switched to ADK for users |
| C5 | Run-page verification on ADK records passes (§5.3). | Any ADK run is visible to users |
| C6 | The ADR amendments in §2 are approved. | Phase 1 implementation starts |

---

## 2. Updated ADR recommendations

Nothing in Phase 0 reverses an ADR. All six should be accepted, with the amendments below.

### ADR-001: ADK as the agent kernel. **Accept**
- Proven on Gemini. The Claude half is still open: C3 applies, and the plan's fallback path
  covers it.
- **Add:** ADK is pinned to an exact version. Upgrades go through the recorded suites, then the
  strict cross-runtime replay (ADR-004).

### ADR-002: The ADK integration boundary. **Accept, amended**

| Section | Amendment | Evidence |
|---|---|---|
| §2.3 Models | `PlatformLlm` strips ADK's identity sentence. The instruction is a callable, which bypasses ADK's `{var}` templating that breaks on braces. Gemini parts go back as received. | Spike 1 |
| §2.3 Models | **Arguments a tool fills in are shown to the model filled in, as classic does.** The adapter reads them from the step. Whether either runtime should keep doing this is a product decision. | Spike 3, surprise 2 |
| §2.4 Tools | **One tool call at a time per run,** until each tool has a concurrency class. ADK runs parallel calls concurrently; classic runs them in order. | Spike 1 |
| §2.5 Sessions | `PlatformSessionService` is viable (about 100 lines). **Remove the `DatabaseSessionService` fallback.** Its tables come from Alembic. ADK's session store has no optimistic concurrency, so **one writer per run is a requirement,** guaranteed by the run lease (ADR-005). | Spike 2 |
| §2.6 Governance | The spike applied every rule (limits, metering, budget grace step, gating, DLP) from `PlatformLlm`, `PlatformTool` and the driver, with no ADK plugin. It worked. **Decide:** keep the rules in the adapter (recommended: fewer moving parts, and the gate needs the call id and writes the approval row), or move them into a plugin as written. | Spikes 1–2 |
| §2.7 Approvals | A **resumable `App` is required.** Tool confirmation is primary; the long-running tool is a proven fallback. The gate lives in `PlatformTool`. ADK's decision is **checked against the platform's approval row,** which stays authoritative. There are two dispatch points: `advance()` and `resume_after_approvals`. | Spike 2 |
| §2.8 Projector | The step records a tool's arguments as the tool left them (`_step.input`). The projector is the only writer of `run_steps`. | Spike 1 |
| New | **End-of-turn checks are driver duties,** sent as user turns. | Spike 1 |
| New | **Driver state** (failure counters, notes, grace step) is a typed, JSONB-safe record per run that survives a pause. Raw strings broke JSONB on NUL. | Spikes 2–3 |

### ADR-003: Eval-based equivalence. **Accept, amended**
- **Add a cheap gate before live statistics.** A cassette replayed strictly on the other runtime
  proves "same replies in, same requests and records out". It runs in CI, offline, in about
  2–3 minutes per agent. It complements live statistics and does not replace them.
- **Single runs vary:** A01 scored 8 to 13 out of 13 across five recordings of the same spec.
  Keep k ≥ 3 for sign-off.
- **Suite sizes:** each lighthouse agent needs **at least 15 cases.** Today A has 10, B has 9 and
  C has 8.

### ADR-004: Model record/replay. **Accept, amended**

| Section | Amendment |
|---|---|
| §2.3 Matching | Strict mode compares a **canonical digest** of the request. It masks UUIDs, drops provider call ids and normalises the base64 alphabet. It works **across runtimes**, so delete "exact matching is not the default because the runtimes' requests differ". |
| §2.4 Cassette | Keep both `digest` and `canonical`, plus `runtime` and `case`. **Replay must preserve object identity** between a tool call's input and its provider parts, or the replayed history differs from the live one. |
| §2.4 Cassette | Opt-in diagnostics (`MODEL_SEEN`, or `full`) capture replayed requests to a side file. They are for test data only and never enter the cassette. |
| New | **Replayed usage is metered** today, against the workspace's caps. **Decide:** meter replays at zero cost, or to a separate meter. Recommended: zero cost, flagged as replayed. |
| §6 Evidence | Met (Spike 3). |

### ADR-005: Execution interface and queue. **Accept, amended**
- **Resume is per runtime:** the interface's `resume(run)` dispatches on the run's runtime.
- **Recovery:** the sweeper claims an expired lease, then calls the runtime's `resume`. This was
  tested with `app.adk.runtime.recover`.
- **The lease is the single-writer guarantee** that ADK's session store lacks (see ADR-002 §2.5).

### ADR-006: Idempotency and uncertain outcomes. **Accept, amended**
- **The action log is mandatory on ADK, not hardening.**
  - On resume, ADK re-executes confirmed calls at least once.
  - Parallel confirmations are saved as one event, so a crash re-runs the whole batch.
- **Outcome checks:**
  - add the `approvals.kind` column and the `awaiting_outcome_check` status, as written;
  - outcome checks must **pause without raising** (the spike's exception pause works but ADK
    logs it as a node failure);
  - the inbox needs "Did this happen?" wording. Today an outcome check would show as an
    ordinary approval.
- **Kill points:** the four tested kill points (before *intended*, after *intended*, after
  execute, after *done*) become the standard kill-test set.

---

## 3. Phase 1 prerequisites

To settle **before** Phase 1 implementation starts:

| # | Prerequisite | Owner (suggested) |
|---|---|---|
| P1 | Approve the ADR amendments (§2), including the governance-placement decision (ADR-002 §2.6). | Tech Architect |
| P2 | Choose the dependency strategy (§4) and prove it on a branch: lock updated, full suite green, smoke run on both runtimes. | Tech Architect + one engineer |
| P3 | Budget for the remaining validation (§5): about $4–8 for Claude and about $3–4 for Agent A's equivalence. December has about $4.10 left of the $25 cap, so raise the cap or schedule this in January. Put an **Anthropic key** in the test workspace. | Programme owner |
| P4 | **Product decisions:** (a) show tool-filled arguments to the model, or not; (b) the wording and screen for outcome checks; (c) replay metering. | Product + Finance owner |
| P5 | **Tool inventory:** an ADR-006 class (A–D) and a concurrency class for every side-effecting tool. | Engineer + Tech Architect |
| P6 | **Eval suites:** grow each lighthouse suite to at least 15 cases (A +5, B +6, C +7), owned by Finance. | Finance + engineer |
| P7 | **Spike code disposition:** spike code is not production code. Decide, file by file, whether to harden or rewrite. Recommended: harden `transport.py`, `sessions.py` and `project.py`; rewrite `runtime.py` and `actions.py` against the ADR-005 interface. Tag the spike commits. | Tech Architect |
| P8 | **CI environment:** a Postgres service, the Alembic schema, a seeded test workspace with a dummy provider key, and the cassette policy (test data only, in the repository). | Engineer |
| P9 | **Phase 0 test workspace:** keep it until C3–C5 are done, then tear it down. The four spike tables make `test_migrate` fail until teardown. | Engineer |
| P10 | Run-page verification on ADK records (§5.3), or a scheduled date for it. | Frontend lead |

---

## 4. Dependency strategy for ADK

### The conflict, measured on 2026-12-10

I resolved the app together with `google-adk==2.15.1` into a scratch file, without changing
`pyproject.toml` or `uv.lock`. **A joint resolution exists.**

| Package | App lock | With ADK | Who constrains it | Used by the app for |
|---|---|---|---|---|
| websockets | 17.4 | **15.0.1** | ADK: `>=15.0.1,<16` | Not imported by app code. It is uvicorn's WebSocket protocol support and a dependency of langgraph-sdk and langsmith. The app has no WebSocket endpoints. |
| tenacity | 9.2.1 | **9.1.4** | google-genai (via ADK): `<9.2.0` | Not imported by app code; used by langchain-core. |
| opentelemetry-api/-sdk/exporters | 1.45.3 | **1.45.2** (semantic conventions 0.66b3 → 0.66b2) | ADK: `<=1.45.2` | fastapi and langfuse tracing. |

- **New packages:** ADK adds 15: google-adk, google-genai, google-auth, authlib, joserfc,
  jsonschema (with referencing, rpds-py and jsonschema-specifications), pyasn1,
  pyasn1-modules, aiosqlite, graphviz, watchdog and attrs. Several of these (aiosqlite,
  graphviz, watchdog) serve ADK's developer tools, not our runtime.
- **No direct app dependency is affected.** Every conflict is transitive.

### Options

| Option | How | For | Against |
|---|---|---|---|
| **A. Accept the downgrades** (recommended) | Add `google-adk==2.15.1` to the app. Record the three caps as explicit constraints (`[tool.uv] constraint-dependencies`) with a comment naming ADK as the reason. | Resolves today; nothing the app imports directly moves; one environment and one image; ADK runs on versions its maintainers test. | websockets goes back two majors. We hold three packages back until ADK lifts its caps. Security fixes in newer websockets would need a check. |
| **B. Override ADK's caps** | `[tool.uv] override-dependencies` keeps websockets 17.4, tenacity 9.2.1 and OTel 1.45.3. | The app keeps current versions. | ADK runs on combinations it does not test (google-genai's retry code uses tenacity). Problems would surface at run time, not install time. |
| **C. ADK as an optional extra with a forked resolution** | Put ADK in an `adk` extra and declare `[tool.uv] conflicts` so uv resolves two forks. | Images without ADK keep current versions. | Two dependency sets and two images to test. The runtime is chosen per agent, so production needs the ADK image anyway; the fork buys little. |
| **D. ADK in a separate service** | The ADK runtime runs in its own process or container and calls the platform. | Full isolation. | Breaks ADR-002's in-process design: `PlatformLlm` and `PlatformTool` call `model_step` and `ToolDef.run` directly. This would be an RPC redesign. **Not recommended.** |
| **E. Stay in the spike venv** | Keep the status quo. | Zero risk to the app. | Not shippable; for Phase 0 only. |

### Recommendation

**Option A, with Option B as the named fallback.**

**Steps on a branch (P2):**
1. Add the pin and the constraints.
2. Run `uv lock` and the full suite.
3. Smoke-test one classic run and one ADK run.
4. Check the three downgraded packages against security advisories.

**Ongoing:**
- Watch ADK releases. When it lifts the websockets and OTel caps, drop the constraints.
- Go to Option B only if a security advisory or a needed feature requires a newer websockets.
  Even then, the strict cross-runtime replay and the ADK suites must pass first.
- Upgrade ADK deliberately: bump the pin, run the recorded suites, run the strict replay on both
  runtimes, then run a live equivalence sample.

---

## 5. Remaining unproven items

### 5.1 Anthropic/Claude validation (G1/G2)
- **Not run, for lack of a key.**
- **What to run:**
  - Agent A's 10 cases on Claude, on classic and on the ADK twin.
  - **G2** on Claude: tool calls and parallel tool calls carried intact, and tokens within ±2%
    of the provider's figures. Claude makes parallel calls more often than Gemini, so the
    one-call-at-a-time rule (ADR-002 §2.4) gets a real test.
  - Claude's own wire details through `PlatformLlm`: thinking blocks and their signatures, and
    `tool_use` ids. These are the Claude counterparts of the Gemini details Spike 3 found.
  - One recording per runtime, replayed strictly across runtimes, to extend G6 to Claude.
- **Cost:** about $4–8 for 20 runs at the platform's claude-sonnet-5 rate ($2 per million tokens
  in, $10 out). Agent A uses about 152k tokens in and 6k out per run, and caching lowers the
  cost.
- **Needs:** P3.
- **If it fails:** the plan's fallback path. ADK serves Gemini agents only; other providers stay
  on classic and are revisited in Phase 3.

### 5.2 Full equivalence run (G7)
- **Today:** a provisional pass on k = 1 (10 cases per runtime).
- **To sign off Agent A:**
  - at least 15 cases, k = 3 per runtime, so 90 runs;
  - about $3–4 at Agent A's Gemini Flash cost (about $0.035 per run);
  - needs P6 (5 more cases).
- **First,** run the strict cross-runtime replay of each case (free) so that any difference is
  found before money is spent.
- **Agent B** (gemini-2.5-pro, about $0.50 per run) costs about $45 for the same design.
  - Budget it for the gated-agent phase, not now.
- **Agent C:** cost to be measured.

### 5.3 Run-page verification on ADK-generated records (G3, second half)
- **What is proven:** the projector writes `run_steps` identical to classic's rows, both from the
  live events and when re-projected. That is the data the screens read.
- **What is not proven:** that the screens render them correctly.
- **What to check,** with an ADK run and its classic twin side by side on the React run page:
  1. a completed run: timeline, tool steps, inputs and outputs, deliverable, files, cost and
     tokens;
  2. a run awaiting approval: the pending step, the approval card, the inbox entry;
  3. a rejected approval: the note shown, and the run's continuation;
  4. a resumed run after approval;
  5. a recovered run after a crash, including an **outcome check.** This is a known gap: the
     inbox has no "did this happen?" wording yet (P4b);
  6. the result spec: figures, tables, actions.
- **Records available:** the Phase 0 workspace already holds ADK runs of every kind (Spike 2
  run ids are listed in spike-2.md).
- **How:** by a person on the running frontend. Or, so as not to disturb the dev servers you
  run, from a scratch copy on another port.

---

## 6. Proposed Phase 1 sequence, based on the spike results

### What the spikes changed in the roadmap

| Roadmap assumption | What the spikes showed | Effect |
|---|---|---|
| Record/replay (initiative 1) is Phase 1's first build, from scratch | The seam exists and is tested (`transport.py`, 10 tests); replay works on both runtimes and across them | **Smaller.** Harden and wire into CI, rather than build. |
| The ADK thin slice is Phase 2 | It runs Agent A at 10/10, and `PlatformSessionService` works | **Earlier.** Ungated agents can follow once the dependencies and CI are in. |
| Approvals on ADK are Phase 3 and risky | Both mechanisms are proven across processes, with crash safety | **Lower risk.** Approvals stay behind the action log, which is now the true gate. |
| Idempotency is hardening | ADK itself re-executes confirmed calls | **On the critical path** for gated agents. |
| Requests differ between runtimes | They are identical after canonicalisation | Strict cross-runtime replay becomes a **CI equivalence gate.** |
| (Not in the roadmap) | Dependency conflict, driver state, per-tool concurrency, outcome-check screen | **New Phase 1 items.** |

### Proposed sequence

**Step 0. Decisions, about 1 week, before any code.**
P1–P10 above, especially:
- the ADR amendments;
- the dependency strategy proved on a branch;
- the tool inventory;
- the budget and the Anthropic key.

Claude validation (5.1) and Agent A's full equivalence (5.2) run here or in parallel. They use
the existing Phase 0 tooling and spend only on model calls.

**Phase 1a. Safety net, about 2–3 weeks.**
1. **Dependencies (C1):** ADK in the lock, pinned, with the constraints.
2. **Record/replay hardened:** zero-cost metering for replays, the cassette policy, and
   production refusal already in place.
3. **CI:** recorded suites for the lighthouse agents (15+ cases) on classic, plus a strict
   cross-runtime replay job.
4. **Evals framework core,** built from the Phase 0 grader and report (`grade.py`,
   `equivalence.py`).

**Phase 1b. Execution and safety, about 4–5 weeks** (the original initiative 3, re-cut).
1. **The ADR-005 interface:** `start`/`resume`/`cancel` dispatching per runtime; the Postgres
   queue and worker; the lease as single writer; Cancel.
2. **The ADR-006 action log on both runtimes** for every side-effecting tool, from the P5
   inventory.
3. **Alembic migrations:** `action_log`, `approvals.kind`, the `awaiting_outcome_check` status,
   `adk_sessions` and `adk_events`.
4. **Outcome checks end to end,** including the inbox screen (P4b).
5. **Kill tests at the four standard kill points,** on classic first.

**In parallel, unchanged from the roadmap:**
- security items 1–3 and the row-level security audit;
- OpenTelemetry on the shared layers (needs ADR-010).

**Phase 2. ADK for ungated agents, about 3–4 weeks** (shorter than planned, since much of it
exists).
1. Harden or rewrite the spike adapter (P7):
   - `PlatformLlm`, `PlatformTool`, the compiler, the projector, `PlatformSessionService`;
   - the typed driver state;
   - the per-tool concurrency classes;
   - the governance placement chosen in P1.
2. Run-page verification on ADK records (C5).
3. Ungated lighthouse agents (Agent A) on ADK behind the flag. Equivalence: strict replay plus
   live k = 3 (C4).
4. The Claude path, if 5.1 passed. Otherwise Gemini-only, per the fallback path.

**Phase 3. Gated agents on ADK, about 4–5 weeks.**
1. Productionise the Spike 2 approval path on the ADR-005 interface: tool confirmation as
   primary, plus outcome checks.
2. Agents B and C on ADK. Their equivalence runs (about $45 for B) are budgeted here.
3. The remaining roadmap items for this phase (skill packages, minimal platform policy, security
   items 5–6) follow, as planned.

**Phases 4–6** (MCP, ADK as default, identity) are unchanged in content. They may start earlier,
using the time saved in Phases 1–2.

**Critical path:**
Step 0 (dependencies) → 1a (CI with strict replay) → 1b (action log + interface) → Phase 2
(ungated on ADK) → Phase 3 (gated on ADK).

Phase 2's adapter hardening can start once 1a is done, because ungated agents do not depend on
1b's action log. It must finish behind 1b's interface.

---

## Spend to date

- **Real provider spend:** about $20.90 of the $25 December cap.
- **On 2026-12-10:** $0.71. That covered six A01 recordings ($0.21) and one live B08 run on
  gemini-2.5-pro ($0.50).

All other Phase 0 runs were replays or scripted, with no provider spend.
