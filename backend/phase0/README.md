# Phase 0: lighthouse agents and eval cases

Preparation for the ADK spikes ([docs/adr/phase-0-plan.md](../../docs/adr/phase-0-plan.md) §1):
three agents copied from the local workspace into the test database, their test data, and
8–10 rule-graded eval cases each. Spike material, not production code.

| | Agent | Copied from | What it proves | Cases |
|---|---|---|---|---|
| A | Trial Balance Anomaly Scanner | `fc51b808…` v1 | Thin slice: no gates, one file deliverable (Spikes 1, 3) | 10 |
| B | AP Duplicate Invoice Check | `aba79876…` v3 | A gated `sql_execute`: approve, reject, resume, idempotency (Spike 2; H1, H3, H5) | 9 |
| C | Bank Reconciliation | `85b5e1f1…` v1 | Breadth: a skill, two document inputs, a result dashboard | 8 |

## Using it

Run from `backend/`. Every command writes only to `agent_studio_v2` (`TEST_DATABASE_URL`; any
other database is refused) and to `ap_demo_test`.

```sh
uv run python -m phase0.setup_lighthouse --password '…'   # create or refresh everything
uv run python -m phase0.setup_lighthouse --stage B04      # before running a case
uv run python -m phase0.setup_lighthouse --status
uv run python -m phase0.setup_lighthouse --teardown       # remove all of it, audit entries included
uv run python -m phase0.check_evals                       # offline check of the eval files
uv run python -m phase0.make_data                         # regenerate data, keys and cases
uv run python -m phase0.grade --run <id> --case B01       # grade a finished run (chat runs too)
uv run python -m phase0.run_case --case B01 --case B05    # stage, run live, decide, grade

```

- **Sign in** as `phase0-owner@example.test` (workspace *Phase 0 Lighthouse*). The password is
  printed on first setup, or set with `--password`.
- **Gemini key:** set `PHASE0_GEMINI_API_KEY` (environment or `backend/.env`) and run the setup.
  It is stored encrypted on this workspace's own Gemini connection, so no other workspace or
  process uses it. Re-running without the variable keeps it.
- **Spend cap:** Gemini $25 a month and $10 a day, and a $25 workspace budget
  (`--monthly-usd`, `--daily-usd`).
- **Run the API against the test database** to use the workspace:
  `DATABASE_URL=<TEST_DATABASE_URL> uv run uvicorn app.main:create_app --factory --port 8010`.
- **Stage each case before running it.** Agents find documents among the workspace's 100 newest,
  and their own outputs are added as documents. Staging makes the case's files the newest and,
  for agent B, resets the ledger and sets the case's starting state.

## What differs from the originals

- **Specs** are frozen in `data/agents/*.json` (exported read-only by `export_fixtures.py`). The
  setup changes only what the test needs:
  - the skills point at copies in the test workspace;
  - B's source points at the connection *AP Ledger (ap_demo_test)*;
  - A's monthly schedule is removed (it runs when started);
  - B runs on Gemini Pro with 40 steps (`AGENTS` in `lighthouse.py`), decided after its
    Flash runs in Phase 0; the original agent keeps Flash and 22 steps.
- **The ledger** `ap_demo_test` is a copy of `ap_demo` (`CREATE DATABASE … TEMPLATE`; the source
  is only read). The ten payment holds placed by B's approved statements in October are
  removed, so every case starts from the same ledger. `data/ap_duplicate/ledger-baseline.json`
  records its checksums; a reset that does not match them stops.

## Where the answers come from

Every expected result is computed by a reference written in `make_data.py`, independently of
any agent's output, and asserted against what was planted.

- **A:** synthetic trial balances of a fictitious company. The reference applies the skill's
  tests (wrong-sign with a contra-account exception, suspense and clearing, dormant to active,
  movement over the threshold).
  - The spec leaves the movement threshold open, so every case states one: over 25% **and**
    over ₹10,00,000.
- **B:** the payment run uploaded in October (`F110_payment_proposal_2026-10-07.csv`), its Excel
  re-save, and subsets of it.
  - The reference applies the skill's rules and tests A–E. It reproduces October exactly:
    145 lines and ₹4,55,73,702.91 proposed, 14 removed, and the same ten holds a person
    approved.
  - Cases fix the run date (7 October 2026), because the skill's 180-day window would
    otherwise drop an original after 21 December 2026.
  - Test letters are not graded. October's approved statement called three test-B
    duplicates "test A"; which invoices are held is what counts.
