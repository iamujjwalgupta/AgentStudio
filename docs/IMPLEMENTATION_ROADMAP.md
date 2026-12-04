# Agent Studio: implementation roadmap to the target state

| | |
|---|---|
| Status | Proposed. The direction (`TARGET_STATE_ARCHITECTURE.md`) is approved; this plan needs the five decisions in §5 before Phase 1 starts |
| Date | 4 December 2026 |
| Inputs | `docs/TECHNICAL_DESIGN_DOCUMENT.md` (the original TDD); the FastAPI + React code at `0f78274`; the *Building Skill-Based AI Agents* concept note; `docs/TARGET_STATE_ARCHITECTURE.md` |
| Scope | Local development and validation. Nothing here assumes a production deployment; each initiative states what it needs before one |

## 1. Ground rules for every initiative

1. **Nothing that works today changes behaviour by default.** Every initiative ships behind a
   setting or a per-agent flag whose default is the current behaviour. The routes and answers
   under `/api/*` and `/api/v1/*`, and the records the screens read (`runs`, `run_steps`,
   `approvals`, `deliverables`, `usage_events`, `audit_events`), change only additively.
2. **Existing agents keep running unchanged.** A published agent version is never reinterpreted.
   New behaviour (ADK runtime, skill packages, MCP tools) applies only to versions published
   with it.
3. **Portable core first, adapter last.** Skills, MCP, tracing, evals and durable execution are
   built into the platform and used by today's engine first. The ADK adapter (Phase 4) then
   consumes finished capabilities instead of introducing them, which is the concept note's §7
   principle and why ADK comes after Skills and MCP in this plan. This supersedes the phase
   table in `TARGET_STATE_ARCHITECTURE.md` §6, which put the kernel first.
4. **Prove it locally, the same way as the Next.js → FastAPI move.** Each change is checked by:
   - unit tests;
   - integration tests on the test database (`agent_studio_v2`);
   - where behaviour must not change, a **parity harness**: the same inputs, scripted model
     replies, and every answer and stored record compared;
   - screen checks against the local database, read-only.
5. **Local environment as it is today:** Windows, local Postgres, no Docker, the Next.js app
   available for comparisons. The real local database is only ever read; writes go to the test
   database, which is cleaned afterwards. `alembic upgrade` is never run on the real database;
   `python -m app.db.migrate --check` shows what a migration would do.
6. **Rollback is designed in, not improvised.** Every migration is additive and has a
   downgrade. Every behaviour has an off switch. Every phase can stop without leaving the
   platform worse than it found it.

### 1.1 Where the original TDD and the code differ

The TDD lists these as complete; the code does not have them. The roadmap treats them as
work, not as existing behaviour to preserve.

| TDD commitment | Reality today | Covered by |
|---|---|---|
| MCP client, tool introspection (§4.5) | Not in the Python backend; the Next.js client was not ported | Initiative 6 |
| Evals harness (§4.8) | Tables exist; no code, no screen | Initiative 4 |
| Crashed runs resumed by other nodes after the lease (§7.2) | The lease expires, but nothing resumes the run; it is flagged "stuck" after 30 minutes | Initiative 2 |
| Inbound webhooks that fire agents (§6.2) | Not ported; the Next.js route only stored payloads, unauthenticated | Initiative 2 (event triggers) and 8 |
| `POST /api/v1/approvals/:id/decide` (§6.1) | Not present in either app | Initiative 7 (public API parity) |
| Workspace spend cap `monthly_spend_cap_cents` (§5.4) | Usage limits per provider and per agent exist; no workspace cap column | Initiative 10 |
| Skill updates apply to every agent at once (§4.3) | True today; conflicts with the concept note's versioned skills | Decision 3 (§5) |

## 2. Initiatives

Complexity: **S** up to 1 engineer-week · **M** 2–3 · **L** 4–6 · **XL** 7 or more.
These are estimates for engineers who know the codebase, and include the parity work.

---

### Initiative 1. ADK Runtime Adapter

**Why.** ADK is the practice's primary agent framework. Today's run loop is a custom port of
the Next.js engine. Without an ADK runtime, the platform cannot use ADK's skills, MCP and A2A
support, workflow agents, evaluation tooling, or the practice's standards and people.

**Dependencies.**
- Phase 0 spike results A1–A7 (`TARGET_STATE_ARCHITECTURE.md` §7).
- Initiative 2, so ADK runs are durable from the start.
- Initiative 3, so they are traced.
- Initiative 4, which supplies the parity and quality gates.
- Initiatives 5 and 6 complete, so the adapter only wires them in.

**Design approach.**
- One package, `app/adk/`, is the only code that imports `google.adk`. ADK is pinned to one
  version.
- **Spec compiler:** a published agent version becomes an ADK `LlmAgent` at run time. Its
  instruction comes from the existing prompt builder; its tools are the registered actions as
  `FunctionTool`s, the skill tools and the agent's MCP toolsets.
