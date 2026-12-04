# Agent Studio: target-state architecture (ADK)

| | |
|---|---|
| Status | Proposed, for Tech Architect review |
| Date | 4 December 2026 |
| Scope | How Google ADK, MCP, Skill Packages and A2A enter the current FastAPI + React platform |
| Inputs | *Building Skill-Based AI Agents* concept note (Nov 2026); the migration gap analysis; the code at commit `2979075` |
| Supersedes | The agent-runtime choice in `docs/PYTHON_GCP_MIGRATION_PLAN.md` (LangGraph + `AsyncPostgresSaver`) |

## 1. Decision in one paragraph

**ADK becomes the agent kernel; the existing platform becomes its control plane.** ADK runs the
inner loop of an agent (model ↔ tools ↔ skills), multi-agent topologies, MCP and A2A. The
platform keeps everything around that loop that an enterprise needs and ADK does not provide:
run lifecycle, governance, approvals, deliverables, tenancy, app onboarding and deployment.
Where ADK defines an extension point (model, session, artifact, plugin, tool), the platform
plugs its existing capability in behind that interface rather than replacing it. About 10% of
the backend is replaced; the API, data model, approvals semantics, audit trail and the whole
React app stay as they are.

This is the concept note's "portable core, thin framework adapter" (§7) applied to a platform:
the control plane is the portable core, and ADK is reached only through one adapter package.

## 2. Decision table

**Retain**: stays a platform capability, unchanged in role. **Wrap**: stays ours, exposed to
ADK through an ADK interface (plugin, tool, service, model). **Replace**: ADK's implementation
takes over and ours is retired after parity.