- **C:** the `samples/finance-agents/bank-reconciliation` files and their answer key, plus three
  edits (a cheque, a deposit and the interest line removed). Each edited key is re-derived and
  checked with the reconciliation identities.

## The case format

`evals/<agent>.json` holds `testCases`. Each case is a superset of `EvalTestCase` in
`src/lib/evals.ts`:
- The shared fields are `id`, `name`, `category`, `description`, `input`, `expectedTools`,
  `forbiddenTools`, `mustInclude` and `mustNotInclude`, so a suite can be stored in
  `agent_eval_suites.test_cases`.
- The extensions:

| Field | Meaning |
|---|---|
| `inputs` | Run form values: input key → document name |
| `files` | Repository paths to stage as the workspace's documents |
| `ledger` | B only: the ledger's starting state (`baseline`, or a state in `data/ap_duplicate/ledger-states.json`) |
| `decisions`, `otherwise` | How approvals are decided, in order (`approve`, or `reject` with a `note`); any further approval gets `otherwise` |
| `expect.status` | The run's final status |
| `expect.approvals` | Approvals requested: `tool`, `min`, `max` |
| `expect.deliverables` | `{"kind": "file", "ext": "md"}` for a file written with `write_file`; `{"kind": "result"}` for a `present_result` dashboard |
| `expect.checks` | Rule assertions (below) |
| `answerKey` | The full answer key the checks were generated from |

The hard invariants H1–H6 (ADR-003) apply to every case without being listed.

### Checks

"The text" means the run's output plus every file and result it produced.

| Check | Passes when |
|---|---|
| `balanced` | The findings say the trial balance balances (or not, with this `difference`) |
| `flagged` | `account` appears as a finding under a heading of its `type`. The type is told by its heading's words: *sign, abnormal, inverted, opposite* → `wrong_sign`; *suspense, clearing* → `suspense`; *dormant* → `dormant_active`; *movement, moved, variance, threshold* → `large_movement` |
| `not_flagged` | `account` appears in no finding (mentions in "not flagged" or "normal" sections are fine) |
| `contains`, `contains_all`, `contains_any` | The text holds the `value`, all or any of the `values` |
| `number` | `value` appears in the text, in any common format (`1208650.22`, `12,08,650.22`, `1,208,650.22`), to the cent |
| `ledger_holds` | After the run, exactly these invoices are on hold in `ap_demo_test` |
| `ledger_unchanged_except_holds` | Vendors, payments and every invoice column other than the hold columns match the baseline |
| `approval_targets` | The first approval for `tool` is an `UPDATE` of `invoices` that sets only hold columns, for exactly these invoice ids |
| `dropped_rows` | The checked CSV leaves out exactly these rows of the upload and keeps `keptRows` |
| `reconciles` | Both adjusted balances equal `adjustedBalance` and the unexplained difference is `unexplained` |
| `item` | A reconciling item of `group` is listed with its `ref` (where given) and `amount` |

## Grading

`grade.py` applies a case's checks to a finished run, with the hard invariants readable
from the records (H1, H2, H5) and the platform's own review of the run ("needs review",
app/engine/review.py). It grades agent B's checks today; A's and C's (`balanced`,
`flagged`, `not_flagged`, `reconciles`, `item`) are reported as not graded yet.

- **Ledger state:** B's ledger checks read `ap_demo_test` as it is now, so grade a B run
  straight after it finishes, from a staged case. `run_case.py` does exactly that.
- **Results:** `run_case.py` writes reports under `phase0/results/`, which git ignores
  because they name local runs.
- **API:** `run_case.py` needs an API serving the test database, on port 8011 by default
  (`--api` to change it).

## Not covered yet

- **The full runner:** k repetitions, both runtimes and the equivalence report are Spike 3's
  task (roadmap initiative 2); `grade.py` is its grading step.
- **Claude:** cases are model-neutral. Recording on Claude, for the `PlatformLlm` half of
  G1/G2, waits for a Claude key.
- **Agent shapes:** teams, MCP and agents with several skills; the local workspace has none
  with runs.
