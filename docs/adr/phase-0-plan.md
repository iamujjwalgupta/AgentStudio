# Phase 0 plan: is the ADK thin slice viable?

| | |
|---|---|
| Duration | 2–3 weeks (three spikes in parallel, then two smaller ones) |
| People | 2–3 engineers; Tech Architect for review and the go/no-go decision |
| Where | Branch `spike/adk-thin-slice`, local machine and the test database (`agent_studio_v2`); nothing merges to the main line except reports and code worth keeping |
| Decides | ADR-001 and ADR-002 (go / fallback / stop); confirms ADR-003 to ADR-006 |

## 1. Preparation (days 1–2)

1. **Choose three lighthouse agents** from the local workspace (read-only) and copy them,
   with their skills and connections replaced by test equivalents, into the test database.
   - **Agent A:** no gated actions, one deliverable (thin slice).
   - **Agent B:** at least one gated action (approvals).
   - **Agent C:** a skill and a document input (breadth).
2. **Pin `google-adk`.** Use the newest release at least two weeks old; record its version and
   release notes in the spike report.
3. **A model key per provider** for live checks: Gemini (required) and Claude (required for
   the `PlatformLlm` question). OpenAI is optional.
4. **Write 8–10 rule-graded eval cases per lighthouse agent.** Phase 1 grows these to 15 or
   more.

## 2. The spikes

| Spike | Days | Question | ADRs |
|---|---|---|---|
| **1. ADK thin slice end to end** | 5–7 | Can a published agent run on ADK through our model layer and tool layer, with its results recorded where the screens read them, at acceptable fidelity, cost and latency? | 001, 002 |
| **2. Approval pause and resume across processes** | 4–5 | Can an ADK run stop at a gated action, persist, and resume in another process after a person decides, without the action running twice? | 002, 005, 006 |
| **3. Record/replay and equivalence on both runtimes** | 4–5 | Can recorded model replies drive both runtimes deterministically, and can an eval suite grade both and produce the equivalence report? | 003, 004 |
| 4. ADK skill toolset | 2–3 | Does ADK's skill support load an Agent Skills package (L1–L3) with our tool names, or is the fallback adapter needed? | 007 (later) |
| 5. MCP OAuth | 2–3 | Can `McpToolset` call two real remote MCP servers with per-user OAuth tokens supplied by us? | 008 (later) |

Spikes 4 and 5 inform later ADRs and do not block the go/no-go.

### Spike 1 tasks

1. **Wrap native actions as `PlatformTool`s:** `BaseTool` subclasses whose declaration comes
   from `definitions.json` and whose `run_async` calls `ToolDef.run`. Do this for Agent A's
   tools.
2. **Compile Agent A's published spec to an `LlmAgent`:**
   - instruction from `app/export/prompt.py`'s `build_system_prompt`;
   - tools: the `PlatformTool`s plus `present_result`.
3. **Write `PlatformLlm(BaseLlm)`** that converts ADK's request (contents, system instruction,
   function declarations) into the platform's message shape and calls `model_step`. It converts
   the `StepOut` back into ADK's response (content parts, function calls, usage). Gemini first,
   then Claude.
4. **Run Agent A through ADK's `Runner`** with the session in Postgres (spike-quality is fine:
   ADK's `DatabaseSessionService` on the test database, or an in-memory service plus a dump).
5. **Project the events into `run_steps`, `usage_events` and `deliverables`,** then open the
   run in the run page (screen check on the test database).
6. **Run the same inputs on classic and ADK** five times each on Gemini and five on Claude.
   Record tools called, deliverable shape, steps, tokens, cost and wall time.

### Spike 2 tasks

1. **Gate Agent B's action** through tool confirmation (`require_confirmation`, or the
   `adk_request_confirmation` flow) with the session persisted in Postgres.
2. **Run until paused,** write an `approvals` row, and **end the process.**
3. **Decide** through `POST /api/approvals/{id}` in a new process, and resume the session with
   the confirmation response:
   - approve → the tool runs once;
   - reject → the reviewer's note reaches the model.