| Capability | Decision | What ADK does | What the platform keeps |
|---|---|---|---|
| Run engine: lifecycle (triggers, run records, lease, budgets, step log, finish, notifications) | **Retain** | — | All of it; it calls the ADK `Runner` instead of its own loop |
| Run engine: inner reasoning loop (`advance()`: prompt → model → tool calls → repeat) | **Replace** | `LlmAgent` executed by `Runner.run_async` | The spec → agent compiler and the event projector (§4.2) |
| Run engine: guardrails (step/cost limits, DLP, rate limit, scope rules) | **Wrap** | Plugin hooks before/after model and tool | The rules themselves (`app/engine/guardrails.py`, metering, limits) |
| Run engine: tools (`app/tools/*`) | **Wrap** | `FunctionTool` per action | Every action's implementation and its connection handling |
| Model access (`app/llm`) | **Wrap** | A custom `BaseLlm` the agent calls | Multi-provider gateway, workspace AI key, metering, retries, caching |
| Run state and resume | **Wrap** | `SessionService` (on the platform's Postgres) | `runs`, `run_steps`, the lease; resume is still driven by the platform |
| Multi-agent orchestration (`app/engine/swarm.py`) | **Replace** | `SequentialAgent`, `ParallelAgent`, LLM routing via `sub_agents` / `AgentTool` | Child-run records, budgets and audit for each worker |
| Delegation (`invoke_agent`) | **Wrap** | `AgentTool` | A platform `AgentTool` that starts a governed child run |
| Outside agents (home-grown "a2a/1.0" envelope) | **Replace** | `RemoteA2aAgent` (consume), `to_a2a` (expose) | Legacy envelope adapter until existing workers are moved |
| Governance (versions, publish rights, roles, limits, audit) | **Retain** | — | All of it; enforced inside runs through the plugin |
| Approvals (inbox, four-eyes, approver role, decide, resume) | **Retain + Wrap** | Tool confirmation (`adk_request_confirmation`) pauses the tool call | The approval record, rules, inbox, audit, notifications, resume trigger |
| Deliverables (`present_result`, dashboards, XLSX/PDF/PPTX) | **Retain + Wrap** | `FunctionTool`; `ArtifactService` interface | Model, renderers and download routes; artifacts stored where files are today |
| App onboarding: Apps hub, bridge SDK, proxy | **Retain** | — | All of it; the bridge now starts ADK-backed runs unchanged |
| App onboarding: Sandbox import (ADK/LangChain/OpenAI/Foundry readers) | **Retain** (later: extend) | Later: load an imported ADK agent as-is | Readers and the promote flow |
| App onboarding: Export packages (home-grown runners) | **Replace** | Generated ADK project (`agent.py`, `skills/`, MCP config) | The export UI, permissions and packaging |
| Skills (database rows, `load_skill`) | **Replace (runtime) + Retain (registry)** | Skill loading with progressive disclosure, L1–L4 | Library, ownership, review, retire/restore, download approval, audit |
| Tool access to enterprise systems | **Add** (MCP) | `McpToolset` per connection | Connections registry, secrets, per-agent allow-list and gates |
| Deployment (Cloud Run, Cloud SQL, GCS, IAP, Alembic job) | **Retain + extend** | ADK is a library inside the same image | Plus a worker service for durable execution (§7) |
| Observability (step log, usage, audit) | **Retain + Add** | OpenTelemetry spans from ADK | Step log and audit as the business record; traces to Cloud Trace |
| Evals | **Add** | `adk eval` sets per agent and skill | CI gate and the link from real runs to new eval cases |

## 3. Target-state picture

```
 People and systems
 ─────────────────────────────────────────────────────────────────────────────────
  React app        Public API (/api/v1,     Scheduler      Apps (bridge SDK)    A2A clients
  (/ , chat,       API keys)               (/api/cron)                          (agent cards)
   approvals…)
        │                 │                     │                │                  │
 ═══════╪═════════════════╪═════════════════════╪════════════════╪══════════════════╪═══════
  CONTROL PLANE (FastAPI, ours)                                                    │
        ▼                 ▼                     ▼                ▼                  ▼
  ┌─────────────────────────────────────────────────────────────────────────────────────┐
  │ Run lifecycle   start_run · lease · budgets · step log · finish · announce · resume  │
  │ Governance      agents & versions · publish rights · roles · usage limits · audit    │
  │ Approvals       held actions · four-eyes · inbox · decide → resume                   │
  │ Deliverables    present_result model · renderers · downloads                         │
  │ Registries      skills library (packages + review) · connections (incl. MCP servers) │
  │ App onboarding  apps hub · proxy · sandbox import · export (ADK projects)            │
  └──────────────┬──────────────────────────────────────────────────────▲──────────────┘
                 │ compile spec → ADK agent;  run                        │ ADK events
                 ▼                                                       │ (projected to
  ┌──────────────────────────────── ADK ADAPTER (app/adk/, the only ─────┴── run_steps,
  │                                  package that imports google.adk)       usage, audit)
  │  Runner ── LlmAgent / SequentialAgent / ParallelAgent / RemoteA2aAgent
  │     tools: FunctionTools (our actions) · McpToolset · skill tools · PlatformAgentTool
  │     plugin: PlatformGovernancePlugin (limits, DLP, gates → confirmation, metering)
  │     services: PlatformLlm (BaseLlm → app/llm gateway)
  │               SessionService (Postgres, same database, Alembic-managed)
  │               PlatformArtifactService (bucket + documents table)
  └─────────────────────────────────────────────────────────────────────────────────────
                 │
  ═══════════════╪═══════════════════════════════════════════════════════════════════════
  Infrastructure: Cloud Run (api + worker) · Cloud Tasks · Cloud SQL · GCS · Secret Manager
                  · IAP · Cloud Trace · Artifact Registry · (optional) skill-script sandbox
```

## 4. Capability decisions in detail

### 4.1 Run engine: split it

`app/engine/orchestrator.py` (947 lines) does two jobs. They get different answers.

**Retain: the run lifecycle.** Starting a run (`start_run`), the lease that stops a run being
stepped twice, budget and rate checks before a run starts, the `runs` / `run_steps` records the
run page and audit trail read, finishing, failure announcements and notifications. Nothing in
ADK replaces these, and every screen depends on them.

**Replace: the inner loop.** `advance()`'s model ↔ tool cycle, tool-call bookkeeping and
step counting become an ADK `LlmAgent` run by `Runner.run_async`. ADK owns the conversation
turns, tool dispatch and skill loading.

**Two new pieces of the control plane make that work:**

- **Spec compiler** (`app/adk/compile.py`). Turns a published agent version (the existing
  spec: purpose, steps, inputs, tools with gates, skills, guardrails, provider, swarm) into an
  ADK agent at run time. The system prompt builder (`app/export/prompt.py`) is kept as the
  source of the agent's `instruction`, so prompts do not change when the runtime does.
- **Event projector** (`app/adk/events.py`). Consumes the `Event` stream from the Runner and
  writes what the platform already records: `run_steps` (model and tool steps), usage and
  cost, held actions, the final output and deliverables. The run page, chat, audit and usage
  screens keep reading the same tables.

### 4.2 Guardrails, tools and model access: wrap

- **`PlatformGovernancePlugin`** (an ADK plugin, so it applies to every agent and sub-agent in
  a run) calls the existing rules: before model, usage limits and step budget, DLP on input;
  after model, metering into `usage_events`; before tool, the per-agent allow-list and the
  approval gate (§4.5); after tool, DLP on tool output. The rules stay plain Python in
  `app/engine/guardrails.py` and `app/llm/metering.py`, callable by any runtime.
- **Tools.** Each registered action (`app/tools/registry.py`) is wrapped as a `FunctionTool`
  with the schema it already declares in `definitions.json`. Implementations, connection
  lookups and SSRF checks are unchanged.
- **`PlatformLlm`**, a custom `BaseLlm`, sends ADK's model requests through `app/llm`. That
  keeps the workspace AI key, all five providers (not only Gemini), retries, prompt caching and
  cost metering without depending on LiteLLM. Gemini-only agents may later use ADK's native
  Gemini model directly; metering then moves entirely into the plugin.

### 4.3 State and resume: wrap

ADK sessions are stored by a `SessionService` on the platform's own Postgres (tables managed
by Alembic, not created at first use), keyed by run id, or by chat id for conversations. The
platform still decides **when** a run continues (after an approval, after a crash, on a
follow-up), using its lease and `runs` status. ADK's mid-flow resume is documented as weaker
than LangGraph's (concept note §9.6). Driving resume from the control plane, with the session
history in Postgres, is what removes that weakness.

