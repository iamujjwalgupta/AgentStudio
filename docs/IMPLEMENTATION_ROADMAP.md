# Agent Studio: implementation roadmap to the target state

| | |
|---|---|
| Status | **Revision 2.** Incorporates the Tech Architect review of revision 1 (commit `4cad401`); the direction in `TARGET_STATE_ARCHITECTURE.md` is approved. Coding starts when the Gate 0 ADRs (§5) are approved |
| Date | 4 December 2026 |
| Inputs | The original TDD (`docs/TECHNICAL_DESIGN_DOCUMENT.md`); the FastAPI + React code; the *Building Skill-Based AI Agents* concept note; `docs/TARGET_STATE_ARCHITECTURE.md`; the review of revision 1 |
| Scope | Local development and validation. No production deployment is assumed; deployment-only work is in the deferred backlog (§4) with the trigger that brings it in |

## What changed from revision 1

| # | Review finding | Change in this revision |
|---|---|---|
| 1 | Exact ADK parity cannot be met: today's loop has behaviours ADK's does not, and ADK changes the model requests | ADK is accepted by **eval-based equivalence** (§1, rule 5). Exact comparison is kept only for control-plane contracts and the event projection |
| 2 | Evals, comparisons and the ADK work all need recorded model replies, and nothing provided them | **Model record/replay** is initiative 1, built first |
| 3 | ADK, the strategic bet, was tested last | An **ADK thin slice** is Phase 2, straight after the safety net |
| 4 | The worker was designed around today's `advance()` | A **runtime-agnostic execution interface** from the first commit (initiative 3) |
| 5 | Skills and MCP built in the platform's own shape would be redone for ADK | Both are built **in ADK's shape**, and new capabilities land on the ADK runtime only (rule 3) |
| 6 | Enterprise identity was missing | **SSO/OIDC and SCIM** are initiative 12 |
| 7 | Hand-made spans in a loop that will be replaced | **OpenTelemetry on the shared layers** (gateway, tools, approvals, queue) with GenAI conventions |
| 8 | Production-only and speculative work inflated the plan | **Cloud Tasks, KMS, A2A exposure, ADK export and row-level security enforcement are deferred**, each with a trigger (§4) |
| 9 | "Don't repeat a step that may have had effects" was a rule, not a mechanism | **Idempotency keys and an action log for every side-effecting action** (rule 7, initiative 3) |
| 10 | Sizes left out the frontend and did not match the schedule | **Re-estimated** in engineer-weeks, split backend, frontend and validation (§2, §3) |

## 1. Ground rules

1. **Nothing that works today changes by default.** Every change ships behind a setting or a
   per-agent flag whose default is today's behaviour. The routes and answers under `/api/*` and
   `/api/v1/*`, and the records the screens read (`runs`, `run_steps`, `approvals`,
   `deliverables`, `usage_events`, `audit_events`), change only additively.
2. **Existing agents keep running unchanged.** A published agent version is never
   reinterpreted. It runs on the runtime it was published for; new behaviour applies only to
   versions published with it.
3. **New capabilities land on the ADK runtime only.** The classic engine is frozen apart from
   fixes and compatibility. Skill resources and scripts (L3, L4), MCP tools and A2A agents need
   `runtime: "adk"`. There is one implementation of each new capability, in ADK's shape, and no
   second one to retire later.
4. **The control plane stays portable.** Run lifecycle, governance, approvals, deliverables,
   the registries and the gateway are plain platform code. Only `app/adk/` imports
   `google.adk`.