- **Platform model (`PlatformLlm`):** a custom `BaseLlm` that sends ADK's model requests
  through `app/llm`. That keeps the five providers, the workspace AI key, metering and retries.
- **Sessions:** a session service on the platform's Postgres, in tables managed by Alembic.
- **Event projector:** writes ADK events to `run_steps`, usage, held actions and deliverables,
  so every screen reads what it reads today.
- **`PlatformGovernancePlugin`:** calls the existing rules (limits, DLP, metering, allow-list,
  gates).
- **Approvals:** ADK tool confirmation pauses the call; the existing approval route resumes it
  by answering the confirmation in the same session.
- **Teams:** sequential, parallel and router teams map to ADK workflow agents. Delegation uses a
  `PlatformAgentTool` that starts a governed child run.
- **Per-version switch:** `runtime: "classic" | "adk"` on each agent version; `classic` is the
  default.

**Complexity.** XL.

**Risks.**
- ADK skill support and tool confirmation are experimental (§7 of the target state).
- Event semantics differ from today's step records, which can cause subtle differences in the
  run page and usage figures.
- Model-specific behaviour through `PlatformLlm` (tool-call formats, streaming).
- ADK version churn.

**Local validation.**
- **Engine parity harness** run against both runtimes in the same process. It uses scripted
  model replies (no network) and the 25 existing engine scenarios plus new ones for approvals,
  teams, skills and MCP. It compares step records, held actions, outputs, deliverables, usage
  and audit.
- **End-to-end on a real Gemini key** with three lighthouse agents in the test database.
- **Screen checks** of the run page, approvals and chat on `adk` agents.
- **Crash-resume test** through Initiative 2's worker.

**Deliverables.**
- `app/adk/` (compiler, projector, `PlatformLlm`, session service, plugin, `PlatformAgentTool`).
- Alembic migration for the session tables.
- The `runtime` field in the spec, a builder setting for admins, and the parity harness in the
  repository.
- `ADR-001` and `ADR-002`.
- A migration guide for moving agents.

**Rollback.**
- Per agent: publish the previous version (`runtime: "classic"`).
- Platform-wide: setting `ADK_RUNTIME_ENABLED=false` makes `adk` versions run on the classic
  engine. That is possible because the spec is the same, and the parity harness proves it.
- The classic loop is deleted only in Phase 4's final step, after no published version uses
  it.

---

### Initiative 2. Durable Execution (worker architecture, Cloud Tasks-ready)

**Why.**
- Runs execute as tasks inside the web process. A restart strands them: they show "stuck" after
  30 minutes and are never resumed, contrary to TDD §7.2.
- The scheduler and the web server compete for the same process.
- ADK's mid-flow resume is its documented weak point; the platform must own resumption.

**Dependencies.** None to start. Initiative 1 builds on it.

**Design approach.**
- **Execution interface.** `enqueue(run_id, kind)` with three backends:
  - `inline`: today's behaviour, and the default.
  - `postgres`: a `run_jobs` table claimed with `for update skip locked`; works locally and
    is durable.
  - `cloudtasks`: for production later.
- **Worker entrypoint** (`python -m app.worker`) from the same codebase. It claims jobs, renews
  the existing run lease, and calls the existing `advance` / `resume_after_approvals`.
- **Recovery sweeper.** It re-enqueues `running` runs whose lease expired. A step that may
  already have had effects (an email that may have been sent) is not repeated; the run fails
  with a clear reason instead of carrying out the action twice. This is decided per tool by its
  risk, recorded on the step before execution, and settled in the spike.
- **Scheduler.** It enqueues runs instead of starting them in the process.
- **Event triggers.** Inbound webhooks that start agents (TDD §6.2) land here as one more
  enqueue source, signed and authenticated, never the Next.js route's open receiver.

**Complexity.** L.

**Risks.**
- Effects repeated after a crash: the main risk, handled by the rule above and by tests.
- Queue starvation by long runs.
- Ordering between the approval decision and the resume job.
- Two backends to keep equivalent.

**Local validation.**
- **The worker as a second local process** with `EXECUTION_BACKEND=postgres` on the test
  database.
- **A kill test:** stop the worker mid-run and restart it. The run resumes from its last
  checkpoint, and no gated action runs twice.
- **Load test:** 200 queued runs against a scripted model, checking none is claimed twice
  (SKIP LOCKED) and every one finishes.