### 4.4 Multi-agent orchestration and delegation

- **Replace** `swarm.py`'s three strategies with ADK topologies: *parallel* →
  `ParallelAgent` plus a merge step; *sequential* → `SequentialAgent`; *router* → an
  `LlmAgent` supervisor with `sub_agents` (transfer) or `AgentTool`s.
- **Wrap** delegation: a `PlatformAgentTool` replaces `invoke_agent`. It starts the other
  agent as a **child run** through the control plane, not as an in-process sub-agent, so the
  child keeps its own run record, budget, approvals and audit. It also keeps the existing
  3-level depth limit. In-process `sub_agents` are used only inside one agent's own
  definition.
- **Replace** the home-grown `a2a/1.0` envelope: outside agents are `RemoteA2aAgent`s
  resolved from their Agent Card. Published agents can be exposed with `to_a2a`, behind API
  keys, with a card generated from the spec. The old envelope stays as a compatibility adapter
  until existing worker configurations are moved.

### 4.5 Approvals: retain the platform, wrap ADK's confirmation

The approval **system** stays ours: the `approvals` record, approver role, four-eyes rule
(self-approval only when nobody else can decide), inbox, notifications, audit and the
"turn into a skill" flow. ADK has none of these.

The **pause** uses ADK tool confirmation. When the plugin's before-tool hook finds a gated
action, the tool requests confirmation (`adk_request_confirmation`). The projector records an
approval and marks the run `awaiting_approval`, and the run's task ends. When someone decides,
the existing `POST /api/approvals/{id}` route resumes the run by sending the matching
confirmation response into the same ADK session: approved runs the tool, rejected returns the
reviewer's note as the tool's result. That is what the engine does today.

Tool confirmation is marked experimental (added in ADK Python 1.14). It is pinned, covered by
parity tests, and has a fallback: a long-running `FunctionTool` that returns "pending" and is
completed by the control plane.

### 4.6 Skills: packages as the source, the library as the registry

- **Replace the runtime.** A skill becomes a **Skill Package**: a folder in the open Agent
  Skills format (`SKILL.md` with frontmatter, plus `references/`, `assets/`, `scripts/`),
  loaded by ADK's skill support with progressive disclosure L1–L4.
- **Retain the library as a registry.** The `skills` table keeps governance: owner, status,
  retire/restore, download approval and audit. It gains `version`, `package_uri` (a versioned
  object in the bucket), `review_state` and `eval_status`. The library page, AI drafting and
  "turn into a skill" keep working; they now write packages.
- **Migration is mechanical.** Today a skill is name, description and instructions, so each
  becomes a `SKILL.md` with no loss. `load_skill` keeps working during the transition.
- **Scripts (L4)** are disabled by policy until a sandbox exists: Cloud Run Jobs, or a
  gVisor-isolated service with no credentials, a network allow-list, and CPU, memory and time
  limits (concept note §12.4). L3 (references and assets) needs no sandbox and comes first.
- **Git** is supported by import and export of packages, with validation (kebab-case name =
  folder, frontmatter, size). The platform does not require git as the source, a documented
  exception to §4.5 of the note (see §8).

