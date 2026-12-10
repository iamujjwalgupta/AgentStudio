# ADR-001: Google ADK as the agent kernel

| | |
|---|---|
| Status | Proposed, amended after Phase 0: accepted by the programme 2026-12-10, Tech Architect sign-off pending |
| Decides | Which framework runs an agent's inner loop (model ↔ tools ↔ skills), and what happens to today's engine |
| Depends on | Phase 0 go/no-go (`phase-0-plan.md` §3) |
| Supersedes | The agent-runtime line of `docs/PYTHON_GCP_MIGRATION_PLAN.md` ("LangGraph for the agent runtime") |

## 1. Context

- **The practice's direction:**
  - The concept note's reference architecture keeps skills, tools, guardrails and evals in a
    portable core, with the framework as a thin adapter (§7).
  - The practice supports LangGraph, Google ADK and Microsoft Agent Framework.
  - For this platform, **ADK has been named the primary framework.**
- **Today's engine** (`app/engine/orchestrator.py`, 947 lines; `app/engine/swarm.py`, 673
  lines) is a line-for-line port of the Next.js engine. It works and is well tested against
  the Node app, but it is no framework: no native skills, MCP, A2A, workflow agents or
  evaluation tooling.
- **LangGraph** appears only in a developer test graph (`app/runtime/graphs/smoke.py`). The
  migration plan named it as the runtime, but no agent runs on it.
- **The platform's value** sits mostly outside the loop:
  - run lifecycle, governance, approvals, deliverables, app onboarding and audit;
  - about 21,000 of the backend's 23,000 lines, and all 37,000 frontend lines.

## 2. Decision (recommended)

1. **ADK runs the inner agent loop** of agents published with `runtime: "adk"`. That covers the
   model ↔ tool cycle, skill loading, multi-agent topologies, and later MCP and A2A.
2. **The platform remains the control plane:** lifecycle, governance, approvals, deliverables,
   registries, the gateway and onboarding (ADR-002).
3. **The classic engine is frozen for new capabilities.** It receives fixes and compatibility
   work only. Skill resources and scripts, MCP and A2A are built for ADK only.
4. **LangGraph is dropped from the plan.** The smoke graph and its dependency are removed when
   the ADK thin slice lands.
5. **Existing published agents keep running on classic** until each is republished on ADK
   after passing ADR-003's bar. The classic engine is removed only when no published version
   uses it for a full release cycle.

## 3. Why ADK

| Criterion | ADK | Fit for this platform |
|---|---|---|
| Practice alignment | Named primary; GCP and Gemini-first; the platform deploys to Cloud Run with Gemini as default | Strong |
| Agent Skills | Native skill toolset with progressive disclosure (experimental) | Strong, with a fallback |
| MCP | `McpToolset` | Strong |
| A2A | `RemoteA2aAgent`, `to_a2a` | Strong |
| Multi-agent | Sequential, parallel and loop agents; sub-agents; agent-as-tool | Matches today's team strategies |
| Hooks for governance | Plugins and callbacks around every model and tool call | Fits a governance plugin over existing rules |
| Human approval | Tool confirmation (experimental since Python 1.14) | Usable with a fallback (ADR-002) |
| Durable resume | Session-level; weaker mid-flow than LangGraph (concept note §9.6) | Mitigated: the platform owns resume (ADR-005) |
| Non-Gemini models | Through LiteLLM, or a custom model class | Mitigated: `PlatformLlm` over our gateway (ADR-002) |

## 4. Alternatives considered

| Option | For | Against | Verdict |
|---|---|---|---|
| **A. Keep the classic engine as the kernel**; adopt Agent Skills, MCP and A2A at the platform layer | No migration risk; the engine is proven | Builds and maintains our own implementation of every standard; diverges from the practice's framework; no workflow agents or evaluation tooling for free | **Fallback** if Phase 0 stops ADK (§7) |
| **B. LangGraph** (as the migration plan proposed) | Strongest durable resume; cloud-neutral; already a dependency | Skills need our own adapter; not the practice's primary choice for this platform; still a full loop rewrite | Rejected: same rewrite, weaker alignment |
| **C. Microsoft Agent Framework** | Native skills, durable workflows, approvals; GA | Azure-aligned; this platform is GCP; Python SDK churn | Rejected for this platform |
| **D. ADK** (recommended) | Alignment, native standards, hooks, deploy path | Experimental pieces; weaker mid-flow resume; Gemini-first | **Recommended**, conditional on Phase 0 |
| E. ADK as an export target only (keep classic for runs) | Low risk | The platform's own runs gain nothing; two semantics to maintain | Rejected |

