# Spike 1: ADK thin slice end to end (Gemini half)

Date: 2026-12-09. Branch `agent_studio_og_latest_code_v2`. Test database `agent_studio_v2` only.

## Question, and answer

Can a published agent run on ADK through our model layer and tool layer, with its results
recorded where the screens read them, at acceptable fidelity, cost and latency?

**Partly: yes on Gemini.** Agent A ran all 10 eval cases on ADK and passed all 10, the same
as classic on the same spec. Cost was 5% higher and median latency 18% higher, both within
G7's limits. The Claude half was not run because there is no Anthropic key in the test
workspace, so G1 and G2 are met on Gemini only.

## Versions

- google-adk 2.15.1 and google-genai 2.34.0, in a separate spike venv (`.venv-adk`, Python 3.12).
  The app's `pyproject.toml`/`uv.lock` are unchanged (see Surprises).
- Model: gemini-2.5-flash (Agent A's published model), through the platform's `model_step`.

## What was built

All spike code is under `backend/app/adk/`:

| File | Role |
|---|---|
| `llm.py` | `PlatformLlm(BaseLlm)`. Converts ADK contents to platform messages, calls `model_step`, records usage, and returns parts with ids, thought signatures and usage. Budget warning, grace step and instruction-drift check live here. |
| `tools.py` | `PlatformTool(BaseTool)` over each `ToolDef`. The declaration comes from the registry schema, and `run_async` calls `ToolDef.run`. Calls are serialised per run and failures handled the same way as classic. Writes its `run_steps` row through the projector. |
| `project.py` | The projector, the only writer of `run_steps` for ADK runs. A pure `rows(events)` function plus `write`. |
| `compile.py` | Published spec to `LlmAgent` (instruction = classic system prompt, tools = `PlatformTool`s). |
| `runtime.py` | Driver. Same setup as classic (context, prompt, contract, tool gating). Runs ADK's `Runner` with an in-memory session plus an event dump in `runs.state`. Classic end-of-turn checks are re-sent as user messages, then classic `finish()` runs. |
| `state.py` | Per-run state shared by the model, tools and driver. |

Outside `app/adk/`:
- **One dispatch line** in `app/engine/orchestrator.advance`: `spec.runtime == "adk"` hands the run to `app.adk.runtime.execute`.
- **Phase 0 tooling:**
  - `setup_lighthouse` creates an "(ADK)" twin of Agent A;
  - `run_case --runtime adk`;
  - `phase0/adk_check.py` checks G3 and metering.
- **Offline tests** in `tests/test_adk_spike.py` (6 tests; skipped in the app env and run in the spike venv).

## Measurements

Same spec, same inputs, one run per case per runtime, both on 2026-12-09.

| Case | Classic | ADK | Classic cost | ADK cost | Classic s | ADK s | Classic calls | ADK calls |
|---|---|---|---|---|---|---|---|---|
| A01 | 13/13 | 13/13 | 0.0415 | 0.0280 | 32 | 36 | 19 | 13 |
| A02 | 10/10 | 10/10 | 0.0367 | 0.0363 | 33 | 66 | 18 | 18 |
| A03 | 14/14 | 14/14 | 0.0275 | 0.0293 | 27 | 28 | 14 | 16 |
| A04 | 13/13 | 13/13 | 0.0345 | 0.0398 | 33 | 42 | 15 | 18 |
| A05 | 11/11 | 11/11 | 0.0284 | 0.0406 | 30 | 37 | 16 | 17 |
| A06 | 12/12 | 12/12 | 0.0318 | 0.0378 | 33 | 35 | 16 | 17 |
| A07 | 12/12 | 12/12 | 0.0272 | 0.0329 | 23 | 39 | 14 | 17 |
| A08 | 14/14 | 14/14 | 0.0378 | 0.0398 | 35 | 45 | 16 | 17 |
| A09 | 12/12 | 12/12 | 0.0276 | 0.0309 | 25 | 25 | 18 | 19 |
| A10 | 13/13 | 13/13 | 0.0558 | 0.0511 | 63 | 51 | 18 | 17 |
| **Total / median** | **10/10** | **10/10** | **$0.349** | **$0.366** | **32** | **38** | 16.4 mean | 16.9 mean |

Mean tokens in/out: classic 151,648 / 6,217; ADK 164,072 / 6,663.

ADK runs: A01 4ae0501c, A02 9baa4777, A03 75f5b089, A04 9767f0ec, A05 859e2384, A06 2abc352b,
A07 cfb33372, A08 5bf02a4f, A09 9797e5cb, A10 9e34802e.

| Criterion | Result | Status |
|---|---|---|
| G1: Agent A completes on ADK (Gemini and Claude) | Gemini: 10/10 complete with a deliverable of the declared shape, and 10/10 pass. Claude: not run. | **Gemini met; Claude open** |
| G2: tool calls, parallel calls and usage carried | 159 live tool calls, all answered and none malformed. Tokens per run equal the sum of provider usage on the events (0% difference). Run cost equals metered `usage_events`. Gemini never made parallel calls in these runs, so they are covered only by an offline test (ids, thought signature and usage kept). | **Gemini met (parallel offline only); Claude open** |
| G3: deterministic projection, run page reads | Re-projecting each stored event stream gives `run_steps` identical to the live rows on 10/10 runs (kind, tool, title, input, output, status). The run-page screen check is **not done**. | **Projection met; screen check open** |
| G7: equivalence on Agent A | Hard invariants 10/10 on both. Success 100% vs 100%. Cost +5.1% (limit +20%). Median latency +18.1% (limit +30%). One run per case, not five. | **Met on a single pass; 5× repeats open** |
| G8: the adapter stays an adapter | No change to control-plane contracts. The only main-line edit is the one-line dispatch in `advance()`. | **Met** (one dispatch line beyond "ToolDef wrapping and a recorder hook") |
| G4–G6 | Spikes 2 and 3 | Not started |

The instruction-drift check (ADK's system instruction vs the classic prompt) found no drift on
any run.

## Surprises

1. **ADK adds an identity sentence to the system prompt** ("You are an agent. Your internal name is…").
   - `PlatformLlm` strips it, so the model sees exactly the classic prompt.
   - ADR-002 assumed the instruction passes through unchanged. It does not.
2. **ADK runs parallel function calls concurrently** (`asyncio.gather`).
   - Classic runs tools one at a time, and some tools share run state (files made, the result).
   - The spike serialises tool calls per run with a lock.
   - Production needs a deliberate per-tool concurrency rule.
3. **Installing google-adk 2.15.1 downgrades shared packages** (websockets, the opentelemetry
   family, tenacity) below the app's locked versions.
   - The spike runs from a separate venv, and the lockfile is untouched.
   - Adopting ADK needs a dependency-resolution decision first.
4. **A tool may change its own arguments** (`present_result` normalises them).
   - The projector must record the arguments as the tool received them, not as ADK keeps them.
   - The tool now returns the original input in `_step.input`. Without this, G3 failed.
5. **ADK has no place for classic's end-of-turn checks** (files promised but not made, tools announced but not called, figures not traced).
   - The driver sends them as new user messages between `run_async` calls.
   - The ADK conversation therefore has extra user turns that classic adds as notes.
6. **Instruction state injection.**
   - A string instruction goes through ADK's `{var}` state templating and would break on braces in finance prompts.
   - The spike uses an instruction callable, which bypasses templating.

## Not done in this spike

- **Claude half** (G1/G2 on Claude): needs an Anthropic key in the test workspace.
- **Five repeats per case per runtime** (G7 as written): about $3.50 at today's prices.
- **Run-page screen check** (G3 second half).
- **Persisted sessions:**
  - the spike uses `InMemorySessionService` plus an event dump in `runs.state`;
  - Spike 2 needs a persisted session.
- **Governance as an ADK plugin:**
  - limits, metering and the budget grace step live in `PlatformLlm` and the driver, not in a plugin;
  - this works, but it is not the ADR-002 shape.

## Recommendation

**Go on to Spikes 2 and 3 on the Gemini path.** No ADR is broken. Three changes are implied:
- ADR-002 should record the identity-sentence strip, the serialised tool calls and the instruction callable.
- ADR-002 should name the end-of-turn checks as driver responsibilities. Classic's quality nudges are not ADK concepts.
- Adopting ADK needs a dependency decision, covering the websockets and opentelemetry pins, before any code leaves the spike venv.

The go/no-go itself waits on the Claude half, the five-repeat equivalence run and the screen check.
