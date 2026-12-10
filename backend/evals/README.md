# Evals: cassettes and the replay gate

Phase 1a WS6 (ADR-003 amendment, ADR-004). This folder holds the eval cases that have
recordings, the recordings themselves, and the code that replays them in CI.

## The gate

The `evals` CI job runs `pytest -m evals` (`tests/test_evals_replay.py`). Every case with a
cassette is replayed **strictly** (`MODEL_REPLAY_STRICT=1`) and **with the network off**
(any outbound request fails the case). It is replayed:

| Check | What runs | Passes when |
|---|---|---|
| replay-classic, replay-adk | each cassette on the runtime that recorded it | the run leaves exactly what the recording left: status, output, steps, usage, deliverable, written files (`snapshot.py`) |
| replay-cross | each cassette on the other runtime | the other runtime makes the same requests (canonical form) and leaves the same things |

Every recorded call must be served, and the replayed run must be priced at nothing, with its
usage rows marked `replayed` (WS5). ADK is switched on in this job only
(`ADK_RUNTIME_ENABLED=1`); it stays off wherever users are.

## Layout

```
evals/
  cases.py          the cases, by suite: the agent's spec, what the run is given, its decisions,
                    and for a scripted case the provider's replies
  harness.py        a fresh workspace per case (owner, dummy key, the agent and its ADK twin),
                    the app in-process, and a run driven to its end
  snapshot.py       what a run left behind, normalised, and the differences between two
  record.py         records a scripted case's cassettes
  cassettes/<suite>/<case>/<runtime>.json            the recording (ADR-004 format)
  cassettes/<suite>/<case>/<runtime>.expected.json   what that run left behind
```

## Cassette policy

- **Committed:** a cassette holds the provider's replies and, per request, only a digest, its
  canonical digest and a redacted summary: no prompt text, no file contents. Replies may hold
  figures from the eval data, which is synthetic. **Never record a run on real data here.**
- **Scripted cases** answer from a script in `cases.py`: no key, no cost. Record them with
  `uv run python -m evals.record --case <suite>/<case>` against a test database
  (`TEST_DATABASE_URL`; the real one is refused). Re-record after a change that alters what the
  platform sends or records, and review the diff of the `.expected.json` like code.
- **Live cases** (the 15 A cases on both runtimes) are recorded during the full equivalence
  run (R6) with `MODEL_MODE=record`, and placed here the same way. Until then the gate runs on
  the scripted cases.
- **A replay claims its cassette** from `MODEL_CASSETTES/pending/`: the one whose first
  request matches the run's own (`app/llm/transport.py`, `_claim`). Two runs never share one.
- **A drift is a failure, not something to re-record away.** When a change means the platform
  now asks the model something different, say so in the PR and re-record deliberately.

## Still to come (WS6)

- The rule grader (`phase0/grade.py`) and the Finance suites (`phase0/data`, `phase0/evals`)
  move here, each suite with an owner (Finance) and a list of its cases.
- The workspace fixture gains the suites' uploaded files, so recorded A cases can replay.