## 5. Consequences

**Positive.**
- One framework for the practice and the platform.
- Standards (skills, MCP, A2A) come from ADK, not from our own code.
- Engineers can move between client work and the platform.

**Negative.**
- Two runtimes coexist during the migration.
- The adapter must translate between ADK's Gemini-shaped types and our gateway.
- We depend on ADK's release cadence and its experimental features.

**Neutral.** Agents remain defined by versioned specs in the database (ADR-002), not by ADK
code. That departs deliberately from the concept note's code-first examples.

## 6. Risks and mitigations

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| ADK's experimental features change or break (tool confirmation, skills) | Medium | Medium | Pin the version; upgrade only with green evals; fallbacks in ADR-002 |
| ADK adds cost or latency (its own instruction, extra turns) | Medium | Medium | Measured in Spike 1; tolerances in ADR-003; tune the compiled instruction |
| Behaviour differs from classic in ways users notice | High (some) | Medium | Eval-based equivalence per agent (ADR-003); agents move one by one; republishing the old version rolls back |
| Two runtimes become permanent | Medium | Medium | Classic frozen (no new capabilities); a removal trigger in the roadmap §4 |
| Non-Gemini providers poorly supported | Medium | High for Claude/OpenAI workspaces | `PlatformLlm` (ADR-002); Gemini-only fallback (G1/G2) |

## 7. If Phase 0 says no

If the go/no-go stops ADK (G3, G4 or G8 fail without a fallback), the decision becomes **option
A**:
- The classic engine stays the kernel.
- Agent Skills packages, MCP (through the official Python SDK) and A2A (through the A2A SDK) are
  adopted at the platform layer.
- A small skill adapter is built.
- The roadmap is re-planned as revision 3.

The control plane, evals, durable execution and idempotency are unaffected (ADR-003 to
ADR-006 stand either way).

## 8. Evidence required for acceptance

- Phase 0 go/no-go result, with the reports for Spikes 1–3 attached (`docs/adr/evidence/`).

## 9. Tech Architect sign-off questions

1. **The decision:** do you confirm ADK as the kernel *for this platform*, given the practice
   supports three frameworks? Is a per-engagement ADR still needed for client builds, as the
   concept note §11.2 requires?
2. **Freezing classic:** is it acceptable that new capabilities (skill resources, MCP, A2A)
   are available only to agents moved to ADK, even if some agents move late?
3. **LangGraph:** is it acceptable to remove it, and to formally supersede the runtime choice in
   `PYTHON_GCP_MIGRATION_PLAN.md`?
4. **Fallback:** do you accept option A as the fallback if Phase 0 stops ADK, rather than
   LangGraph?
5. **Removal trigger:** is "no published version on classic for one release cycle" the right
   trigger to remove the classic engine, or is a dated deadline needed?

## Amendments after Phase 0

Accepted by the programme on 2026-12-10, **pending Tech Architect sign-off**. Evidence: `evidence/phase-0-closeout.md` and the spike reports it links.

1. **Go with conditions** (close-out §1, conditions C1–C6). Proven on Gemini. Claude is open: until it passes, non-Gemini agents stay on classic (the fallback path in §7).
2. **ADK is pinned to an exact version** (google-adk 2.15.1 today). An upgrade passes, in order, the recorded suites, the strict cross-runtime replay (ADR-004) and a live equivalence sample.
3. **Dependency strategy:** ADK joins the app's lock, and three transitive packages are held at the versions ADK supports. They are recorded as explicit constraints:

   | Package | Before | Held at | Because |
   |---|---|---|---|
   | websockets | 17.4 | 15.0.1 | ADK requires `<16` |
   | tenacity | 9.2.1 | 9.1.4 | google-genai (via ADK) requires `<9.2.0` |
   | opentelemetry-api, -sdk, -proto, -exporter-otlp-proto-common, -exporter-otlp-proto-http | 1.45.3 | 1.45.2 | ADK requires `<=1.45.2` |
   | opentelemetry-semantic-conventions, -exporter-http-transport, -exporter-otlp-common | 0.66b3 | 0.66b2 | follow the above |

   - **Added:** 15 packages: google-adk, google-genai, google-auth, authlib, joserfc, jsonschema, jsonschema-specifications, referencing, rpds-py, pyasn1, pyasn1-modules, aiosqlite, graphviz, watchdog and attrs.
   - **Unaffected:** no direct app dependency changes version.
   - **Lifting the holds:** the constraints are removed when ADK lifts its caps.
   - **Fallback:** override ADK's caps instead, but only after a security advisory or a needed feature makes it necessary, and only with the ADK suites green.
