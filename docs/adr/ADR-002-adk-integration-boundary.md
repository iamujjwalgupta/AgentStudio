# ADR-002: The ADK integration boundary

| | |
|---|---|
| Status | Proposed, amended after Phase 0: accepted by the programme 2026-12-10, Tech Architect sign-off pending |
| Decides | Where ADK stops and the platform starts: agent definitions, model access, tools, sessions, governance hooks, approvals, and how an agent chooses its runtime |
| Depends on | ADR-001; validated by Spikes 1 and 2 |

## 1. Context

The platform's contracts must not change: API routes and answers, the records screens read,
approval semantics, audit entries, and published agent versions (roadmap §1, rules 1–2).

The relevant parts of today's code:
- **Agent definitions** are versioned specs (`agents.draft_spec`, `agent_versions.spec`).
- **Model calls** go through `model_step` (`app/llm/step.py:270`), which returns `StepOut`
  (`app/llm/calls.py:33`). That call path holds:
  - the five providers;
  - the workspace AI key;
  - retries, metering and limits;
  - prompt caching.
- **Tools** are registered actions run as `ToolDef.run(input, ToolContext)`
  (`app/tools/registry.py`). Their declarations come from `definitions.json`.
- **Approvals pause a run** by inserting into `approvals` and setting the run's status to
  `awaiting_approval` (`orchestrator.py:632`, `:728`). Exactly one caller resumes it
  (`orchestrator.py:771`).

## 2. Decision (recommended)

### 2.1 One package

Only `app/adk/` imports `google.adk`. The control plane calls it through the runtime interface
of ADR-005. ADK is pinned to one version; an upgrade requires green evals (ADR-003).

```
app/adk/
  runtime.py      AdkRuntime: execute(run, ctx) / resume(run, decision, ctx)   (ADR-005 interface)
  compile.py      spec → LlmAgent / workflow agents
  llm.py          PlatformLlm(BaseLlm) over app.llm.model_step
  tools.py        PlatformTool(BaseTool) over app.tools.registry
  sessions.py     PlatformSessionService(BaseSessionService) on our Postgres
  plugin.py       PlatformGovernancePlugin(BasePlugin)
  project.py      ADK Event → run_steps, usage_events, approvals, deliverables
```

### 2.2 Agent definitions: specs, compiled at run time

- A published spec is compiled to an ADK agent **at run start**, never stored as ADK code.
- **Instruction:** `build_system_prompt` (the same text classic uses), so prompts do not drift
  between runtimes.
- **Tools:** the granted actions as `PlatformTool`s, plus the runtime's own (`present_result`,
  skill tools, later MCP toolsets).
- **Teams** (roadmap slice C): `strategy: parallel | sequential | router` compiles to
  `ParallelAgent`, `SequentialAgent`, or an `LlmAgent` with sub-agents and agent tools.
- **The runtime choice:** `spec.runtime: "classic" | "adk"`.
  - It is optional and absent means `classic`, so existing versions are untouched.
  - It is set at publish; the builder shows it to admins.
  - Changing it means publishing a new version.

### 2.3 Models: `PlatformLlm` over the existing gateway

- A `BaseLlm` subclass whose `generate_content_async(llm_request)` converts ADK's request
  into the platform's message shape and calls `model_step`:
  - contents and system instruction → messages;
  - function declarations → tools.
- It converts `StepOut` back to ADK's response:
  - content parts;
  - function calls with their ids;
  - usage.
- **It keeps** the five providers, the workspace key, Flash-to-Pro step-up, retries,
  caching, cost metering and usage limits, plus record/replay (ADR-004, which hooks below
  `model_step`, so both runtimes are covered by one recorder).
- **Streaming** is not required for the thin slice; the run page reads steps as they are
  projected.

### 2.4 Tools: `PlatformTool` over the registry

- A `BaseTool` subclass per granted action:
  - its declaration is built from `definitions.json`;
  - its `run_async(args, tool_context)` builds a `ToolContext` and calls `ToolDef.run`
    through the **shared tool execution layer**, which also does the action log (ADR-006),
    tracing and audit.
