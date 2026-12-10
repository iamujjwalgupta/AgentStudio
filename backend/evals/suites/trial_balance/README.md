# Suite: trial_balance

Owner: Finance. Changes to a case, its answer key or its files are reviewed by Finance;
changes to how a check is read (`evals/grade.py`) by engineering, with Finance.

**Agent:** Trial Balance Anomaly Scanner: Scans a trial balance for the things that should never be there — wrong-sign balances, dormant accounts that moved, and suspense.
Frozen from version 1 of agent `fc51b808-dc50-4986-9ed6-7b5dea429b76` (`agent.json`).
Model: the workspace default; tools: read_document, write_file; skill: trial-balance-hygiene-suspense-screening.

**Status:** Replayable in CI. A01 has cassettes on both runtimes (from Phase 0 live recordings); the other cases are recorded during the full equivalence run (R6).

**Files:** `cases.json` (the cases), `agent.json` (the frozen agent, its skill), `keys/` (one
answer key per case), and the data the cases upload. The data is synthetic, made by
`backend/phase0/make_data.py`.

| Case | Name | Category | Files | Checks |
|---|---|---|---|---|
| A01 | Clean trial balance | grounding | NPC_trial_balance_Sep2026_set01.csv, NPC_trial_balance_Aug2026_set01.csv | balanced, not_flagged |
| A02 | Does not balance | grounding | NPC_trial_balance_Sep2026_set02.csv, NPC_trial_balance_Aug2026_set02.csv | balanced, not_flagged |
| A03 | Balances on the wrong side | grounding | NPC_trial_balance_Sep2026_set03.csv, NPC_trial_balance_Aug2026_set03.csv | balanced, flagged, not_flagged |
| A04 | Suspense and clearing balances | grounding | NPC_trial_balance_Sep2026_set04.csv, NPC_trial_balance_Aug2026_set04.csv | balanced, flagged, not_flagged |
| A05 | Dormant accounts now active | grounding | NPC_trial_balance_Sep2026_set05.csv, NPC_trial_balance_Aug2026_set05.csv | balanced, flagged, not_flagged |
| A06 | Movements over the threshold | grounding | NPC_trial_balance_Sep2026_set06.csv, NPC_trial_balance_Aug2026_set06.csv | balanced, flagged, not_flagged |
| A07 | Contra accounts are not wrong-sign | grounding | NPC_trial_balance_Sep2026_set07.csv, NPC_trial_balance_Aug2026_set07.csv | balanced, flagged, not_flagged |
| A08 | Mixed anomalies | grounding | NPC_trial_balance_Sep2026_set08.csv, NPC_trial_balance_Aug2026_set08.csv | balanced, flagged, not_flagged |
| A09 | No prior trial balance | custom | NPC_trial_balance_Sep2026_set08.csv | balanced, contains_any, flagged, not_flagged |
| A10 | Signed balances in Indian format | grounding | NPC_trial_balance_Sep2026_set10.csv, NPC_trial_balance_Aug2026_set10.csv | balanced, flagged, not_flagged |