5. **Equivalence is measured by evals, not by byte comparison.** An agent may move to ADK when
   its eval suite meets the acceptance bar:
   - **Hard invariants (must hold in every case):**
     - a gated action is always held for approval;
     - no forbidden tool is called;
     - no action runs twice;
     - deliverables have the declared shape.
   - **Soft metrics (within tolerance of the agent's classic baseline):** task success, tool
     choice, cost (+20% at most) and latency (+30% at most).

   Deterministic comparison is used only where behaviour must be identical: API answers, the
   event → `run_steps` projection, approvals and audit records.
6. **Prove it locally.** Every change is proved by:
   - unit tests;
   - integration tests on the test database (`agent_studio_v2`);
   - recorded evals in CI;
   - live evals locally on a model key.

   The real local database is only read. `alembic upgrade` never runs on it; `python -m
   app.db.migrate --check` shows what a migration would do. Work that needs Linux (the
   skill-script sandbox, resource limits) is validated in WSL or in Linux CI, not on Windows.
7. **Every side-effecting action is idempotent or explicitly uncertain.**
   - **Before it runs:** each action that changes something outside the platform gets an
     idempotency key, derived from the run, the step and the tool call, and is recorded as
     *intended*. Afterwards it is recorded as *done*.
   - **After a crash:** an action left *intended* is retried with the same key where the target
     supports keys. Otherwise the run is held for a person to confirm what happened. It is never
     silently repeated or silently failed.
8. **Instrument shared layers, not loops.** Tracing, metering and audit hook into the gateway,
   tool execution, approvals and the queue, which both runtimes use. Nothing is instrumented
   inside a loop that ADK replaces.
9. **Rollback is designed in.**
   - Every migration is additive, with a tested downgrade.
   - Every behaviour has an off switch.
   - Every phase can stop without leaving the platform worse off.

### 1.1 Where the original TDD and the code differ

| TDD commitment | Reality today | Covered by |
|---|---|---|
| MCP client and tool introspection (§4.5) | Not in the Python backend | Initiative 8 |
| Evals harness (§4.8) | Tables exist; no code, no screen | Initiatives 1, 2 |
| Crashed runs resumed after the lease (§7.2) | Nothing resumes them; they are flagged "stuck" after 30 minutes | Initiative 3 |
| Inbound webhooks that fire agents (§6.2) | Not ported; the Next.js route only stored payloads, unauthenticated | Initiative 3 (signed event triggers) |
| `POST /api/v1/approvals/:id/decide` (§6.1) | Not present in either app | Initiative 9 |
| Workspace spend cap (§5.4) | Limits per provider and per agent only | Initiative 11 |
| Skill edits apply to every agent at once (§4.3) | True today; conflicts with the concept note's released versions | ADR-007 |
| Owner, admin, builder, approver roles (§5.1) | Present; there is no SSO, provisioning or platform role | Initiatives 11, 12 |

## 2. Initiatives

**Complexity:**
- **S:** up to 2 engineer-weeks.
- **M:** 3–5.
- **L:** 6–9.
- **XL:** 10 or more.

**Effort** is shown as backend + frontend + validation in engineer-weeks, for engineers who
know the codebase. Validation covers evals, comparisons and screen checks. A 20% contingency is
added in §3, not here.

---

### Initiative 1. Model Record/Replay

**Why.** Evals in recorded mode, the comparison of control-plane contracts, the ADK thin slice
and CI without model keys all need the same ability: capture what a model answered, and serve
it back deterministically. Built once, at the gateway, it serves both runtimes.

**Dependencies.** None. It is the first thing built.

**Design approach.**
- **Where:** a recorder and replayer inside `app/llm`, the one place every model call passes,
  for both the classic engine and `PlatformLlm`.
- **Three modes**, chosen per run or per test:
  - *record:* the call goes to the provider and the request and reply are kept;
  - *replay:* replies are served from a cassette;
  - *scripted:* replies are written by hand, as the engine tests do today.
- **Matching during replay** is by **sequence within a run**, with an optional check on the
  tools offered. It is not by exact request text, because ADK's requests differ from the
  classic engine's.
- **Cassettes** hold:
  - the provider and model;
  - the tools offered;
  - the reply and its usage.

  The **request** is kept as a redacted summary and a hash.
- **Storage:**
  - CI cassettes are files in the repository, built from test data only.
  - Cassettes captured from real runs (for "turn this run into an eval case") are stored per
    workspace, with DLP applied. They are deleted with the run.
- **Usage and cost** are replayed as recorded, so metering and limits behave as in the original
  run.

**Complexity.** M. Effort 2.5–3.5 (2–3 backend + 0 frontend + 0.5 validation).

**Risks.**
- Cassettes capturing customer data. Handled by the test-data-only rule for the repository and
  redaction for captured runs.
- A replay drifting from what was recorded when an agent changes. A drift check fails the eval
  with a clear message instead of serving the wrong reply.

**Local validation.**
- Record a live run on a Gemini key in the test database, replay it with the network disabled,
  and get identical `run_steps`, usage and deliverables.
- A provider matrix with scripted cassettes for Gemini, Claude, OpenAI and Azure (tool calls,
  parallel tool calls, cache tokens).

**Deliverables.**
- `app/llm/replay.py`, the cassette format and a CLI to record and inspect.
- Settings (`MODEL_MODE=live|record|replay|scripted`) and documentation.

**Rollback.** `MODEL_MODE=live` (the default) bypasses it entirely.

---

### Initiative 2. Evals Framework

**Why.**
- Evals are the acceptance gate for every behaviour change, ADK above all (rule 5).
- They let skills be released on evidence (concept note §12.6).
- The TDD claims a harness (§4.8) that does not exist.

**Dependencies.**
- Initiative 1 (recorded mode).
- Uses the existing `agent_eval_suites` and `agent_eval_runs` tables.

**Design approach.**
- **A case:**
  - input and inputs;
  - assertions: expected and forbidden tools, must and must-not include, the deliverable
    shape, approvals expected;
  - optional rubric for an LLM judge.
- **Graders:**
  - rule graders first;
  - an LLM judge as a *signal*, never on its own as a release gate.
- **Hard invariants** (rule 5) are graded on every case automatically.
- **Two modes:** recorded (CI, no key, no cost) and live (local, workspace key, metered,
  capped).
- **Runtime-agnostic:** the same suite runs on `classic` and on `adk`.
- **The equivalence report** compares an agent's ADK results with its classic baseline, using
  the rule 5 bar.
- **ADK `evalset` format:** suites can be imported from and exported to it.
- **Real runs become cases:** "turn this run into an eval case" (from the run page) stores the
  run's cassette and expected outcome.
- **The Evals tab** on the agent page:
  - suites and cases;
  - results by version;
  - the equivalence report.
- **Publish gate:** optional per workspace, off by default.

**Complexity.** L. Effort 6–8 (3–4 backend + 2.5–3 frontend + 0.5–1 validation).

**Risks.**
- Assertions too brittle to be useful: an authoring guide and templates are part of the work.
- Judge noise and cost: the judge is never the only gate, and its spend is capped.
- Too few cases to mean anything: lighthouse agents need at least 15 cases each before the
  ADK work relies on them.

**Local validation.**
- Graders unit-tested on fixed transcripts.
- Recorded suites for the lighthouse agents in `pytest` and in CI.
- A deliberate regression is caught by the gate.
- An equivalence report produced for one agent on both runtimes.

**Deliverables.**
- `app/evals/` (runner, graders, judge, equivalence report) and its routes.
- The Evals tab, the CI job, `evalset` import and export, and an authoring guide.
- Three named lighthouse agents with suites. The candidates are those with at least one gated
  action, one deliverable and one skill, chosen in Phase 0.

**Rollback.** Evals change no agent. The publish gate is off by default per workspace, and the
tab is additive.

---

### Initiative 3. Durable Execution and Idempotent Actions

**Why.**
- Runs execute as tasks inside the web process. A restart strands them, contrary to TDD §7.2.
- A crash can repeat or lose a side effect, such as an email.
- ADK's weak point is mid-flow resume (concept note §9.6), so the platform must own it.

**Dependencies.** None to start. Every later runtime work item builds on its interface.

**Design approach.**
- **Execution interface, runtime-agnostic from the first commit:**
  - **Operations:** `start(run_id)`, `resume(run_id, decision)`, `cancel(run_id)`.
  - **Runtime dispatch:** the executor looks up the version's runtime, `classic` or `adk`.
    Each runtime implements `execute(run, context)` and `resume(run, decision, context)`.
  - **Today's engine becomes the first `classic` implementation,** unchanged inside.
- **Backends:**
  - `inline` (today, and the default);
  - `postgres`: a `run_jobs` table claimed with `for update skip locked`, with priority and a
    **concurrency limit per workspace** for fairness.
- **Worker:** `python -m app.worker`, from the same codebase. It claims jobs, renews the run's
  existing lease, and carries the trace context.
- **Cancellation:** a cancel request is honoured at the next step boundary; held actions are
  withdrawn. The run page gains a Cancel button.
- **Action log and idempotency (rule 7):**
  - **The log:** `action_log` (run, step, tool, idempotency key, state *intended* / *done* /
    *uncertain*, a reference to the result). It is written before and after every
    side-effecting action, on both runtimes, through the shared tool execution layer.
  - **The key:** a hash of the run id, step index and tool call id. It is passed to the target
    where the target supports one:

    | Action | Idempotency mechanism |
    |---|---|
    | `http_request` | `Idempotency-Key` header; repeated only for methods the connection marks idempotent |
    | `send_email` | Deterministic `Message-ID`; the action log prevents a second send |
    | `post_message` (Slack), `post_teams_message` | No native key: action log; an *intended* action after a crash becomes *uncertain* |
    | `sql_execute` | No key on the target: action log; *uncertain* after a crash |
    | `s3_upload_file`, `write_file`, `kv_set` | Deterministic object key or path: naturally idempotent, retried |
    | `jira_create_issue`, `github_create_issue` | Key written into the issue (label or marker); searched before creating again |
    | `invoke_agent` / child runs | Child run keyed by the parent step; never started twice |
    | MCP write tools (initiative 8) | Key in the request metadata; servers without support are treated as *uncertain* |
    | A2A calls (initiative 9) | Deterministic task id |

  - **Uncertain outcomes** are held for a person through the existing approval inbox: "Did this
    happen?". The answer is recorded and the run continues. Nothing is repeated without it.
- **Recovery sweeper:** re-enqueues runs whose lease expired and applies the action-log rules.
- **Scheduler and event triggers:** both enqueue runs instead of starting them. Signed inbound
  webhooks are an additional source (TDD §6.2).

**Complexity.** L. Effort 7–9 (5.5–7 backend + 1 frontend for Cancel and the "did this happen?"
approval + 0.5–1 validation).

**Risks.**
- Effects repeated or lost at the edges. The action log, kill tests and per-tool tests above
  handle it.
- Ordering between an approval decision and its resume job: one job per run at a time, enforced
  by the lease.
- Starvation by long runs: per-workspace concurrency limits.

**Local validation.**
- The worker runs as a second local process.
- **Kill tests at every step boundary.** For each side-effecting action, kill the worker before
  the action, between *intended* and *done*, and after *done*. Then check the outcome: retried
  with the same key, held as *uncertain*, or completed. Nothing may run twice.
- **Load test:** 200 queued runs with scripted replies; none claimed twice, every one finishes.
- **The scheduler comparison**, rerun with the queue on.
- **Cancellation** at each point of a run.

**Deliverables.**
- `app/execution/`: the interface, `inline` and `postgres` backends, the runtime registry.
- `app/worker`, the sweeper and the `run_jobs` and `action_log` migrations.
- Idempotency handling in every side-effecting tool, Cancel, and the "uncertain outcome"
  approval kind.
- The crash test suite and a runbook section.

**Rollback.** `EXECUTION_BACKEND=inline` returns to today's behaviour. Both tables are additive.
The action log stays useful even inline, because it prevents repeated sends after a retry.

---

### Initiative 4. Security Enhancements

**Why.** Known findings:

| Area | Finding |
|---|---|
| Keys | The encryption key for stored secrets is derived from the session-signing secret |
| Limits | Rate limits and sign-in lockout are kept in memory per process |
| Outbound addresses | Connection tests and Slack/Teams webhooks are not address-checked |
| Permissions | Any member can edit connections and apps |
| Sandbox promote | It trusts the approval gates the client sends |
| Tenancy | Isolation between workspaces relies on code alone |
| Prompt injection | A prompt instruction is the only defence |
| PII masking | Off by default |

MCP and A2A add new surfaces.

**Dependencies.** None for items 1–4.

**Design approach (this plan; later items are in §4):**
1. **Key separation.** `ENCRYPTION_KEY` with a key id in every ciphertext, a re-encryption
   command, and old key ids readable until a re-encryption is verified. KMS is deferred.
2. **Shared limits.** Rate limits and sign-in lockout move to Postgres, so they hold across
   the API and the worker.
3. **Known holes:**
   - address checks on connection tests and webhooks;
   - admins edit connections and apps, builders use them;
   - the promote route recomputes gates on the server.
4. **Row-level security in audit mode only.**
   - Policies are written for every workspace table and evaluated in tests.
   - Every violation is listed, including the legitimate cross-workspace paths: shares,
     invitation lookups, skill downloads, the scheduler and the worker.
   - Enforcement is deferred (§4) until this list and a security review justify it.
5. **Untrusted content marking.** Tool, MCP and A2A results reach the model inside explicit
   untrusted-data markers, with a heuristic flag on common injection patterns. A classifier is
   deferred.
6. **A DLP default policy** per workspace (on for new workspaces), with an admin override.

**Complexity.** L. Effort 6–7.5 (4.5–5.5 backend + 0.5–1 frontend for permission messages and
DLP settings + 1 validation).

**Risks.**
- Tighter permissions surprising users: the UI explains each one.
- Key rotation mistakes: a dry-run command and tests on a copy of the test database.

**Local validation.**
- A test per finding that fails before its fix.
- Key rotation on a copy of the test database.
- Limits checked across two processes.
- The full test suite in row-level security audit mode, producing the violation list.

**Deliverables.**
- A fix and a test per item, the rotation command and the row-level security audit report.
- An updated threat model in `docs/`.

**Rollback.** One setting per changed behaviour (`DLP_DEFAULT`, `INJECTION_FLAG`). Key rotation
keeps the old key readable. Audit mode enforces nothing.

---

### Initiative 5. ADK Runtime Adapter

**Why.**
- ADK is the practice's primary framework.
- Testing it early, on a thin slice, is the cheapest way to find what does not fit while the
  plan can still change.

**Dependencies.**
- Initiatives 1 and 2, which make equivalence measurable.
- Initiative 3's interface, which slice B onwards plugs into.

**Design approach.** One package, `app/adk/`, with ADK pinned. It grows in slices:

| Slice | Content |
|---|---|
| **A. Thin slice** (Phase 2) | Spec compiler (published version → `LlmAgent`, instruction from the existing prompt builder, native actions as `FunctionTool`s through the shared tool layer); `PlatformLlm` (custom `BaseLlm` over `app/llm`); Postgres session service (Alembic tables); event projector (ADK events → `run_steps`, usage, deliverables); `runtime: "adk"` registered with the execution interface. Single agents, no gated actions |
| **B. Governance in the loop** (Phase 3) | `PlatformGovernancePlugin` (limits, DLP, metering, allow-list, gates); approvals through tool confirmation, or the long-running-tool fallback chosen in the spike; resume through the worker; "uncertain outcome" handling; skill packages (initiative 7) |
| **C. Teams and default** (Phase 5) | Sequential, parallel and router teams as ADK workflow agents; `PlatformAgentTool` for governed child runs; A2A consumption (initiative 9); `adk` becomes the default for new agents; existing agents moved in batches |

- **Acceptance** for every slice is eval equivalence (rule 5). The projection and the
  control-plane contracts are compared exactly.
- **The builder** shows the runtime of each version to admins.
- **Moving an agent** means republishing it with `runtime: "adk"` once its suite passes.

**Complexity.** XL. Effort 14–18 (12–15 backend + 1.5–2 frontend + 0.5–1 validation; most
validation is in initiative 2's suites).

**Risks.**
- **`PlatformLlm` translation:** ADK speaks Gemini's content types. Converting them to and from
  Claude, OpenAI and Azure is real work. The spike sizes it.
- **Experimental ADK features** (tool confirmation, the skill toolset): pinned, with fallbacks
  chosen in the spike.
- **Cost and latency of ADK's added prompt and turns:** budgets are in rule 5.
- **Version churn:** pinned; an upgrade needs green evals.

**Local validation.**
- Equivalence reports for the lighthouse agents, in recorded and live mode.
- Exact comparison of the projection: the same ADK events always produce the same `run_steps`.
- Kill and resume tests on `adk` through the worker.
- Screen checks of the run page, approvals and chat on `adk` agents.

**Deliverables.**
- `app/adk/` (compiler, `PlatformLlm`, sessions, projector, plugin, `PlatformAgentTool`) and the
  session migrations.
- The runtime field and its builder display, migration tooling and the moving guide.

**Rollback.**
- Per agent: republish the previous version (`classic`).
- Platform-wide: `ADK_RUNTIME_ENABLED=false` refuses to start `adk` runs, with a clear message.
  Agents that need ADK-only capabilities say so instead of running half-equipped.
- The classic engine is removed only when no published version uses it (deferred, §4).

---

### Initiative 6. OpenTelemetry on the Shared Layers

**Why.**
- An OpenTelemetry trace per run is the practice standard (concept note §12.4).
- Instrumenting the shared layers once means both runtimes produce the same trace without
  rework.

**Dependencies.** Initiative 3 (trace context through the queue). ADK's own spans join from
initiative 5.

**Design approach.**
- **The SDK** in the API and the worker; FastAPI, SQLAlchemy and httpx instrumented
  automatically.
- **Spans at the shared layers only,** following OpenTelemetry's **GenAI semantic
  conventions**:
  - the model gateway (`gen_ai.*`: provider, model, tokens, cost);
  - tool execution (tool, risk, gate, idempotency key, outcome);
  - approvals (wait, decision);
  - the queue (enqueue, claim, resume);
  - skill loading.
- **Platform attributes:** `run_id`, `agent_id`, `agent_version`, `org_id`, `runtime`.
- **ADK's own agent spans** become children of the run span.
- **Content** (prompts, outputs, payloads) is **never exported by default.**
- **Exporters:** none (default), file JSONL or console for local work, OTLP (local collector,
  Jaeger, or Langfuse). Cloud Trace is deferred.

**Complexity.** M. Effort 3–4 (2.5–3 backend + 0.5 frontend for the trace id on the run page +
0.5 validation).

**Risks.**
- Data leaking into spans: content off, and a test asserting it.
- Volume on long runs: sampling, and grouping repeated steps.

**Local validation.**
- In-memory exporter tests assert the same span tree for one scripted agent on `classic` and on
  `adk`.
- One trace per run across the web process and the worker, including after an approval.
- No prompt text is exported.

**Deliverables.**
- `app/observability/otel.py`, spans in the shared layers and a conventions document.
- The trace id on the run page for admins.

**Rollback.** `OTEL_EXPORTER=none` (the default).

---

### Initiative 7. SKILL.md Packages (ADK-compatible)

**Why.**
- Skills are database rows with no files, versions or owners, so they can't move between
  frameworks.
- The concept note makes portable skill folders the centre of the architecture (§4).

**Dependencies.**
- Initiative 5 slice A (L3 runs on ADK only).
- Initiative 2 (skill evals).

**Design approach.**
- **Format:** the open Agent Skills format, following **ADK's loader rules exactly**:
  - the folder name equals the `name` in the frontmatter;
  - kebab-case, at most 64 characters;
  - `SKILL.md` with frontmatter, plus `references/`, `assets/` and `scripts/`.
- **Tool names are ADK's:** `load_skill`, `load_skill_resource`, `run_skill_script`.
- **Storage:** an immutable, versioned package in the files bucket (a local folder in
  development).
- **Registry:** the `skills` table gains `version`, `package_uri`, `owner_id` and
  `released_at`; `skill_versions` keeps released versions. Review states and eval status are
  deferred until the skill count justifies them.
- **Version binding:** agents use the **latest released** version (ADR-007), close to today's
  behaviour. Pinning is deferred.
- **Runtime support:**
  - **Classic:** stages L1 and L2 from packages, the same behaviour as today (`load_skill`
    returns `SKILL.md`'s body).
  - **ADK:** L1–L3 through ADK's skill toolset, or the spike's fallback adapter with the same
    tool names.
  - **L4 scripts:** off until a sandbox exists (§4).
- **Validator:** the same rules as ADK's loader, plus path containment and size limits. It is
  shared by the API, the UI and CI.
- **Migration:** each row becomes version `1.0.0`, losslessly; `load_skill` keeps working
  throughout.
- **Import and export:** package zips, and git folders through the API.

**Complexity.** L. Effort 7–8.5 (3.5–4 backend + 3–3.5 frontend for files, versions,
import/export and the editor + 0.5–1 validation).

**Risks.**
- Agents seeing edits differently: "latest released" keeps today's behaviour for released
  skills.
- Path traversal in packages: the validator and tests.
- Large references: per-resource size caps.

**Local validation.**
- The validator against the concept note's example package and malformed ones.
- A dry run migrating every local skill (read from the real database, loaded into the test
  database, bodies compared byte for byte).
- Identical prompts and `load_skill` results for migrated agents on `classic`.
- L3 exercised by evals on `adk`.
- Skill triggering evals for two skills.

**Deliverables.**
- The package module, validator, registry migrations and migration command.
- Skill page changes, import and export, and the authoring standard.

**Rollback.** `SKILLS_SOURCE=rows` reads the old columns, which are kept and back-filled.

---

### Initiative 8. MCP Connector Framework (single stack, ADK-native)

**Why.**
- Each enterprise system is a hand-written tool today.
- The concept note's model is a small generic toolset plus MCP connectors (§3, §4.4).

**Dependencies.**
- Initiative 5 slice B (MCP tools are gated through the plugin, on `adk` only).
- Initiative 11a (the platform owns the allow-list).
- Initiative 3 (idempotency).
- Initiative 4 (address checks).

**Design approach.**
- **One stack: ADK's `McpToolset`** executes MCP calls on the `adk` runtime. The platform
  builds each toolset per run, from a stored connection, filtered to the tools the agent was
  granted. Discovery uses the same library, so nothing else talks MCP.
- **Remote MCP servers over streamable HTTP only.** Local (stdio) servers are not supported
  (§4).
- **The `mcp` connection kind:**
  - the server address (which must be on the platform allow-list);
  - the authentication mode;
  - the discovered tools, with a schema hash.
- **Authentication:**
  - **per-user OAuth 2.1** (authorisation code with PKCE, refresh, tokens encrypted per user):
    the call acts as the person who started the run, or as the agent's owner for scheduled
    runs;
  - **workspace service credentials,** where the server is configured for them;
  - tokens are refreshed by the platform, and expiry surfaces as a clear run error.
- **Governance:**
  - every newly discovered tool is **held for approval until an admin rates its risk**;
  - a change in a server's tools (schema hash) requires re-approval;
  - the plugin applies the allow-list, gates, DLP, metering and audit exactly as for native
    tools;
  - results are untrusted-data marked (initiative 4) and capped in size.
- **Native tools stay.** Each is retired only when an approved MCP server covers it and its
  agents have moved.

**Complexity.** XL. Effort 9–11 (5.5–6.5 backend + 3–3.5 frontend for server setup, OAuth
connect, tool catalogue, risk rating and builder grants + 0.5–1 validation).

**Risks.**
- **OAuth variety across servers.** The spike tries two real servers' flows; servers without
  standard OAuth fall back to service credentials, and others are refused.
- **Hostile servers:** the allow-list, schema pinning, re-approval and untrusted marking.
- **Protocol and SDK churn:** pinned.

**Local validation.**
- A local MCP test server in the test suite (official Python SDK, streamable HTTP), with read
  and write tools and an OAuth stub.
- End to end on `adk`: discovery, rating, grant, a held write tool approved and resumed, an
  idempotency key passed, a tool-list change forcing re-approval, and an oversized result
  capped.

**Deliverables.**
- `app/mcp/` (registry, discovery, OAuth, toolset factory) and the connection type and UI.
- Rating and approval rules, a per-native-tool replacement plan, and ADR-008.

**Rollback.** `MCP_ENABLED=false`. Agents granted MCP tools fail their pre-run check with a clear
message. Native tools are untouched.

---

### Initiative 9. A2A Standardisation (consume first)

**Why.**
- Outside agents are reached through a home-grown `a2a/1.0` envelope that real A2A agents do
  not understand.
- Teams move to ADK in Phase 5, which is when their outside workers need the real protocol.

**Dependencies.** Initiative 5 slice C (teams on ADK); initiative 3 (deterministic task ids).

**Design approach.**
- **Consume:** a team worker or delegation target can be an A2A agent named by its Agent Card
  URL, run as ADK's `RemoteA2aAgent`. Calls are idempotent by task id, and long tasks are
  followed within the run's lease.
- **Approvals API:** `POST /api/v1/approvals/:id/decide` (TDD §6.1) for programmatic callers.
- **The legacy envelope** stays as an adapter per worker until each one moves.
- **Exposing agents** through `to_a2a` is **deferred** (§4) until a named consumer exists.

**Complexity.** M. Effort 3–4 (2–2.5 backend + 0.5–1 frontend for worker setup by card URL +
0.5 validation).

**Risks.**
- Protocol churn: pinned.
- Authentication with outside agents: per worker, encrypted like other connections.

**Local validation.**
- The platform delegates to a local A2A sample agent (SDK, another port), including a
  long-running task.
- Legacy-envelope workers are unchanged in the team evals.
- The approvals API decides a held action.

**Deliverables.** A2A consumption in teams, the approvals API, migration notes for outside
workers, and ADR-009.

**Rollback.** The legacy adapter per worker. The approvals API is additive.

---

### Initiative 10. Agent Observability (views first)

**Why.**
- Builders and admins need to see how each agent and skill performs, where cost goes, and what
  needs attention.
- The skill lifecycle needs load and use rates (concept note §12.3).

**Dependencies.** None for the views. Trace links need initiative 6; skill rates need
initiative 7.

**Design approach.**
- **SQL views** over the platform's own records:
  - success and failure, duration, cost;
  - approval wait and rejection;
  - tool errors;
  - skill loads;
  - *uncertain* outcomes.
- **Screens:** a Health panel on the agent page, and a workspace Operations view.
- **Alerts** through the existing notifications:
  - failure rate;
  - approvals waiting too long;
  - uncertain outcomes;
  - cost spikes.
- **Roll-up tables** only when a view proves too slow (§4).

**Complexity.** M. Effort 3.5–4.5 (1–1.5 backend + 2–2.5 frontend + 0.5 validation).

**Risks.** Slow queries on large run tables: indexes first, roll-ups if needed. Metric
definitions drifting: one definitions document.

**Local validation.**
- Views compared with hand-computed figures on seeded runs.
- Screen checks against the local database, read-only.
- Alerts fired by seeded runs.

**Deliverables.** The views, metrics routes, Health panel, Operations view, alert rules and a
definitions document.

**Rollback.** Additive. Alerts can be switched off.

---

### Initiative 11. Platform Administration and Multi-Workspace Governance

**Why.** Workspaces are sovereign, but nothing governs across them:
- anyone can sign up and create one;
- there is no platform-wide view;
- there is no owner for the MCP allow-list or the shared practice skill library;
- there is no workspace spend cap (TDD §5.4);
- a workspace cannot be suspended.

**Dependencies.**
- 11a: none.
- 11b: initiatives 10 and 12.

**Design approach.**
- **11a: minimal, before MCP (Phase 3).**
  - A `platform_admins` role, granted from the command line only.
  - **Platform policy from a versioned configuration file**, loaded at start and shown read-only
    in the UI:
    - allowed model providers;
    - the MCP server allow-list;
    - DLP minimums;
    - default gates for high-risk tools.
  - Suspend and resume a workspace from the command line.
  - A platform audit log for every platform-admin action.
- **11b: console (Phase 6).**
  - `/admin`: workspace directory, suspend and resume, workspace spend caps, sign-up policy.
  - Policy editing, which moves the configuration file into the database with history.
  - Publishing the shared skill library, and a cross-workspace audit view.
- **Platform admins see metadata, never run contents,** unless a workspace grants access.

**Complexity.** L. Effort 9–11 in total (11a: 2–2.5 backend + 0.5–1 frontend; 11b: 3–3.5
backend + 3–3.5 frontend; plus 0.5 validation).

**Risks.**
- A powerful role: command-line grants only, full audit, no content access.
- Policy surprising a workspace: the policy is shown wherever it applies.

**Local validation.**
- Two seeded workspaces and a platform admin in the test database.
- Policies enforced at run time (a blocked provider, a non-allow-listed MCP server).
- Suspension affects one workspace only.
- Every admin action audited.

**Deliverables.**
- 11a: the role, the policy file and loader, the CLI commands, the platform audit log.
- 11b: the console, spend caps, sign-up policy, the shared library and the operator runbook.

**Rollback.** Policies default to no restriction; removing one restores workspace behaviour. The
console is additive.

---

### Initiative 12. Enterprise Identity: SSO/OIDC and SCIM

**Why.**
- Enterprises sign in with their identity provider and provision access from it.
- Today it is email and password, with IAP in front in production. Neither satisfies an
  enterprise security review.
- Deprovisioning must actually remove access, but sessions are stateless JWTs that cannot be
  revoked.

**Dependencies.** Initiative 11a (who configures identity providers). Server-side sessions are
part of this initiative.

**Design approach.**
- **OIDC sign-in:**
  - Microsoft Entra ID, Google Workspace, Okta or any compliant provider;
  - configured per platform, with email domains mapped to providers;
  - just-in-time account creation;
  - provider groups mapped to workspace roles.
- **Password sign-in** stays available per platform policy (off for domains that use SSO).
- **SCIM 2.0** (`/scim/v2/Users`, `/Groups`):
  - creating, updating and deactivating people;
  - group membership driving workspace roles;
  - deactivation removes memberships **and ends sessions**.
- **Revocable sessions:** a `sessions` table referenced by the cookie, so deprovisioning,
  sign-out and suspension take effect at once. The cookie keeps its name and format, so the
  sign-in contract is unchanged; the token now carries a session id that is also checked.

**Complexity.** L. Effort 7–9 (5–6 backend + 1.5–2 frontend for provider sign-in, domain
discovery and admin configuration + 0.5–1 validation).

**Risks.**
- Provider quirks: tested against a mock provider and two real tenant configurations before
  production.
- Lockout during the switch: password sign-in stays until a domain is verified.
- The session change touching every request: shipped behind a setting, with tokens accepted
  both ways during the change.

**Local validation.**
- A mock OIDC provider in the test suite (sign-in, group mapping, just-in-time creation).
- SCIM conformance tests with a SCIM client.
- Deactivation ending live sessions.
- The existing sign-in, sign-up and invitation tests unchanged.

**Deliverables.**
- `app/identity/` (OIDC, SCIM, the session store) and the sign-in UI for providers.
- The admin configuration, ADR-011 and an operator guide.

**Rollback.** `SSO_ENABLED=false` keeps password sign-in. `SESSION_STORE=stateless` returns to
JWT-only sessions. SCIM endpoints are off unless configured.

---

## 2a. Dependency graph

`A ──► B` means B needs A. Solid lines are hard dependencies; `┄►` marks soft ones (the work can
start, but finishes against the other).

```
 Gate 0 ADRs (001–006) + Spikes 1–3
        │
        ▼
 [1] Record/replay ──► [2] Evals ───────────────────────────────┐
        │                  │                                    │ (acceptance bar
        │                  └┄► skill evals ──► [7]              │  for every slice)
        ▼                                                       ▼
 [3] Execution interface ──┬──► [5A] ADK thin slice ──► [5B] Governance in the loop ──► [5C] Teams, ADK default
     + idempotency         │          │                    │   (approvals, resume,           │
        │                  │          │                    │    uncertain outcomes)          ├──► [9] A2A consume
        │                  │          │                    │                                 │      + approvals API
        ├──► [6] OTel on shared layers┘ (ADK spans join)   │                                 │
        │                                                  ├──► [7] Skill packages (L3 on ADK)
        │                                                  │
 [4] Security 1–3 ──┬──────────────────────────────────────┤
     + RLS audit    │                                      └──► [8] MCP (adk only) ◄── [11a] Platform policy
                    │                                                 ▲                (allow-list owner)
                    │                                                 └── [3] idempotency, [4] address checks
                    │
                    └┄► (RLS enforcement: deferred, decided in Phase 6 from the audit report)

 [10] Observability views ◄┄ [6] trace links, [7] skill rates     (can start any time after Phase 1)

 [11a] Platform policy ──► [12] SSO/OIDC + SCIM + sessions ──► [11b] Admin console ◄── [10]
```

**Critical path:** 1 → 2 → 3 → 5A → 5B → 8 → 5C. Initiatives 4, 6 and 10 run alongside it;
7 and 11a run alongside 5B; 12 and 11b can start once 11a exists, with a fourth engineer.

## 3. Revised phase plan

Calendar estimates assume **three engineers** (one leaning frontend) and a Tech Architect
reviewing. Effort figures include a **20% contingency**.

| Phase | Weeks | Content | Effort (eng-weeks, incl. contingency) |
|---|---|---|---|
| **0. Decisions and spikes** | 2–3 | Gate 0 ADRs (§5); the top three spikes (§6); then two smaller spikes: ADK's skill toolset (assumption A1) and MCP OAuth against two real servers; name the lighthouse agents | 5–7 |
| **1. Safety net and foundations** | 6–8 | 1 Record/replay; 2 Evals (core, recorded mode, CI, Evals tab); 3 Durable execution + idempotency (interface, Postgres backend, worker, action log, Cancel, uncertain outcomes); 4 Security items 1–3 and row-level security audit; 6 OpenTelemetry on the shared layers | 31–39 |
| **2. ADK thin slice** | 4–5 | 5A: compiler, `PlatformLlm`, sessions, projector; single agents without gates on `adk` behind the flag; equivalence reports for the lighthouse agents without gated actions | 10–12 |
| **3. Governance in the loop, skills, platform policy** | 6–7 | 5B: plugin, approvals, resume, uncertain outcomes on `adk`; 7 Skill packages; 11a Minimal platform administration; 4 items 5–6 (untrusted marking, DLP default) | 20–24 |
| **4. MCP** | 4–5 | 8 MCP on `adk` with per-user OAuth; 10 Observability views | 15–19 |
| **5. ADK by default** | 4–5 | 5C: teams and delegation on ADK, `adk` the default for new agents, existing agents moved in batches as their suites pass; 9 A2A consumption and the approvals API | 9–12 |
| **6. Enterprise identity and governance** | 6–7 | 12 SSO/OIDC, SCIM, revocable sessions; 11b Console, spend caps, sign-up policy, shared library; a decision on row-level security enforcement from the audit report | 15–19 |
| **Total** | **32–40** | | **105–132** |

Revision 1's initiative sizes summed to about 37–55 engineer-weeks against a schedule of
roughly 100–130. This revision's sizes include frontend, validation and contingency, so the
two now agree: three engineers for 32–40 weeks is about 96–120 engineer-weeks of capacity.
Phases 3 and 4 overlap by about two weeks, and Phases 5 and 6 can run in parallel with a fourth
engineer.

### Exit criteria by phase

| Phase | Exit when |
|---|---|
| 0 | Gate 0 ADRs approved; each spike has a written go, fallback or stop; three lighthouse agents named |
| 1 | A recorded run replays identically with the network off; recorded suites (at least 15 cases per lighthouse agent) run in CI; the kill tests pass at every step boundary with nothing repeated; Cancel works; traces cross web → worker with no content exported; security fixes merged; row-level security audit report produced; **nothing changed for existing agents** (contract comparison and full suites green) |
| 2 | Lighthouse agents without gated actions meet the equivalence bar on `adk` in recorded and live mode; the projection compares exactly; `ADK_RUNTIME_ENABLED=false` verified |
| 3 | Gated agents meet the bar on `adk` (hard invariants in every case); approvals pause and resume across processes; all local skills migrated in a dry run with identical classic prompts; L3 on `adk`; platform policy enforced at run time |
| 4 | A lighthouse agent uses an MCP server end to end with per-user OAuth, a held write tool approved and resumed, and its idempotency key passed; a tool change forces re-approval; `MCP_ENABLED=false` verified |
| 5 | Team evals meet the bar on `adk`; new agents default to `adk`; at least the lighthouse agents moved; an outside A2A agent called; legacy workers unchanged |
| 6 | SSO and SCIM pass against the mock provider, and deactivation ends sessions; console actions audited; row-level security enforcement decided with its evidence; the platform is ready for a production deployment decision (outside this plan) |

### Backward-compatibility checklist (every phase exit)

- [ ] Every `/api/*` and `/api/v1/*` answer is unchanged for existing data (contract fixtures).
- [ ] Existing published agents run on their original runtime with unchanged results (their
      recorded suites).
- [ ] Approvals unchanged:
  - [ ] inbox;
  - [ ] four-eyes;
  - [ ] the rejection note reaches the agent;
  - [ ] resume;
  - [ ] "turn into a skill".
- [ ] Audit entries for the same actions unchanged in action, entity and detail.
- [ ] Deliverables and their Excel, PDF and PowerPoint files unchanged for their fixtures.
- [ ] Apps hub, bridge SDK and proxy unchanged.
- [ ] Sign-in, sign-up and invitations unchanged unless SSO is enabled.
- [ ] Migrations additive, with downgrades tested.
- [ ] Every new behaviour's off switch verified.

## 4. Deferred backlog, with triggers

| Item | Deferred until | Interim |
|---|---|---|
| Cloud Tasks backend | The Postgres queue misses its latency or throughput targets, or operations mandate a managed queue | Postgres queue (Cloud SQL in production) |
| KMS for the encryption key | A production deployment, or a security review requires it | Separate `ENCRYPTION_KEY` with key ids and rotation |
| Exposing agents over A2A (`to_a2a`) | A named consumer and a security review of exposed agents | The public API with API keys |
| ADK export target | A customer needs to run an agent outside the platform | Today's export packages |
| Row-level security enforcement | The audit report and a security review justify it, possibly scoped to the most sensitive tables | Code-level isolation, audit mode in tests |
| Skill scripts (L4) and their sandbox | Authors need scripts, and a Linux sandbox design passes review | L4 off |
| Local (stdio) MCP servers | A specific need, approved by security | Remote HTTP servers only |
| Skill version pinning, review states, eval status | Regulated agents need pinning, or the skill count needs review workflow | Latest released version, released flag |
| Injection classifier | The flag's false-negative rate is shown to matter | Untrusted marking + heuristic flag |
| Observability roll-up tables | A view is too slow at real volumes | SQL views + indexes |
| Cloud Trace, Vertex AI Agent Engine | A production deployment | OTLP to a local collector or Langfuse |
| Removing the classic engine | No published version has used it for a release cycle | Classic frozen (rule 3) |
| Jira `/rest/api/3/search/jql` in exported agents: the Node and Python `jira_search_issues` templates in `src/lib/agent-exporter.ts`, the Next.js tool in `src/lib/tools.ts`, then `backend/app/export/templates.json` regenerated (`node backend/tests/fixtures/make_export_templates.mjs`) and the export vectors checked | Next after Phase 1b items 6–8, or sooner if someone exports an agent that searches Jira | Exported packages and the Next.js tool still call the retired `/rest/api/3/search` (Jira Cloud answers 410). The Python backend's tools moved in Phase 1b item 5 |

## 5. ADRs

### Gate 0: approved before any coding starts

| ADR | Decision | Why it gates coding |
|---|---|---|
| **ADR-001** ADK as the agent kernel | ADK replaces the inner loop; LangGraph is dropped from the plan (supersedes `PYTHON_GCP_MIGRATION_PLAN.md`'s runtime choice); the classic engine is frozen for new capabilities (rule 3) | Every phase builds toward it |
| **ADR-002** The ADK integration boundary | `app/adk/` is the only importer; published specs compile to ADK at run time; models through `PlatformLlm` over the existing gateway; runtime chosen per agent version; ADK pinned | Fixes the size of the rewrite and the compatibility promise |
| **ADR-003** Eval-based equivalence | The rule 5 bar (hard invariants, soft tolerances); exact comparison only for contracts and the projection | Decides when ADK work is "done"; initiative 2 is built to it |
| **ADR-004** Model record/replay | At the gateway; sequence matching; cassette contents; test-data-only cassettes in the repository; redaction and retention for captured runs | Initiative 1 is the first code written |
| **ADR-005** Execution interface and queue | Runtime-agnostic interface (`start`, `resume`, `cancel` → runtime `execute`/`resume`); Postgres queue with per-workspace concurrency; `inline` default; Cloud Tasks deferred | Initiative 3's first commit defines it |
| **ADR-006** Idempotency and uncertain outcomes | Keys for every side-effecting action; the action log; per-tool mechanisms (§2, initiative 3); uncertain outcomes held for a person, never repeated | Touches every side-effecting tool from Phase 1 |

### Approved before the phase that needs them

| ADR | Decision | Needed by |
|---|---|---|
| ADR-007 Skill packages | Open Agent Skills format with ADK's loader rules and tool names; the registry as system of record; latest-released binding; L4 deferred | Phase 3 |
| ADR-008 MCP | Remote HTTP only; one stack through ADK's `McpToolset`, on `adk` only; per-user OAuth plus service credentials; platform allow-list; new tools held until rated; schema pinning | Phase 3 (design), Phase 4 (build) |
| ADR-009 A2A | Consume through Agent Cards as `RemoteA2aAgent`; legacy envelope adapter; exposure deferred | Phase 5 |
| ADR-010 Observability conventions | OpenTelemetry GenAI conventions at the shared layers; content off by default; exporters | Phase 1 (before initiative 6 starts) |
| ADR-011 Enterprise identity | OIDC providers and domain mapping; SCIM; revocable server-side sessions; group → role mapping | Phase 6 |
| ADR-012 Tenancy and platform administration | Platform admin role without content access; platform policy file; row-level security audit now, enforcement decided on evidence | Phase 3 (11a), Phase 6 (11b) |

## 6. The three spikes to start now

Each is time-boxed, runs on a branch, and ends with a written go / fallback / stop and the code
worth keeping.

### Spike 1. ADK thin slice, end to end (5–7 days)

**Question.** Can a real published agent run on ADK through our layers with acceptable fidelity,
cost and latency?

**Do.**
- Pin `google-adk`.
- Compile one lighthouse agent's spec (no gated actions) to an `LlmAgent`.
- Run it through a first `PlatformLlm`:
  - Gemini first, then Claude, covering tool calls, parallel tool calls, usage and cache
    tokens;
  - native actions as `FunctionTool`s via the shared tool layer.
- Project the events into `run_steps` and usage in the test database.
- Compare with the classic run of the same inputs: same tools used, same deliverable shape,
  cost and latency.

**Done when** the agent completes on both providers, and the projected run reads correctly on
the run page. The cost and latency difference is measured, and the `PlatformLlm` translation
work is sized.

### Spike 2. Approval pause and resume across processes (4–5 days)

**Question.** Can an ADK run stop at a gated action, persist, and resume correctly in a
different process after a person decides, without the action running twice?

**Do.**
- A gated `FunctionTool` through tool confirmation, with the session in the Postgres session
  service.
- End the process, decide through the existing approval route, and resume in a new process.
- Repeat with the long-running-tool fallback.
- Add the first action-log entry (intended / done) and kill the process between the two.

**Done when** one mechanism is chosen, with approve, reject (the note reaches the model), and
kill-before / kill-after cases all behaving per rule 7. This settles assumptions A2 and A4.

### Spike 3. Record/replay and equivalence on both runtimes (4–5 days)

**Question.** Can one recorded cassette drive the classic engine and the ADK slice
deterministically, and can an eval suite grade both?

**Do.**
- A minimal recorder and replayer in `app/llm` with sequence matching.
- Record a live classic run of a lighthouse agent.
- Replay it on classic with the network off and check identical records.
- Replay scripted equivalents on ADK.
- Run five rule-graded cases on both and produce a first equivalence report.

**Done when** replay is deterministic on classic, works on ADK with sequence matching, and the
report shows the hard invariants and soft metrics as ADR-003 defines them.

The smaller Phase 0 spikes follow these: ADK's skill toolset (A1) and MCP OAuth against two
real servers. They inform ADR-007 and ADR-008 without blocking Phase 1.
