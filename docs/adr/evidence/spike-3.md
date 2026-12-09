# Spike 3: record/replay below `model_step`, and the equivalence report

Date: 2026-12-10. Branch `agent_studio_og_latest_code_v2`. Test database `agent_studio_v2` only.

## Question, and answer

Can model replies be recorded once, below `model_step`, and replayed with the network off, so
that:
- a run reproduces exactly on classic and on ADK;
- the equivalence report can be produced without live spend in CI?

**Yes.**
- **Same runtime:** a cassette replays deterministically on the runtime that recorded it. Steps,
  usage, deliverables and file hashes are identical to the recording, and two replays are
  identical to each other.
- **Cross-runtime (new):** a cassette recorded on one runtime replays on the other with a
  strict check of every model request, and gives the same platform record.

  Given the same model replies, ADK sends the model the same requests as classic and records
  the same results. That holds after the four wire-level differences below are normalised or
  fixed.
- **Equivalence report:** ADR-003's report generator works. The report from Spike 1's runs is
  provisional (k = 1); the five-repeat run is deferred.

## Versions

- **Runtime:** google-adk 2.15.1 and google-genai 2.34.0 (spike venv) for ADK; the app venv for
  classic.
- **Model:** gemini-2.5-flash (Agent A).

## What was built

| Where | What |
|---|---|
| `app/llm/transport.py` (new) | The ADR-004 seam directly below `model_step`, described below. |
| `app/llm/step.py` | `model_step` calls `transport.through(…)`. The provider dispatch moved, unchanged, into `_live()`. In live mode the seam is a single pass-through call. |
| `app/engine/orchestrator.py` | `advance()` binds the run id for the transport (one line). |
| `phase0/replay.py` | `record` (a live run on port 8011 in record mode) and `replay` (`--times N`, network off). Replay compares the platform record with the recorded run's. |
| `phase0/offline_api.py` | The API with name resolution limited to the database host and loopback. Every refusal is logged. |
| `phase0/equivalence.py` | ADR-003 §2.4 report: H1–H6 per run; S1–S5 with a Newcombe interval for success and a bootstrap interval for median ratios; verdict and provisional flag. |
| `tests/test_model_transport.py` | 10 offline tests (0.5 s), covered below. |
| `app/adk/llm.py`, `tests/test_adk_spike.py` | The adapter sends the arguments a tool filled in, as classic does (surprise 2), with one offline test. |

What `app/llm/transport.py` provides:
- **Modes,** set by `MODEL_MODE`: `live`, `record` or `replay`. Production refuses anything but
  `live`.
- **Cassettes:** one per run. Replay claims `next.json`, and a cursor file lets a run continue
  across processes.
- **Drift check** on every call: provider, model, tool names and message count.
- **Strict mode** (`MODEL_REPLAY_STRICT=1`) also compares a canonical digest of the whole
  request.
- **Diagnostics:** `MODEL_SEEN` captures the replayed requests (test data only).

What the 10 tests cover:
- live pass-through;
- record then replay;
- drift refused;
- provider errors replayed;
- cross-process cursor;
- the seam under `model_step`;
- production refusal;
- the canonical digest;
- strict refusal;
- argument aliasing.

The cassette stores replies, usage and Gemini parts. It stores the request only as a digest and
a redacted summary (ADR-004 §2.4).

## Measurements

### Recordings (live)

| Case | Runtime | Run | Model calls | Live time | Cost | Graded |
|---|---|---|---|---|---|---|
| A01 | classic | 5c0b8d63 | 19 | 31 s | $0.0386 | 12/13 |
| A01 | ADK | 8fb390e7 | 17 | 35 s | $0.0356 | 13/13 |

Cassettes are 64 KiB and 69 KiB. The live B08 recording from Spike 2 is 151 KiB (31 calls), and
the scripted cassettes are 4 KiB.

### Replays: strict, network off, two replays each

| Cassette | Replayed on | Replay time (s) | Network attempts | Same as recording | Replay 2 = replay 1 |
|---|---|---|---|---|---|
| classic 5c0b8d63 | classic | 10.3, 10.3 | 0 | yes | yes |
| classic 5c0b8d63 | **ADK** | 14.7, 14.9 | 0 | yes | yes |
| ADK 8fb390e7 | ADK | 11.7, 11.9 | 0 | yes | yes |
| ADK 8fb390e7 | **classic** | 10.2, 10.2 | 0 | yes | yes |

"Same as recording" covers:
- the run's status and output;
- every `run_steps` row (kind, tool, title, input, output, status, in order);
- run tokens and cost, and the `usage_events` count, tokens and cost;
- the result spec, and each file's content hash.

Run ids and times are normalised.

### Negative controls