- The same action code, connection handling and SSRF checks run on both runtimes.

### 2.5 Sessions: our Postgres, our schema

- A `PlatformSessionService` implementing ADK's session interface:
  - stores sessions and events in **platform tables created by Alembic**, keyed by `run_id`
    (and `chat_id` for conversations);
  - events are kept as JSONB, linked to the run.
- ADK's `DatabaseSessionService` (its own tables, created on first use) is the **fallback**,
  in a separate schema, if Spike 2 shows the interface is too unstable to implement.

### 2.6 Governance: one plugin over existing rules

`PlatformGovernancePlugin` applies to every agent and sub-agent in a run:

| Hook | Calls |
|---|---|
| before run | budget check (`run_start.budget_check`), rate limit |
| before model | step budget (`maxSteps`), usage limits (`assert_within_limits`), DLP on input |
| after model | metering (`record_usage`) if not already metered by `PlatformLlm` |
| before tool | allow-list (granted tools only), approval gate decision (`effective_gate`), DLP on arguments for outbound tools |
| after tool | DLP on tool output (`apply_dlp`), size cap (`safe_trim_tool_output`) |

The rules stay plain Python in `app/engine/`; the plugin only calls them.

### 2.7 Approvals: platform record, ADK pause

1. **Pause.** The plugin's before-tool hook finds a gated action and requests ADK tool
   confirmation. The projector writes the `approvals` row, exactly as classic does today, and
   sets the run to `awaiting_approval`. The run's task ends.
2. **Decide.** The existing `POST /api/approvals/{id}` route records the decision, unchanged.
3. **Resume.** It asks the executor (ADR-005) to resume the run. `AdkRuntime.resume` loads the
   session and sends the confirmation response:
   - **approved** → the tool runs once (ADR-006);
   - **rejected** → the tool returns the reviewer's note as its result, as classic does.
4. **Fallback** (if Spike 2 rejects tool confirmation): the gated `PlatformTool` behaves as a
   long-running tool returning "pending", and the platform completes it on resume.

### 2.8 The event projector

- The projector maps ADK events to the platform's records:

  | ADK event | Platform record |
  |---|---|
  | Model turn | a `model` step, with its usage |
  | Function call and response | a `tool` step |
  | Confirmation request | an `approval` step and its row |
  | Final response | the run's output |
  | `present_result` | a `deliverables` row |

- It is the **only** writer of run records for `adk` runs.
- It is **deterministic**: the same event stream gives the same records (G3), which is what
  the exact comparisons in ADR-003 rely on.

## 3. Alternatives considered