- **The scheduler parity harness** (already in the repository's scratch tooling) rerun with the
  queue on.
- **Cloud Tasks** validated later with a community emulator or a non-production project. It
  isn't needed for this phase.

**Deliverables.**
- The execution interface and its `inline` and `postgres` backends.
- The `run_jobs` migration, `app/worker`, the sweeper, scheduler integration and settings.
- A crash-resume test suite and a runbook section.
- The `cloudtasks` backend as a stub with a contract test.

**Rollback.** `EXECUTION_BACKEND=inline` returns to today's behaviour with no data change. The
`run_jobs` table is additive and can be dropped by its downgrade.

---

### Initiative 3. OpenTelemetry Tracing

**Why.**
- The concept note's standard (§12.4) is an OpenTelemetry trace per run.
- Today only the developer test graph is traced (Langfuse). Real runs have a step log but no
  trace linking the request, queue, model calls, tools, skills and approvals.

**Dependencies.**
- None to start.
- With Initiative 2, so traces cross from the web process into the worker.
- ADK emits its own spans, which join these in Initiative 1.

**Design approach.**
- **Instrumentation:** the OpenTelemetry SDK in the API and the worker; FastAPI, SQLAlchemy and
  httpx instrumented automatically.
- **Hand-made spans** in the engine:
  - `run`, `model.call` (provider, model, tokens, cost);
  - `tool.call` (tool, risk, gate, outcome), `skill.load`;
  - `approval.wait` and `approval.decide`, `delivery`.
- **Attributes:** `run_id`, `agent_id`, `agent_version`, `org_id`, `trigger`.
- **Trace context** is stored on `run_jobs`, so a resumed run continues its trace.
- **Prompts, outputs and tool payloads** are **not** recorded in spans by default (data
  protection). Recording is a per-workspace setting, and DLP is applied when it is on.
- **Exporters:**
  - none (default);
  - console or file JSONL for local work;
  - OTLP to a local collector, Jaeger binary, or Langfuse's OTLP endpoint;
  - Cloud Trace later.

**Complexity.** M.

**Risks.**
- Leaking sensitive data into traces, handled by the default off for content.
- Overhead on hot paths.
- Span explosion on long runs, handled by sampling and by grouping repeated steps.

**Local validation.**
- **Unit tests** with the in-memory span exporter assert the span tree for scripted runs,
  including that approval resume continues the same trace.
- **A local run** with the file exporter, checking one trace per run across web → worker.
- **A Jaeger binary on Windows** for visual inspection (optional).
- **A check that no prompt text appears in exported spans** while content recording is off.

**Deliverables.**
- `app/observability/otel.py`, the engine spans, their settings and a semantic conventions
  document (span names and attributes).
- A run-page "trace id" field for admins.
- Langfuse moved onto OTLP, so there is one pipeline, not two.

**Rollback.** `OTEL_EXPORTER=none` (the default). The instrumentation stays but exports nothing.

---

### Initiative 4. Evals Framework

**Why.**
- The concept note requires evals for every skill and agent, gating changes (§12.6).
- The TDD claims a harness (§4.8) that does not exist.
- Without evals, the ADK migration has no quality gate beyond parity, and skills cannot be
  released on evidence.

**Dependencies.**
- None to start; uses the existing `agent_eval_suites` / `agent_eval_runs` tables.
- Initiative 5 (skill triggering evals).
- Initiative 1, which uses it as a promotion gate.

**Design approach.**
- **Eval cases per agent:**
  - input and inputs;
  - assertions: expected and forbidden tools, must and must-not include, the deliverable shape,
    the approval expected;
  - an LLM-as-judge rubric (optional).
- **Two modes:**
  - *Recorded* (deterministic): scripted model replies, so it runs in CI with no key and no
    cost.
  - *Live*: a real model, against the agent's workspace key, metered and capped.
- **Skill evals** (Initiative 5): prompts that should and should not load the skill.
- **Runtime-agnostic:** the same suite runs on `classic` and `adk`. Suites export to and import
  from ADK's `evalset` format.
- **Real runs become cases:** an admin turns a failed or escalated run into an eval case from
  the run page.
- **Agent screen:** an "Evals" tab where builders see pass rates by version.
- **Publish gate:** optional per workspace. Publishing a version can require its suite to pass
  a threshold.

**Complexity.** L.

**Risks.**
- Flaky live evals, so CI uses recorded mode only.
- Judge cost, capped.
- Assertions too brittle to be useful: an authoring guide with examples is part of the work.

**Local validation.**
- **The grader** unit-tested on fixed transcripts.
- **Recorded suites** for the 3 lighthouse agents run in `pytest` and in CI.
- **Live suites** run locally on a Gemini key against the test database.
- **One known regression is introduced** to prove the gate blocks it.

**Deliverables.**
- `app/evals/` (runner, graders, recorder, judge), routes and the Evals tab.
- CI job, ADK `evalset` import and export, and an authoring guide.

**Rollback.** Evals are read-only with respect to agents. The publish gate is per workspace and
off by default. Removing the tab or routes affects nothing else.

---

### Initiative 5. SKILL.md Package Architecture

**Why.**
- Skills are database rows: no references, assets or scripts, no versions, no owners. That
  makes them not portable to ADK or the Microsoft Agent Framework, against the concept note's
  §4 and the practice's skill library.

**Dependencies.**
- None for the format and registry.
- Initiative 4 for skill evals.
- The L4 script sandbox depends on Initiative 8.
- ADK consumption is Initiative 1.

**Design approach.**
- **Skill Package:** a folder in the open Agent Skills format (`SKILL.md` with frontmatter,
  `references/`, `assets/`, `scripts/`), stored as an immutable, versioned object in the files
  bucket (a local folder in development).
- **Registry:** the `skills` table gains `version`, `package_uri`, `owner_id`, `review_state`
  (draft → in review → released → retired) and `eval_status`. A `skill_versions` table keeps
  every released version.
- **Classic engine support, so it works before ADK:**
  - **L1:** the prompt's skill index.
  - **L2:** `load_skill` returns `SKILL.md`'s body.
  - **L3:** a new `read_skill_resource` tool reads files the instructions name, within the
    package only.
  - **L4 (`run_skill_script`):** off until Initiative 8's sandbox exists.
- **Validator** (shared by the UI, the API and CI): the name is kebab-case and matches the
  folder, the frontmatter is complete, `SKILL.md` stays within its size limit, and paths stay
  inside the package.
- **Migration:** each existing row becomes `SKILL.md` version `1.0.0` with no loss; `load_skill`
  keeps working throughout.
- **Import and export:** upload or download a package zip, or a git folder through the API.
- **Version binding:** decided in §5, decision 3.

**Complexity.** L.

**Risks.**
- Version binding changes when agents see skill edits.
- Path traversal in packages, handled by the validator and tests.
- Large references filling the context window, handled by size caps per resource.
- Skill authors confused by review states, handled by UI copy and defaults.

**Local validation.**
- **The validator** against the concept note's example package and malformed ones.
- **Migration dry run** of every skill in the local database, read-only: export from the real
  database, load into the test database, compare the bodies byte for byte.
- **Parity harness:** agents with migrated skills produce the same prompts and `load_skill`
  results as before.
- **L3** exercised by scripted runs.
- **Skill triggering evals** on two sample skills.

**Deliverables.**
- Package format module, validator and registry migrations.
- The `read_skill_resource` tool and skill page changes (files, versions, review).
- Import and export, the migration command, and the authoring standard (`CONTRIBUTING`-style).

**Rollback.**
- Packages are additive. `SKILLS_SOURCE=rows` makes the engine read the old columns, which are
  kept and back-filled.
- The migration does not delete or alter existing columns, so rolling back is a setting, not a
  data restore.

---

### Initiative 6. MCP Connector Framework

**Why.**
- The concept note's model is "a small generic toolset plus MCP connectors" (§3, §4.4).
- Today every enterprise system is a hand-written tool, so each new system is new code, a
  deploy and tests.
- The TDD claims MCP support that was not ported.

**Dependencies.**
- None to start.
- The security controls of Initiative 8 for stdio servers and network access.
- ADK's `McpToolset` wiring is Initiative 1.

**Design approach.**
- **A new connection kind, `mcp`:**
  - transport (streamable HTTP first; stdio only for servers on an allow-list, see decision 4);
  - URL, auth headers and OAuth tokens, encrypted like other secrets;
  - the tool list discovered with `tools/list` and cached with a hash.
- **Platform MCP client** (the official Python SDK) runs on the classic engine first. Each
  granted MCP tool becomes a registered action with its discovered schema; the builder shows
  it with its description and risk.
- **Every MCP tool is held for approval** until an admin sets its risk. Read-only hints from the
  server are recorded but never trusted on their own.
- **The same allow-list, gates, DLP, metering and audit** apply as for native tools.
- **Tool results are data,** never instructions (the injection rule in the prompt, plus output
  size caps).
- **Native tools stay.** Each is retired only when an approved MCP server covers it and its
  agents are moved.

**Complexity.** L.

**Risks.**
- **Untrusted servers:** an MCP server can return hostile content or change its tools. Handled
  by schema pinning, change detection and re-approval.
- **SSRF to private networks,** handled by the existing guard.
- **stdio servers executing code** on the platform host: decision 4.
- **Protocol churn,** handled by pinning the SDK.

**Local validation.**
- **A local MCP test server in the test suite** (Python SDK, both transports) with read and
  write tools.
- **Discovery, grant, gate, approval and resume** end to end on the classic engine against the
  test database.
- **The reference filesystem server** via `npx` for interoperability.
- **Tests for a tool-list change** (re-approval required) and an oversized or hostile result.

**Deliverables.**
- `app/mcp/` (client, discovery, the tool adapter) and the connection type.
- Builder support and the approval rules.
- A migration plan per native tool (which MCP servers would replace Jira, GitHub and Slack).
- An `ADR-007`.

**Rollback.**
- `MCP_ENABLED=false` hides the connection kind and refuses MCP tools at run time. Agents that
  were granted them fail their pre-run check with a clear message instead of running half-
  equipped.
- Native tools are untouched.

---

### Initiative 7. A2A Standardisation

**Why.**
- Outside agents are reached through a home-grown `a2a/1.0` envelope that no real A2A agent
  understands.
- Published agents cannot be called by other A2A clients.
- The concept note names A2A for interoperability (§9).

**Dependencies.**
- Initiative 1 (`RemoteA2aAgent` / `to_a2a`) for the ADK path.
- Initiative 8 for authentication.
- The consume side can be built on the classic engine first with the A2A Python SDK.

**Design approach.**
- **Consume:**
  - A team worker or delegation target can be an A2A agent identified by its Agent Card URL.
  - The platform fetches and caches the card and calls it over the protocol (JSON-RPC,
    tasks).
  - Long tasks are followed by polling or streaming within the run's lease.
- **Expose:**
  - A published agent can be offered as an A2A endpoint, with an Agent Card generated from its
    spec (skills as A2A skills).
  - Authentication is by API key (the existing `api_keys`).
  - The agent card lists what it needs from callers; approvals still apply inside.
- **Public API parity:** add `POST /api/v1/approvals/:id/decide` (TDD §6.1), so A2A and API
  callers can complete held actions.
- **Legacy envelope** stays as an adapter, selected by the worker's configuration, until
  existing workers are moved.

**Complexity.** M.

**Risks.**
- Protocol version churn.
- Authentication mismatch with outside agents.
- Long-running tasks against the run lease.
- Exposing agents widens the attack surface, so exposure is off by default per agent.

**Local validation.**
- **Two local processes:** the platform, and an A2A sample agent from the SDK on another port.
- **Both directions:** the platform delegates to the sample, and the sample calls a published
  platform agent with an API key, including one that hits an approval.
- **The legacy envelope** still works through the existing swarm parity scenarios.

**Deliverables.**
- `app/a2a/` (client, card fetch, server endpoint, card generator), per-agent exposure settings
  and the approval decide route.
- Migration notes for existing external workers.
- An `ADR-008`.

**Rollback.**
- Exposure is off per agent and globally (`A2A_EXPOSE_ENABLED=false`).
- The consume side falls back to the legacy adapter per worker.
- No existing route changes.

---

### Initiative 8. Security Enhancements

**Why.** Findings from the reviews so far, and new surfaces (MCP, A2A, skill scripts):

| Area | Finding |
|---|---|
| Keys | The encryption key for stored secrets is derived from the session-signing secret (`AUTH_SECRET`) |
| Tenancy | Isolation between workspaces relies on code; there is no row-level security |
| Limits | Rate limits and sign-in lockout are kept in memory per process |
| Outbound addresses | Connection tests reach any address; Slack and Teams webhooks are not address-checked |
| Permissions | Any member can edit connections and apps |
| Sandbox promote | It trusts the approval gates sent in the request |
| Apps proxy | Proxied pages share the app's origin |
| Prompt injection | Defended by a prompt instruction only |
| PII masking | Off by default |
| Skill scripts | No sandbox, so they cannot run |

**Dependencies.**
- None for the fixes.
- The script sandbox is a dependency of Initiative 5 (L4).
- MCP and A2A controls ship with Initiatives 6 and 7.

**Design approach.** In priority order.
1. **Key separation.** `ENCRYPTION_KEY` (32 bytes) with a key id in each ciphertext, rotation
   support, and existing values re-encrypted by a command. A KMS key comes later.
2. **Shared limits.** Rate limits and sign-in lockout move to Postgres (counters with expiry)
   so they hold across processes.
3. **Close the known holes:**
   - address checks on connection tests and webhooks;
   - role checks for connections and apps (admins edit, builders use);
   - the promote route recomputes gates on the server.
4. **Row-level security.** Postgres policies on every workspace table, keyed by a session
   setting (`app.org_id`) that the API sets per request, starting in **audit mode**: policies
   are logged by tests, not yet enforced.
5. **Injection screening.** A pluggable screener on inputs and tool and MCP results; it flags
   and optionally holds, and never silently drops.
6. **DLP default-on policy** per workspace, with an admin override.
7. **Skill-script sandbox** for L4:
   - an isolated process with no credentials, a network allow-list, and CPU, memory and time
     limits;
   - locally, a subprocess with OS limits;
   - in production, Cloud Run Jobs or gVisor; the policy is decided at deployment.
8. **Apps proxy on a separate origin** when deployed. Locally, the existing protections stay.

**Complexity.** L (as a bundle; items 1–3 are S each).

**Risks.**
- Row-level security breaking queries that cross workspaces legitimately (scheduler, admin),
  handled by audit mode first and an explicit bypass role.
- Key rotation mistakes, handled by a dry-run command and re-encryption tests.
- Tighter permissions surprising users, handled by announcing them in the UI.

**Local validation.**
- A test per finding that fails before the fix.
- Key rotation run on a copy of the test database.
- Row-level security in audit mode across the full test suite, with every violation listed,
  then enforced on the test database.
- Limits checked with two API processes.
- Sandbox escape tests (file system, network, time).

**Deliverables.**
- A fix and a test per item, the key rotation command and the row-level security migrations.
- The sandbox runner.
- An updated threat model in `docs/`.

**Rollback.**
- Each item has a setting where behaviour changes (`RLS_MODE=off|audit|enforce`,
  `DLP_DEFAULT`, `INJECTION_SCREEN=off|flag|hold`).
- Key rotation keeps old key ids readable until a re-encryption has been verified.

---

### Initiative 9. Agent Observability (product-facing)

**Why.** Tracing (Initiative 3) is the engineering signal. Builders, approvers and admins need
the product view:
- how each agent performs;
- which skills and tools it uses and how often they fail;
- where cost goes;
- when something needs attention.

The concept note's skill lifecycle needs load and success rates (§12.3).

**Dependencies.** Initiative 3 for trace links; Initiatives 4 and 5 for eval and skill
metrics.

**Design approach.**
- **Per-agent and per-skill metrics** rolled up nightly and on demand from the platform's own
  records (`runs`, `run_steps`, `approvals`, `usage_events`), not from traces:
  - success and failure rate, duration, cost;
  - approval wait times and rejection rate;
  - tool error rate;
  - skill load and use rate.
- **Agent page "Health" panel** and a workspace "Operations" view. The "Usage & limits" page
  stays as is.
- **Run page link** to the run's trace for admins.
- **Alerts** reuse the notification system:
  - failure rate above a threshold;
  - an agent stuck awaiting approval for too long;
  - a skill never loading;
  - cost spikes.

**Complexity.** M.

**Risks.**
- Expensive queries on large run tables, handled by roll-up tables and indexes.
- Metric definitions drifting from the TDD's, handled by one definitions document.

**Local validation.**
- Roll-ups compared with hand-computed figures on the test database.
- Screen checks against the local database, read-only.
- Alert rules fired by seeded runs.

**Deliverables.**
- The roll-up job and tables, metrics API, Health panel, Operations view, alert rules and a
  definitions document.

**Rollback.** Additive screens and tables. The roll-up job can be disabled; nothing else reads
its tables.

---

### Initiative 10. Super Admin / Multi-Workspace Governance

**Why.**
- Workspaces are sovereign (TDD §1.6), but no one governs across them:
  - anyone can sign up and start one;
  - there is no platform-wide view of workspaces, usage, models or connectors;
  - there is no shared practice skill library;
  - there is no workspace spend cap (TDD §5.4);
  - there is no way to suspend a workspace.
- Enterprise use needs a platform operator role.

**Dependencies.**
- Initiative 8 (row-level security and its bypass role are how the super admin reads across
  workspaces safely).
- Initiative 5 (the shared library).
- Initiative 9 (cross-workspace metrics).

**Design approach.**
- **Platform roles:** a `platform_admins` table, separate from workspace roles, granted from the
  command line only.
- **Admin console** (`/admin`):
  - workspace directory (members, usage, agents, status);
  - suspend and resume a workspace;
  - workspace spend caps;
  - sign-up policy (open, invite-only, allowed email domains).
- **Platform policies applied to every workspace:**
  - allowed model providers;
  - allowed MCP servers (a curated registry);
  - DLP minimums;
  - default approval rules for high-risk tools.
- **Shared skill library.** Practice skills published by platform admins are read-only in
  workspaces, versioned and reviewed (concept note §12.2).
- **Cross-workspace audit view** for platform admins. Every platform-admin action is audited in
  a platform audit log as well as the workspace's.
- **No impersonation.** Platform admins see metadata, not run contents, unless a workspace
  grants access.

**Complexity.** L.

**Risks.**
- **A powerful new role.** Handled by command-line-only grants, audit and the no-impersonation
  rule.
- **Policies overriding workspace settings unexpectedly.** Handled by showing the platform
  policy in the workspace UI wherever it applies.
- **Sign-up policy changes locking people out,** handled by defaulting to today's open sign-up.

**Local validation.**
- Two seeded workspaces and a platform admin in the test database.
- Every console action checked for its effect and its audit entries.
- Policy enforcement tested at run time (a blocked provider, a blocked MCP server).
- Suspension stops runs and sign-in for that workspace only.
- Row-level security bypass limited to the console's queries.

**Deliverables.**
- The platform roles migration, console routes and screens, policy engine hooks, the shared
  library, spend caps, the platform audit log and an operator runbook.

**Rollback.** Policies default to "no restriction"; the console is additive. Removing a policy
restores workspace behaviour immediately.

---

## 3. Phases

Indicative durations assume three engineers who know the codebase and one Tech Architect
reviewing. Every phase ends with a review of its exit criteria, and later phases can start only
when the earlier ones they depend on have met theirs.

### Phase 0. Spikes (2–3 weeks)

Timeboxed experiments in a throwaway branch, each ending in a written result and a go,
fallback or stop recommendation. Nothing merges to the main line except the write-ups and any
test harness worth keeping.

| Spike | Question | Done when |
|---|---|---|
| S1 ADK kernel | Assumptions A1–A7: skill toolset, tool confirmation across processes, `PlatformLlm` for all five providers, Postgres sessions, plugin coverage of sub-agents, `McpToolset` per run, A2A behind API keys | Each assumption confirmed or its fallback chosen; ADK version pinned |
| S2 Durable execution | Postgres queue throughput, the lease and resume interaction, and the "effects may have happened" rule for interrupted steps | Kill test passes on a prototype worker; rule agreed per tool risk |
| S3 OpenTelemetry | Span tree across web → worker; ADK's own spans joining ours; content-off guarantee | One trace per run locally, with no prompt text exported |
| S4 Skill packages | Format, validator and migration of every local skill (read-only export) | All local skills convert losslessly; package size and limits set |
| S5 MCP | Python SDK on both transports; discovery, schema pinning and approval on the classic engine | A local test server's tools used by a scripted run with a gate |
| S6 Row-level security | Audit-mode policies across the full test suite | List of every query that would break, with the fix per query |

**Exit.** The five decisions in §5 taken, written as ADRs, with spike results attached.

### Phase 1. Platform Foundations (6–8 weeks)

| Initiative | Scope in this phase |
|---|---|
| 2 Durable execution | Execution interface, `postgres` backend, worker, sweeper, scheduler integration (default stays `inline`) |
| 3 OpenTelemetry | SDK, engine spans, exporters, content-off default |
| 4 Evals | Runner, graders, recorded mode in CI, live mode locally, Evals tab |
| 8 Security | Items 1–3 (key separation, shared limits, known holes); row-level security in audit mode |
| 9 Agent observability | Roll-ups, Health panel, trace link |
| 1 ADK (preparation) | The `runtime` field in the spec (no-op), the engine parity harness moved into the repository |

**Exit.**
- `EXECUTION_BACKEND=postgres` passes the full test suite and the kill test.
- Traces are produced for every run.
- Recorded eval suites run in CI for 3 lighthouse agents.
- The security fixes are merged with their tests.
- Nothing changed for existing agents (the parity harness proves it).

### Phase 2. Skills (4–5 weeks)

| Initiative | Scope |
|---|---|
| 5 Skill packages | Format, validator, registry fields, versions and review states, L3 tool, migration command, import and export |
| 4 Evals | Skill triggering and output evals |
| 9 Observability | Skill load and use rates |

**Exit.**
- Every local skill migrated in a test-database dry run, with identical agent prompts.
- L3 working on the classic engine.
- Review states enforced.
- Skill evals running.
- `SKILLS_SOURCE=rows` rollback verified.

### Phase 3. MCP (4–5 weeks)

| Initiative | Scope |
|---|---|
| 6 MCP | `mcp` connections, discovery, schema pinning, tool adapter on the classic engine, gates and approvals, builder support |
| 8 Security | MCP trust controls (allow-list per decision 4, change detection, result limits) |

**Exit.**
- A lighthouse agent uses a local MCP server end to end, including a held write tool approved
  and resumed.
- A tool-list change forces re-approval.
- `MCP_ENABLED=false` rollback verified.

### Phase 4. ADK Runtime (8–10 weeks)

| Step | Scope |
|---|---|
| 4a | Adapter core: compiler, projector, `PlatformLlm`, Postgres sessions; single agents without gates; parity |
| 4b | Governance plugin, approvals via confirmation, resume through the worker; parity on approval scenarios |
| 4c | Skill packages through ADK's skill support (or the fallback adapter); MCP through `McpToolset`; parity |
| 4d | Teams as ADK workflow agents; `PlatformAgentTool` for delegation; parity on team scenarios |
| 4e | Lighthouse agents on `runtime: "adk"`; recorded and live evals pass; ADK export target |
| 4f | New agents default to `adk`; existing agents moved in batches by republishing; classic loop removed once unused |

**Exit.**
- Every engine scenario matches on both runtimes, or each difference is accepted in writing.
- Evals for all lighthouse agents pass on `adk`.
- The crash-resume test passes on `adk`.
- Rollback by republish verified.

### Phase 5. A2A (3–4 weeks)

| Initiative | Scope |
|---|---|
| 7 A2A | Consume through Agent Cards; expose published agents with API keys and generated cards; `POST /api/v1/approvals/:id/decide`; legacy envelope adapter |

**Exit.**
- Two-way calls with a local A2A sample agent, including a held action decided through the
  public API.
- Existing team runs with legacy workers unchanged.

### Phase 6. Enterprise Governance (6–8 weeks)

| Initiative | Scope |
|---|---|
| 10 Super admin | Platform roles, console, workspace directory, suspend and resume, spend caps, sign-up policy, platform policies, shared skill library, platform audit |
| 8 Security | Row-level security enforced; DLP default-on policy; injection screening; skill-script sandbox (enables L4) |
| 9 Observability | Cross-workspace Operations view; alert rules |

**Exit.**
- Row-level security enforced on the test database with the full suite green.
- Console actions audited.
- Policies enforced at run time.
- L4 scripts run only in the sandbox and pass the escape tests.
- **The platform is ready for a production deployment decision,** which is outside this plan:
  `deploy/4-deploy-stack.sh`, the Cloud Tasks backend, Cloud Trace and KMS are wired at that
  point.

### Dependencies at a glance

```
Phase 0 ─► Phase 1 ─┬─► Phase 2 (Skills) ─┐
 spikes    2 3 4 8 9 │                     ├─► Phase 4 (ADK) ─► Phase 5 (A2A)
                     └─► Phase 3 (MCP) ────┘          │
                                                      └─► Phase 6 (Enterprise governance)
                                                           (also needs 8 from Phase 1)
```

Phases 2 and 3 can run in parallel with separate engineers. Phase 6's super-admin work can
start after Phase 1 if row-level security in audit mode has been completed.

## 4. Backward compatibility checklist (run at every phase exit)

- [ ] The engine parity harness passes for every existing published agent fixture on its
      current runtime.
- [ ] The full backend and frontend test suites pass.
- [ ] Every `/api/*` and `/api/v1/*` route's answer unchanged for existing data (route parity
      fixtures).