- **Network guard:** in live mode under the offline API, the run tried
  `generativelanguage.googleapis.com`, was refused, and failed with "Could not reach Gemini".
  The zero attempts above therefore mean that nothing tried the network.
- **Drift detection:**
  - Strict replay caught each of the four differences below at the exact call where it first
    appeared.
  - After the ADK adapter change, the older ADK cassette (8cbe0c18) drifted at call 16 on both
    runtimes. This is the behaviour a CI gate needs: a changed runtime is caught, and the
    cassette must be recorded again.

### Equivalence report

`docs/adr/evidence/equivalence-trial_balance-provisional.md`, generated from Spike 1's 10 + 10
runs:
- Hard invariants: 20/20.
- S1 success: 100% vs 100%, interval [−21, +21] pp.
- S3 median cost: ×1.12, interval [×0.90, ×1.37].
- S4 median latency: ×1.18, interval [×1.08, ×1.47].
- Verdict: **equivalent, provisional.** The sample is below ADR-003's minimum, and the S1
  interval crosses −10 pp.

### CI suitability

| Need | Finding |
|---|---|
| Provider key | Never used on replay. A fixture still needs a dummy Gemini connection or `GEMINI_API_KEY`, because access resolution checks that one exists. |
| Network | None (proven by the guard). |
| Time | About 10–15 s per replayed case, plus a few seconds to start the API, on this laptop. A 10-case agent takes about 2–3 minutes per runtime. |
| Database | Postgres with the Alembic schema and a seeded test workspace. |
| Determinism | 8/8 replays identical, and the strict digest is stable across runs. |
| Cassette upkeep | A drift error names the call. Recording again costs one live run (about $0.04 for Agent A). |

| Criterion | Result | Status |
|---|---|---|
| **G6:** replay deterministic on both runtimes | Identical projections on both runtimes with the network off; also identical across runtimes under strict matching | **Met** |
| **G7:** equivalence on Agent A | Report generated; provisional pass on k = 1 | **Provisional** (five-repeat run deferred by decision) |
| **G8:** adapter stays an adapter | The recorder hook is `transport.through` in `model_step`, plus one bind line in `advance()` | **Met** |

## Surprises

1. **Requests differ between runtimes only in four places.**
   - ADR-004 §2.3 assumed requests differ between classic and ADK, so strict matching was kept
     for single-runtime tests.
   - In fact, with the same replies, the requests are the same except for:
     1. **Gemini's function-call id:** classic sends it back; ADK drops it.
     2. **The thought-signature encoding:** standard base64 in classic, URL-safe base64 in ADK.
        The bytes are the same.
     3. **Ids the run creates** (for example, a written file's document UUID): these also
        differ between two classic runs.
     4. **Arguments a tool fills in itself** (see surprise 2).
   - The **canonical digest** masks UUIDs, drops provider call ids and normalises the base64
     alphabet. That handles items 1 to 3. Item 4 was fixed in the adapter.
   - Gemini accepted both forms of items 1 and 2 in live runs.
2. **Classic shows the model the arguments as a tool changed them.**
   - `present_result` fills in each figure's value in place.
   - In classic, the `tool_use` input and the Gemini `functionCall.args` are the same object.
     The model's own earlier call therefore reads back with the values filled in.
   - ADK's events keep the arguments as the model sent them.
   - The ADK adapter now sends the arguments the tool recorded (`_step.input`), as classic does.
   - Whether either runtime should do this at all is a Phase 1 product decision. It is not an
     architectural one.
3. **Replay must keep that shared object.**
   - A naive replay copied the reply's `tool_use` input and its Gemini arguments separately.
   - So it sent a different history from the live run, after `present_result` only.
   - The strict digest caught it. `_step_out` now keeps them as one object, covered by a test.
4. **The first ADK recording failed on a NUL character** in the persisted driver state
   (Spike 2, surprise 4). It is fixed.
5. **Single runs vary.** Five A01 recordings scored 8, 12 (classic) and 13, 10, 13 (ADK) out of
   13, all on the same spec. This is why ADR-003 asks for repeats before deciding G7.
6. **Replayed usage is metered,** as in Spike 2. Decide whether replays meter at zero cost or to
   a separate meter.

## Recommendation

**Go on G6.** ADR-004 should change as follows:
- **§2.3:** strict mode compares the **canonical** digest. It works across runtimes, so a
  cassette replayed strictly on the other runtime is a cheap, offline equivalence gate for CI.
  It complements, and does not replace, ADR-003's live statistics.
- **§2.4:** the cassette keeps both `digest` and `canonical`. Replay must preserve object
  identity between a tool call's input and its provider parts.
- **§2.5 / consequences:** decide how replayed usage is metered.

The five-repeat live equivalence run (G7) stays deferred. It is the remaining spend item, about
$3.50.