| Topic | Alternative | Why not (now) |
|---|---|---|
| Agent definitions | Generate ADK code per agent and store it (code-first, like the concept note's examples) | Builders are not engineers; versions, diffs and publishing already govern specs; code generation adds a second source of truth |
| Model access | ADK's Gemini model plus LiteLLM for others | Loses the workspace AI key, per-workspace connections, metering and our retries; LiteLLM adds friction (concept note §9.6). Kept as the G2 fallback for Gemini only |
| Tools | ADK `FunctionTool` from Python signatures | Our actions have dynamic, data-driven schemas (`definitions.json`) and need the shared layer (idempotency, audit); `BaseTool` subclasses keep one execution path |
| Sessions | ADK's `DatabaseSessionService` | Creates its own tables on first use (outside Alembic); schema churn across ADK versions; fallback only |
| Sessions | In-memory sessions, rebuilt from `run_steps` on resume | Lossy (ADK's event detail is richer); rejected after Spike 2 unless the session interface fails |
| Governance | Per-agent callbacks set by the compiler | Must be re-attached to every sub-agent; the plugin is global per run. Fallback if plugins miss sub-agent calls (assumption A5) |
| Runtime choice | A workspace-wide switch | Too coarse; per-version choice lets agents move one by one and roll back by republishing |

## 4. Consequences

**Positive.**
- The screens, APIs, approvals and audit are unchanged.
- The gateway, tools, rules and recorder are shared, so they are not duplicated.
- An agent rolls back by republishing.

**Negative.**
- `PlatformLlm` must track ADK's request and response types (Gemini-shaped) and translate them
  per provider.
- The projector is new code on the critical path.
- A custom session service follows ADK's session interface across upgrades.

## 5. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Translation errors in `PlatformLlm` (parallel calls, call ids, usage) | Spike 1 (G2); provider matrix tests with recorded cassettes (ADR-004) |
| Plugin hooks miss sub-agent or tool calls | Spike 1/2 check; per-agent callbacks as fallback |
| Tool confirmation unusable across processes | Spike 2 (G4); long-running tool fallback |
| ADK's session interface changes between versions | Pinned version; contract tests on the session service; ADK's own service as fallback |
| Projection drifts from classic's step semantics | The same step kinds and titles as classic; screen checks; exact projection tests (ADR-003) |

## 6. Evidence required for acceptance

| Phase 0 result | Covers |
|---|---|
| Spike 1: G1, G2, G3, G8 | `PlatformLlm`, `PlatformTool`, the projector, the boundary |
| Spike 2: G4 | The approval mechanism chosen |
| Session approach confirmed (ours or ADK's) | §2.5 |

## 7. Tech Architect sign-off questions

1. **Definitions:** do you accept specs compiled at run time as the system of record, rather
   than ADK code, as a deliberate departure from the concept note?
2. **Models:** do you accept `PlatformLlm` as the only model path (no LiteLLM)? If Spike 1
   shows Claude/OpenAI translation is too costly, is "ADK for Gemini agents only, for now"
   acceptable?
3. **Sessions:** do you prefer our own session tables (managed by Alembic) over ADK's
   `DatabaseSessionService`, given the maintenance trade-off?
4. **Approvals:** do you accept tool confirmation (experimental) as the primary pause
   mechanism, with the long-running tool as fallback? Or should the fallback be primary for
   stability?
5. **Runtime choice:** per agent version, set at publish, visible to admins only. Should
   builders see it, and who may publish an `adk` version during the migration?
6. **Pinning:** what is the upgrade policy for ADK? For example, a quarterly review, upgrades
   gated on full eval suites, and security patches fast-tracked.

## Amendments after Phase 0

Accepted by the programme on 2026-12-10, **pending Tech Architect sign-off**. Evidence: `evidence/phase-0-closeout.md` and the spike reports it links.

1. **§2.3 Models:**
   - `PlatformLlm` strips ADK's identity sentence.
   - The instruction is a callable, so ADK's `{var}` templating is bypassed.
   - Gemini parts go back as received.
   - Arguments a tool filled in (for example `present_result`'s figures) are shown to the model filled in, as classic does.
2. **§2.4 Tools: sequential by default.** ADK runs a model's parallel calls concurrently; the adapter runs one tool call at a time per run until each tool has a concurrency class. A tool may run concurrently only once it is classified as safe to.
3. **§2.5 Sessions:**
   - `PlatformSessionService` is adopted. The `DatabaseSessionService` fallback is removed.
   - Its tables (`adk_sessions`, `adk_events`) are created by Alembic.
   - ADK's session store has no optimistic concurrency, so **one writer per run is a requirement,** guaranteed by the run lease (ADR-005).
4. **§2.6 Governance: in the adapter boundary, not an ADK plugin.**
   - `PlatformLlm`, `PlatformTool` and the driver call the existing rules: limits, metering, the budget grace step, the gate decision, DLP and size caps.
   - The rules stay plain Python in `app/engine/`.
   - Reason: fewer moving parts, and the gate needs the call id and writes the approval row. This is how Spikes 1–2 ran.
5. **§2.7 Approvals:**
   - A resumable `App` is required.
   - Tool confirmation is the mechanism; the long-running tool is the proven fallback.
   - The gate lives in `PlatformTool`.
   - The decision ADK passes back is checked against the platform's approval row, which stays authoritative.
   - Runs dispatch to ADK at two points: `advance()` and resume, through the ADR-005 interface.
6. **§2.8 Projector:** a step records a tool's arguments as the tool left them.
7. **New: driver duties.** End-of-turn checks are sent as user turns. Driver state (failure counters, notes, the grace step) is a typed, JSONB-safe record per run that survives a pause.