- [ ] Approval flows unchanged:
  - [ ] inbox;
  - [ ] four-eyes;
  - [ ] the rejection note reaches the agent;
  - [ ] resume;
  - [ ] "turn into a skill".
- [ ] Audit entries for the same actions unchanged in action, entity and detail.
- [ ] Deliverables and their Excel, PDF and PowerPoint files unchanged for the deliverable
      fixtures.
- [ ] Apps hub, bridge SDK and proxy unchanged.
- [ ] Migrations additive, with downgrades tested on the test database.
- [ ] Every new behaviour has its off switch, verified.

## 5. Decisions needed from the Tech Architect before implementation

1. **Execution backbone.**
   - **The question:** is durable execution a platform-owned job queue with a Postgres
     backend? That works locally and in production on Cloud SQL, with Cloud Tasks as an
     optional backend. Or is it Cloud Tasks only, as the migration plan assumed?
   - **What it affects:** how runs resume, how local development works without Docker or an
     emulator, and the rule for steps whose effects may already have happened after a crash.
   - **Recommendation:** the Postgres queue first, with Cloud Tasks as an optional production
     backend.
2. **The ADK integration boundary.** Approve all three together:
   - **Agent definitions:** published agents stay versioned specs in the database, compiled to
     ADK at run time, not hand-written ADK code.
   - **Model access:** goes through `PlatformLlm` over the existing gateway, not ADK's Gemini
     client plus LiteLLM.
   - **Rollout:** an agent version chooses its runtime, both runtimes coexist, and parity plus
     evals gate each move.

   These fix the size of the rewrite and the compatibility promise.
