# Governance location: adapter boundary or ADK plugin

Date: 2026-12-10. Status: **final recommendation, for Tech Architect sign-off.** It
confirms programme decision 2 and the ADR-002 §2.6 amendment.

**Recommendation:**
- Governance rules are enforced **in the adapter boundary**: `PlatformLlm`, `PlatformTool`
  and the run driver call shared platform rules.
- An ADK plugin is **not** used to enforce rules.
- One small observer plugin is added in Phase 2 as a **tripwire**. It enforces nothing; it
  fails the run if anything reaches ADK's model or tool execution without passing through
  the adapter.

---

## 1. What "governance" covers

These are the rules every run must obey, on either runtime:

| Rule | Classic today (`app/engine/orchestrator.py`, `advance`) | ADK in the spikes |
|---|---|---|
| Usage limits before every model call | `assert_within_limits` | `PlatformLlm` |
| Step budget, warning, one last call without tools | inline in `advance` | `PlatformLlm` |
| Metering after every model call | `record_usage` | `PlatformLlm` |
| Allow-list: only granted tools and runtime tools | `model_tools` | compiler (`_setup`, `model_tools`) |
| Approval gate (risk floor, spec gate) | `effective_gate` | `_setup` → `PlatformTool(gated=…)` |
| Preflight before approval (`ToolDef.check`) | inline | `PlatformTool._gate` |
| DLP and size cap on tool output | `apply_dlp`, `safe_trim_tool_output` | `PlatformLlm.to_messages` |
| Repeated-failure stop | inline | `PlatformTool` |
| Action log (ADR-006) | Phase 1b | `actions.py` (gated calls only) |
| End-of-turn checks (deliverable, figures, untried actions) | inline in `advance` | `runtime._drive` (a copy) |

---

## 2. The two options

**A. Adapter boundary (recommended).**
- The rules are plain Python in `app/engine/`, extracted from `advance` into a shared module.
- Classic calls them directly.
- On ADK they are called by the classes ADK must go through anyway: `PlatformLlm` (ADK's only
  model), `PlatformTool` (its only tools) and the driver around `Runner.run_async`.

**B. ADK plugin.**
- A `PlatformGovernancePlugin(BasePlugin)` registered on the `App`, as ADR-002 §2.6 first
  proposed.
- ADK 2.15.1's `BasePlugin` offers `before_run`, `before_model` and `after_model`,
  `before_tool` and `after_tool`, `on_tool_error`, `on_event`, and the agent and run
  callbacks.
- The plugin would call the same rules from those callbacks.

---

## 3. Comparison

| Criterion | A. Adapter | B. Plugin |
|---|---|---|
| **Number of enforcement paths** | **One.** The shared rules are called from the shared layers both runtimes use. The rules and their call order can be tested once. | Two. Classic calls the rules inline; ADK calls them from callbacks. The order and the conditions are written twice, and must be kept equal by tests. |
| **Can a call bypass it?** | Not without bypassing the adapter. A model call that is not `PlatformLlm` reaches no provider key; a tool that is not `PlatformTool` cannot be compiled in (compile-time check, triage §1). | Only callbacks that fire are enforced. Anything ADK runs outside its callback path is not covered. |
| **The approval gate** | Lives where the call id, the arguments and the approval row are already at hand (`PlatformTool.run_async`), and returns the pending response there. | Possible (the `before_tool` callback receives the tool context and can request confirmation), but the gate's state is split between the plugin and the tool: the decision would be in the plugin while the execution stays in the tool. |
| **Evidence** | **Proven.** Spikes 1–3 ran this way: 10/10 equivalence, approvals across processes, crash safety, identical requests under strict replay. | Unproven. Assumption A5 (plugins see every sub-agent and tool call) was never tested, because the spikes did not need it. |
| **ADK surface we depend on** | `BaseLlm`, `BaseTool`, `BaseSessionService`, `App` and `Runner`. These are already required. | The same, **plus** `BasePlugin` and its callback contract: one more API to track on every ADK upgrade. |
| **Testability** | The rules are tested without ADK installed, as plain functions, like classic's tests today. | Testing the rules needs an ADK `App` and `Runner` around them. |
| **Teams and sub-agents** (later) | Every sub-agent is compiled with `PlatformLlm` and `PlatformTool`; the compiler guarantees it. | Its advantage: one registration covers all sub-agents, with nothing to re-attach. This matters less here, because our compiler builds every agent anyway. |
| **MCP toolsets** (Phase 4) | MCP tools are wrapped as `PlatformTool`s (a `PlatformMcpToolset`), so they get the gate, the action log and DLP like any tool. | The plugin sees MCP tools through `before_tool`. But the action log and the class-D handling still need the wrapper, so the plugin does not remove the work. |
| **ADK-native features we do not use** (built-in Google tools, code execution, live/bidi streaming, A2A remote agents) | Refused at compile time until each is wrapped and governed. | They might be covered by callbacks. The coverage would depend on each feature's internals, and would have to be verified each time. |

---

## 4. Decision and justification

**A, the adapter boundary,** for four reasons:
1. **One enforcement path for both runtimes.** The rules are extracted once from `advance`
   and called by classic and by the adapter. A rule change is made, reviewed and tested once.
   A plugin would make the ADK path a second implementation of classic's order of checks,
   which is the drift the equivalence gate exists to catch.
2. **Fail-closed by construction.** ADK has no route to a model or a tool except through our
   classes. The plugin is fail-open by nature: it enforces only what its callbacks observe.
3. **It is what was proven.** All Phase 0 evidence (G1, G3–G6, provisional G7) was obtained
   with governance in the adapter. Moving it into a plugin would invalidate that evidence and
   need a re-run.
4. **Fewer ADK contracts.** One less ADK API to track across upgrades. That matters because
   ADK is pinned, and every upgrade must pass the strict replay and the eval suites
   (ADR-001 amendment).

**What A costs, and how it is handled:**
- **Governance must be extracted from `advance` into a shared module.** This is needed
  anyway: the spike's runtime copies classic's end-of-turn checks
  ([spike-code-triage.md](spike-code-triage.md)). Phase 1b and Phase 2 work.
- **Every new kind of ADK agent or tool must be compiled through our classes.** It is
  enforced by a compile-time check (every tool a `PlatformTool`, every model a
  `PlatformLlm`).

**The tripwire plugin** (Phase 2, about 30 lines):
- It is registered on every `App`.
- Its `before_model` and `before_tool` callbacks assert that the model is a `PlatformLlm`
  and the tool a `PlatformTool`. Otherwise they stop the run with an audited error.
- It enforces no rule itself.
- It is defence in depth against a future ADK version, or a dynamic toolset, adding a path
  around the adapter.

**When to revisit:** only if the platform adopts an ADK feature that cannot be wrapped as
`PlatformLlm` or `PlatformTool` (for example live/bidi streaming). Then decide per feature,
with its own equivalence evidence.

---

## 5. Changes this makes to ADR-002

- **§2.1:** `plugin.py` becomes `tripwire.py` (observer only).
- **§2.6:** replaced by amendment 4 (already recorded), with this document as its
  justification.
- **§3:** the "Per-agent callbacks" alternative is dropped. The plugin option moves to the
  alternatives with the reasons above.
- **§5, risk "plugin hooks miss sub-agent or tool calls":** replaced by "a path around the
  adapter". The mitigation is the compile-time check plus the tripwire.