4. **Repeat with the fallback:** a long-running function tool completed by the platform.
5. **Add a minimal `action_log`** (intended / done) around the gated tool. Kill the process:
   - before *intended*;
   - between *intended* and *done*;
   - after *done*.

   Check the outcome in each case.

### Spike 3 tasks

1. **Record:** a minimal recorder below `model_step` writes a cassette from a live classic run
   of Agent A.
2. **Replay on classic** with the network disabled; compare `run_steps`, usage and deliverables
   with the recorded run (must be identical).
3. **Record an ADK run** of Agent A, then **replay it on ADK** with the network disabled (must
   be identical in projection).
4. **Grade both runtimes** with Agent A's 8–10 cases. Produce the first equivalence report in
   ADR-003's format, from five live runs per runtime.

## 3. Go / no-go criteria for the ADK thin slice

**Go** requires every item below. A **fallback** applies when an item fails but its named
fallback passes. **Stop** applies when an item fails with no workable fallback.

| # | Criterion | Measure | Fallback if it fails |
|---|---|---|---|
| G1 | Agent A completes on ADK on Gemini **and** Claude | 5/5 runs per provider complete with a deliverable of the declared shape | Gemini-only `adk` agents for now; others stay classic (weakens ADR-002, does not stop) |
| G2 | `PlatformLlm` carries tool calls, parallel tool calls and usage for both providers | No lost or malformed tool calls in 20 runs; tokens within ±2% of the provider's figures | ADK's native Gemini model for Gemini agents, with metering in the plugin |
| G3 | The projection is deterministic and the run page reads correctly | The same ADK event stream gives identical `run_steps` twice; screen check passes | Stop if the run page needs a new data model (breaks the "screens unchanged" promise) |
| G4 | A gated action pauses, persists, and resumes in another process; approve runs once, reject passes the note | All Spike 2 cases pass with one mechanism | The long-running-tool fallback; stop if neither works |
| G5 | No action runs twice across the three kill points | 3/3 kill points behave per ADR-006 | None: required of any runtime (fix in design, not by fallback) |
| G6 | Replay is deterministic on both runtimes | Identical projections from cassettes with the network off | Classic-only replay; ADK accepted on live evals only (weaker CI) |
| G7 | Equivalence on Agent A within ADR-003's tolerances | Hard invariants 100%; success ≥ classic − 5 pp; cost ≤ +20%; median latency ≤ +30% | If cost or latency fails: profile ADK's added turns and instruction; re-test once; then decide |
| G8 | The adapter stays an adapter | Spike code needs no change outside `app/adk/` except `ToolDef` wrapping and a recorder hook | Stop if ADK forces changes to the control plane's contracts |

**Decision rules.**
- **Go:** G1–G8 pass, or pass on their fallbacks with the Tech Architect's agreement.
- **Fallback path:** G1/G2 pass on Gemini only. Proceed with ADK for Gemini agents and revisit
  the other providers at Phase 3.
- **Stop:** G3, G4 or G8 fail without a workable fallback. Take ADR-001 §7's alternative
  (classic kept as the kernel; Agent Skills, MCP and A2A adopted at the platform layer). That
  path is planned in a revision 3 of the roadmap.

## 4. Spike report template

Each spike ends with `docs/adr/evidence/spike-N.md`:
- **Question, and answer:** yes, no, or partly.
- **Versions:** ADK, SDKs and models used.
- **What was built:** the code kept and where.
- **Measurements against the criteria above,** with the raw numbers.
- **Surprises:** anything that contradicts an ADR's assumption.
- **Recommendation:** go, fallback or stop, and the ADR changes it implies.

## 5. Ground rules during Phase 0

- Writes only to the test database, cleaned afterwards (including `audit_events`).
- The real local database is read only to choose and copy lighthouse agents.
- No production deployment, and no change to the main line's behaviour.
- Model spend is capped per spike (a workspace usage limit on the test workspace).
- Spike code is not production code. What is worth keeping is rewritten with tests in
  Phase 1/2.