3. **Skill version binding.**
   - **The conflict:** the TDD says a skill edit applies to every agent on its next turn
     (§4.3). The concept note wants semantically versioned skills that pass review and evals
     before release (§12.3).
   - **The options:** agents pin a skill version at publish time; agents follow the latest
     *released* version; or a per-workspace choice.
   - **What it affects:** governance, evals and what "republish" means.
   - **Recommendation:** follow the latest *released* version by default (close to today),
     with pinning available for regulated agents.
4. **MCP trust and hosting model.**
   - **The question:** which MCP servers may run, and where?
   - **The options:** remote servers over HTTP only; or also stdio servers started on the
     platform host, which means running third-party code there.
   - **Also to decide:**
     - who curates the allowed list (platform or workspace);
     - how credentials are held (per-workspace connections, or platform-managed);
     - the default risk of a newly discovered tool.
   - **Recommendation:**
     - remote HTTP servers only;
     - a platform-curated allow-list;
     - per-workspace credentials;
     - every new tool held for approval until an admin rates it.
5. **The tenancy and trust model.**
   - **The question:** approve together:
     - a platform-level super-admin role above workspaces, with no access to run contents
       unless granted;
     - Postgres row-level security as the enforced isolation boundary, with the bypass role
       limited to the scheduler, worker and console;
     - a separate encryption key, KMS-held in production;
     - a sign-up policy (open, invite-only or domain-restricted) set per platform.
   - **What it affects:** every query, the threat model, and who the platform's operators are.
