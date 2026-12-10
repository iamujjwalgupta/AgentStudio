# ADR-004: Model record/replay

| | |
|---|---|
| Status | Proposed, amended after Phase 0: accepted by the programme 2026-12-10, Tech Architect sign-off pending |
| Decides | How model replies are captured and served back deterministically, for evals, tests, the ADK comparison and key-less CI |
| Depends on | None; validated by Spike 3 |

## 1. Context

Several things need the same capability, and nothing provides it today:
- **Recorded evals:** CI with no key and no cost.
- **Contract comparisons:** exact checks of what the platform writes for a given conversation.
- **The ADK thin slice and its regression suite.**
- **Local development without spending money.**

The engine tests use hand-written scripted replies (`scripts` in the parity harnesses), with no
way to record real ones or run them through the real engine on demand.

Every model call already passes through one function, `model_step` (`app/llm/step.py:270`):
- classic calls it directly;
- `PlatformLlm` will call it too (ADR-002).

Below it sit the provider functions (`gemini_once`, `anthropic_once`, `openai_once`), wrapped
in `_with_retries` and Gemini's step-up logic.

## 2. Decision (recommended)

### 2.1 Where

- A **`ModelTransport`** seam directly below `model_step`. In `live` mode it is today's provider
  call (with retries); in the other modes it is replaced. Hooking here means one recorder
  serves both runtimes, and replay exercises everything above the provider call: message
  shaping, metering, limits and the loop.
- Two call sites bypass `model_step` today: web search's own provider calls
  (`app/tools/actions_basic.py:72`, `:147`) and the Sandbox bench (`app/sandbox/bench.py:318`).
  They are moved onto the transport. Drafting, the classic loop and team runs already use
  `model_step`. The rule: **no model call bypasses the transport.**

### 2.2 Modes

| Mode | Behaviour | Where used |
|---|---|---|
| `live` (default) | Calls the provider; nothing recorded | Today |
| `record` | Calls the provider and appends the exchange to a cassette | Building baselines; "turn this run into an eval case" |
| `replay` | Serves replies from a cassette; never calls a provider (a call beyond the cassette is an error) | CI evals, regression, offline development |
| `scripted` | Replies written by hand (the format of today's parity scripts) | Unit and engine tests |

The mode is set by `MODEL_MODE` for a process, and per run by the evals runner. Production
always uses `live`.

### 2.3 Matching during replay

- **Sequence matching within a run.** The *n*-th model call of a run receives the *n*-th
  recorded reply.
- **Drift check** on every replayed call, comparing the request with the recording:
  - the provider and model;
  - the **set of tool names offered**;
  - the number of messages so far.

  A mismatch fails the call with a clear "cassette drift" error. It does not serve a wrong
  reply. A strict option also compares a hash of the normalised request, for contract tests on
  one runtime.
- Exact request matching is not the default, because the same conversation's requests differ
  between classic and ADK (ADR-003 §2.3).

### 2.4 The cassette

```
{
  "format": 1,
  "recorded_at": "...", "runtime": "classic|adk", "provider": "gemini", "model": "gemini-2.5-pro",
  "agent": {"id": "...", "version": 7}, "case": "...optional eval case id...",
  "calls": [
    {
      "n": 1,
      "request": {
        "tools": ["sql_query", "present_result"],
        "messages": 3,
        "digest": "sha256:...",              // normalised request, for strict mode
        "summary": "...redacted, truncated..."  // for humans debugging a drift
      },
      "reply": { "content": [...], "gemini": [...], "model": "...", "usage": {...} },  // StepOut as recorded
      "error": null                            // or a recorded provider error, replayed as raised
    }
  ]
}
```

- **The reply is stored complete,** because it is needed to replay.
- **The request is stored only as a digest and a redacted summary,** because it can hold
  customer data and is not needed to replay.
- **Errors are recorded too,** so a run that met a provider error replays the same way:
  rate limits, retries and the Flash-to-Pro step-up.
- **Usage and cost are replayed as recorded,** so metering and limits behave identically.

### 2.5 Where cassettes live

| Source | Storage | Rules |
|---|---|---|
| Built from test data (CI, engine tests) | Files in the repository (`backend/tests/cassettes/`) | **Test data only**; reviewed like code; no workspace data ever |
| Captured from real runs ("turn this run into an eval case") | A `model_cassettes` table, per workspace, linked to the eval case | DLP applied to replies before storage; deleted with the case or the workspace; visible only to the workspace's builders and admins |

## 3. Alternatives considered

| Alternative | Why not |
|---|---|
| HTTP-level recording (VCR-style, at httpx) | Captures auth headers and raw provider payloads (secrets, full prompts); differs per provider; misses the seam ADK would use if it called providers itself |
| Recording inside each runtime (classic loop, ADK callbacks) | Two recorders; drift between them; the point is one seam |
| Exact request matching only | Breaks cross-runtime use and every harmless prompt change; kept as a strict option |
| Mock models per test (no cassettes) | Already exists for unit tests; cannot capture real behaviour for evals |

## 4. Consequences

**Positive.**
- One capability serves evals, comparisons, ADK regression and offline development.
- CI needs no keys.
- Recorded runs reproduce exactly.

**Negative.**
- Every model call must go through the transport, so two call sites (web search, the Sandbox
  bench) are refactored.
- Cassettes need housekeeping when agents change (drift errors tell you when).

## 5. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Customer data in cassettes | Requests stored as digest + redacted summary; DLP on replies; test-data-only rule for the repository, with a CI check for the workspace ids of real data |
| Replay hides real regressions (stale cassettes) | Drift check; live eval runs before each move and on a schedule locally |
| A call bypassing the transport | A test that fails if any module imports a provider client outside `app/llm` |
| Replay used in production by mistake | The process refuses to start with `MODEL_MODE` ≠ `live` when `ENV=production` |

## 6. Evidence required for acceptance

Spike 3 (G6), recorded on Gemini and Claude:
- a classic run recorded and replayed with identical records, network off;
- an ADK run recorded and replayed with an identical projection.

## 7. Tech Architect sign-off questions

1. **Matching:** is sequence matching with a drift check the right default, with strict digest
   matching as an option?
2. **Capturing real runs:** should "turn this run into an eval case" store replies from real
   workspace runs (with DLP), or must every eval case use synthetic data only?
3. **Retention:** how long are captured cassettes kept: with the eval case, or with a fixed
   retention period?
4. **Coverage:** is refactoring web search and the Sandbox bench onto the transport in scope for
   Phase 1?

## Amendments after Phase 0

Accepted by the programme on 2026-12-10, **pending Tech Architect sign-off**. Evidence: `evidence/phase-0-closeout.md` and the spike reports it links.

1. **§2.3 Strict mode compares a canonical digest** of the request:
   - UUIDs are masked;
   - provider call ids are dropped;
   - thought signatures use one base64 alphabet.

   It works across runtimes. The statement that exact matching is unsuitable because the runtimes' requests differ no longer holds.
2. **§2.4 Cassette:**
   - it keeps `digest`, `canonical`, `runtime` and `case`;
   - replay preserves object identity between a tool call's input and its provider parts, as live calls have it.
3. **Replayed usage is metered at zero cost,** flagged as replayed. It does not count against workspace caps or spend.
4. **Diagnostics:** opt-in capture of replayed requests (`MODEL_SEEN`), for test data only, never inside the cassette.
5. **§6 Evidence:** met (Spike 3).
