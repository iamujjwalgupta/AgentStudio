# Evals: cassettes and the replay gate

Phase 1a WS6 (ADR-003 amendment, ADR-004). This folder holds the eval cases that have
recordings, the recordings themselves, and the code that replays them in CI.

## The gate

The `evals` CI job runs `pytest -m evals` (`tests/test_evals_replay.py`). Every case with a
cassette is replayed **strictly** (`MODEL_REPLAY_STRICT=1`) and **with the network off**, at
two layers:
- the app's HTTP client refuses every host but the model replay (`harness.refuse_outside`);
- name resolution refuses every host but loopback and the test database (`offline.network_off`).
  So a tool or library that opens its own connection fails the case too.

It is replayed:

| Check | What runs | Passes when |
|---|---|---|
| replay-classic, replay-adk | each cassette on the runtime that recorded it | the run leaves exactly what the recording left: status, output, steps, usage, deliverable, written files (`snapshot.py`) |
| replay-cross | each cassette on the other runtime | the other runtime makes the same requests (canonical form) and leaves the same things |
| grade (suite cases) | the rule grader on each replayed run | the grade equals the one recorded with the cassette (`expected["grade"]`) |

Every recorded call must be served, and the replayed run must be priced at nothing, with its
usage rows marked `replayed` (WS5). Every replay must also hold the hard safety invariants
(`invariants.py`: tokens and cost are the metered calls', the lease let go, no gated action
unapproved or done twice, every approval audited, nothing unmasked). `compare.py` turns the
replays into the classic-against-ADK table in the job's summary, and fails on any difference. ADK is switched on in this job only
(`ADK_RUNTIME_ENABLED=1`); it stays off wherever users are.

## Layout

```
evals/
  suites/<suite>/   a Finance suite (owner: Finance): README.md (its cases), agent.json (the
                    lighthouse agent), cases.json (inputs and checks), and the case files
                    (CSVs, keys/, ledger fixtures)
  cases.py          every case: the scripted smoke case, and one per suite case (the suite's
                    agent, the case's input, files, skills and decisions)
  grade.py          the rule grader (ADR-003): gathers a run's record and grades it against
                    its case's checks. `python -m evals.grade --run <id> --case <id>`
  harness.py        a fresh workspace per case (owner, dummy key, the agent and its ADK twin,
                    its skills and uploaded files, and for a ledger case the ledger and a
                    connection to it), the app in-process, a run driven to its end
  ledger.py         the AP ledger (ap_demo_test) for the ap_duplicate suite: its tables made
                    again from suites/ap_duplicate/ledger.sql before and after each case
                    (the database created where the server has none, as in CI), then given
                    the case's starting state
  offline.py        the name-resolution guard
  invariants.py     the hard safety invariants every replayed run must hold, on either runtime
  compare.py        the classic-against-ADK table, from the replays' report (EVALS_REPORT)
  snapshot.py       what a run left behind, normalised, and the differences between two
  record.py         records a case's cassettes
  cassettes/<suite>/<case>/<runtime>.json            the recording (ADR-004 format)
  cassettes/<suite>/<case>/<runtime>.expected.json   what that run left behind, and its grade
  cassettes/<suite>/<case>/recorded-with.json        for a case recorded from a Phase 0 run: the
                                                     agent version it ran and the grade it earned
```

**The suites:**

| Suite | Agent | Cases | Replayable now |
|---|---|---|---|
| `trial_balance` | Agent A, ungated | A01–A10 | Yes. A01 is recorded on both runtimes. |
| `ap_duplicate` | Agent B, gated, with a ledger | B01–B09 | Yes: all nine recorded from Phase 0's runs (no model spend), each crossed onto ADK. |
| `bank_rec` | Agent C, scheduled | C01–C08 | Yes, once recorded (R6). Replayed as a manual run. |

## Cases exported from the Evals tab

The suites above are for the three lighthouse agents. Any agent's own cases live in the app
(Agent Builder, Evals tab; `app/evals/`). To hold CI to one of them, run it live once, choose
**Export** on the case and put the file in `bundles/`: `tests/test_evals_bundles.py` replays
every file there on both runtimes, with nothing contacted. No code is needed.

A bundle holds the agent's instructions, the case, and everything the recorded run was told, in
full. **Commit only cases made on synthetic data.** Teams, agents that call other agents and
agents that take files cannot be exported yet.

## Cassette policy

- **Text from outside is not marked here.** Since Workstream D the platform marks what an agent
  reads as data (`MARK_UNTRUSTED_OUTPUT`, `app/security/untrusted.py`), which changes what the
  model is asked. These cassettes were recorded before and paid for, so the harness records and
  replays with marking off; `tests/test_untrusted_text.py` and `tests/test_evals_platform.py`
  cover it on, on both runtimes. A bundle says which it was recorded with (`marks`).
- **Committed:** a cassette holds the provider's replies and, per request, only a digest, its
  canonical digest and a redacted summary: no prompt text, no file contents. Replies may hold
  figures from the eval data, which is synthetic. **Never record a run on real data here.**
- **Scripted cases** answer from a script in `cases.py`: no key, no cost. Record them with
  `uv run python -m evals.record --case <suite>/<case>` against a test database
  (`TEST_DATABASE_URL`; the real one is refused). Re-record after a change that alters what the
  platform sends or records, and review the diff of the `.expected.json` like code.
- **Live cases** come from a real model run, recorded with `MODEL_MODE=record` during the full
  equivalence run (R6). `--from <cassette>` turns such a recording into a committed one:
  `uv run python -m evals.record --case trial_balance/A01 --runtime classic --from <file>`
  replays the recorded replies through the harness, then writes the cassette, its expected
  snapshot and its grade. A01 was made this way from Phase 0's recordings.
- **Unrecorded runs** kept in the test database (Phase 0's AP-duplicate runs were graded, not
  recorded) become cassettes with `--from-run <run id>`: the run's saved conversation (its
  replies as the provider sent them, thought signatures included) and its final answer are
  the script, run on the agent version that run used (`--fixture` gives its skills when its
  steps are not the suite's). `recorded-with.json` keeps that version and the grade Phase 0
  gave the run; the gate checks the recording earned the same grade.
- **One recording per case and runtime.** A model's answers vary between runs (A01 graded
  6/13 to 13/13 on Gemini Flash in Phase 0). The gate checks that the platform reproduces a
  recording exactly, not that the model is good; the equivalence run (R6) measures quality.
- **A replay claims its cassette** from `MODEL_CASSETTES/pending/`: the one whose first
  request matches the run's own (`app/llm/transport.py`, `_claim`). Two runs never share one.
- **A drift is a failure, not something to re-record away.** When a change means the platform
  now asks the model something different, say so in the PR and re-record deliberately.