### 4.7 MCP: add beside the native tools

A new connection kind, `mcp`, holds an MCP server's address and transport, its credentials
(encrypted as today) and the tools discovered from it. At run time each granted MCP connection
becomes an `McpToolset` filtered to the tools the agent was granted. The same allow-list and
gates apply, so an MCP write tool can require approval. The existing per-system tools (Jira,
GitHub, Slack, S3, Redis, Teams) stay as native tools and are retired one by one as approved
MCP servers replace them. Nothing breaks for agents that use them.

### 4.8 Deliverables: retain

`present_result`, the dashboard model, and the XLSX, PDF and PPTX renderers stay platform
capabilities, exposed to ADK as a `FunctionTool`. A `PlatformArtifactService` implements ADK's
artifact interface on the existing bucket and `documents` table, so files an ADK tool or a
skill script produces appear where users find files today. Skill-defined outputs (a `.docx`
from a template) arrive with L4 scripts; the platform renderers remain the default.

### 4.9 App onboarding: retain, change the export target

The Apps hub, bridge SDK and proxy are platform features with no ADK counterpart. They start
runs through the API, which does not change. The Sandbox's readers stay. A later addition can
host an imported ADK agent as-is (load its `agent.py` inside the adapter) instead of
translating it. **Export** replaces its home-grown Node and Python runners with a generated
ADK project, so an exported agent runs on the framework the practice supports.

### 4.10 Deployment: retain, add durable execution

The single image on Cloud Run, Cloud SQL, the bucket, IAP, Secret Manager and the Alembic job
stay; ADK is a library inside the image. One change: runs move off the web process. A
**worker** service (the same image, a different entrypoint) receives Cloud Tasks pushes, so a
run survives a web instance restart and resumes from the session. The scheduler enqueues runs
instead of starting them in-process. This is what the original migration plan proposed and
what the gap analysis found missing. **Vertex AI Agent Engine** is an optional *publish
target* for an individual exported agent, not the platform's host: governance, tenancy and
approvals live in the control plane.

### 4.11 Observability and evals: add

ADK's OpenTelemetry spans are exported to Cloud Trace, with `run_id`, `agent_id`, `org_id`,
skills loaded, tools called and approvals as attributes. A request's trace continues into the
worker. `run_steps` and `audit_events` remain the business record that users see. Evals use
`adk eval` sets per agent and per skill (triggering and output), run in CI and gate releases.
Sampled real runs become new cases.

## 5. Contracts that do not change

These are the boundaries that keep the rewrite risk low. A change to any of them is out of
scope for the ADK work and needs its own decision.

- Every HTTP route and its answers (`/api/*`, `/api/v1/*`), so the React app, apps, API-key
  clients and the scheduler see no difference.
- The data the screens read: `runs`, `run_steps`, `approvals`, `deliverables`, `usage_events`,
  `audit_events`. Additive columns only.
- Approval semantics: who may decide, four-eyes, the rejection note going back to the agent,
  resuming where the run stopped.
- The agent spec. It is extended additively (`runtime`, skill package refs, MCP grants); every
  existing published version still runs.
- Sessions, roles and workspace isolation.

## 6. Moving without a big bang

> The phase order and the acceptance approach below are superseded by
> `docs/IMPLEMENTATION_ROADMAP.md` (revision 2): ADK starts as an early thin slice, agents
> move to ADK on eval-based equivalence rather than exact parity, new capabilities (skill
> resources, MCP, A2A) are built on the ADK runtime only, and Cloud Tasks, KMS, A2A
> exposure, ADK export and row-level security enforcement are deferred until justified.

**Two runtimes side by side.** Each agent version gets `runtime: "classic" | "adk"`
(default `classic`). Both read the same spec and write the same records. An agent moves by
publishing a version with `runtime: "adk"`; moving back is publishing the previous version.

**Parity before promotion.** The comparison approach used for the Next.js → FastAPI move
applies again: scripted model replies, the same inputs to both runtimes, and step records,
held actions, outputs, deliverables and usage compared. An agent's default flips only when its
scenarios match or each difference is accepted.

| Phase | Scope | Exit criteria |
|---|---|---|
| 0. Spike (2 weeks) | Pin `google-adk`; prove assumptions A1–A7 (§7) on one agent | Each assumption confirmed, or its fallback chosen |
| 1. Kernel | `app/adk/` adapter: compiler, projector, `PlatformLlm`, Postgres sessions, native tools as `FunctionTool`s, L1–L2 skills; single agents with no gates | Parity on the single-agent engine scenarios |
| 2. Governance in the loop | Plugin (limits, DLP, metering), approvals via confirmation, resume after decision; worker service + Cloud Tasks | Parity on approval and resume scenarios; crash-resume test |
| 3. Skill Packages + MCP | Package format, registry fields, migration of existing skills, L3; `mcp` connections + `McpToolset`; OTel to Cloud Trace | Every existing skill migrated and loading; one MCP server in a lighthouse agent |
| 4. Multi-agent + A2A | ADK topologies for teams, `PlatformAgentTool`, `RemoteA2aAgent`, `to_a2a` | Parity on swarm scenarios; one external A2A agent both ways |
| 5. Default and retire | New agents default to `adk`; existing agents moved in batches; ADK export; evals gate in CI | Classic loop and `swarm.py` removed once no published version uses them |
| Later | L4 skill scripts with a sandbox; hosting imported ADK agents as-is; Agent Engine publish target | Sandbox security review passed |

What gets replaced, at most: the inner loop of `orchestrator.py` (about half its 947
lines), `swarm.py` (673), the tool-call adapter in `app/llm/step.py`, and the export runners in
`app/export/bundle.py` (881). That is roughly 2,000 lines of about 23,000 in the backend, and
none of the 37,000 in the frontend.

## 7. Assumptions to prove in phase 0

| # | Assumption | Fallback if it does not hold |
|---|---|---|
| A1 | ADK's skill support (`SkillToolset`, Python ≥ 1.25 per the concept note; experimental) loads packages with L1–L3 | A ~150-line skill adapter in `app/adk/` exposing the same three tools (the note's LangGraph approach) |
| A2 | Tool confirmation (experimental since Python 1.14) can pause, persist, and resume a run from another process | Long-running `FunctionTool` completed by the control plane |
| A3 | A custom `BaseLlm` can carry tool calls, usage and caching for all five providers | ADK's Gemini model for Gemini agents; `PlatformLlm` for the others only |
| A4 | A `SessionService` on our Postgres can be created by Alembic and keyed by run/chat id | ADK's database session service on its own schema, mapped by id |
| A5 | Plugin hooks see every model and tool call, including sub-agents' | Per-agent callbacks set by the compiler |
| A6 | `McpToolset` can be built per run from stored connection settings with tool filtering | MCP client in the adapter, exposed as `FunctionTool`s |
| A7 | `RemoteA2aAgent` / `to_a2a` work behind our API keys and IAP | Expose through the public API; consume through `PlatformAgentTool` |

## 8. Where this departs from the concept note, deliberately

| Concept note | This architecture | Why |
|---|---|---|
| Skills are git-versioned folders, reviewed as code (§4.5, §12.3) | Packages are the format; the platform registry is the system of record, with git import/export | Domain experts author in the product; review, versioning and evals are enforced by the registry |
| Agent definition in code (`agent.py`) | Agent definition is a versioned spec in the database, compiled to ADK at run time | Builders are not engineers; publishing, versions and diffs already exist and are governed |
| ADK's own approval and session handling | Platform approvals and resume, with ADK confirmation and sessions underneath | Four-eyes, roles and audit are enterprise requirements ADK does not provide; ADK's mid-flow resume is its documented weak point |
| Gemini-first with other models through LiteLLM | `PlatformLlm` over the existing gateway | Workspaces already run Claude, OpenAI, Azure and OpenAI-compatible models with per-workspace keys and metering |

## 9. Decisions to record

| ADR | Decision |
|---|---|
| ADR-001 | ADK is the agent kernel; LangGraph is dropped from the plan (supersedes the runtime line in `PYTHON_GCP_MIGRATION_PLAN.md`) |
| ADR-002 | The control plane (lifecycle, governance, approvals, deliverables, onboarding) stays platform-owned; ADK is reached only through `app/adk/` |
| ADR-003 | Skill Packages (open Agent Skills format) are the skill format; the registry governs them |
| ADR-004 | Approvals: platform system of record, ADK tool confirmation as the pause mechanism |
| ADR-005 | Model access through `PlatformLlm` over the existing gateway |
| ADR-006 | Durable execution: worker service on Cloud Tasks; sessions in Postgres |
| ADR-007 | MCP for new enterprise integrations; native tools frozen and retired one by one |
| ADR-008 | The open A2A protocol replaces the home-grown envelope |
