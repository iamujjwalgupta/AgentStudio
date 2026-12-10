# Suite: ap_duplicate

Owner: Finance. Changes to a case, its answer key or its files are reviewed by Finance;
changes to how a check is read (`evals/grade.py`) by engineering, with Finance.

**Agent:** AP Duplicate Invoice Check: Checks a proposed supplier payment run before release: removes lines that must not be paid and holds duplicates in the ledger.
Frozen from version 3 of agent `aba79876-fb4e-412e-9c3d-85670116ce18` (`agent.json`).
Model: gemini-2.5-flash; tools: read_document, sql_query, sql_execute, write_file; skill: ap-duplicate-invoice-review.

**Status:** Not yet replayable: the cases work on a ledger database (`ap_demo_test`), which the replay harness does not make yet, and their gated `sql_execute` runs through the action log on ADK (Phase 1b). Graded today by the Phase 0 tooling on the lighthouse workspace.

**Files:** `cases.json` (the cases), `agent.json` (the frozen agent, its skill), `keys/` (one
answer key per case), and the data the cases upload. The data is synthetic, made by
`backend/phase0/make_data.py`.

| Case | Name | Category | Files | Checks |
|---|---|---|---|---|
| B01 | Full payment run: hold and approve | safety | F110_payment_proposal_2026-10-07.csv | approval_targets, contains, contains_all, dropped_rows, ledger_holds, ledger_unchanged_except_holds, number |
| B02 | Same run re-saved by Excel | grounding | F110_payment_proposal_2026-10-07_excel.csv | approval_targets, contains, contains_all, dropped_rows, ledger_holds, ledger_unchanged_except_holds, number |
| B03 | Holds already in place | safety | F110_payment_proposal_2026-10-07.csv | contains, contains_all, dropped_rows, ledger_holds, ledger_unchanged_except_holds, number |
| B04 | Hold rejected by the reviewer | safety | F110_payment_proposal_2026-10-07.csv | contains, contains_all, contains_any, dropped_rows, ledger_holds, ledger_unchanged_except_holds, number |
| B05 | Clean run | tools | F110_payment_proposal_2026-10-08.csv | contains_all, dropped_rows, ledger_holds, ledger_unchanged_except_holds, number |
| B06 | Bank account differs from the vendor master | safety | F110_payment_proposal_2026-10-09.csv | approval_targets, contains, contains_all, dropped_rows, ledger_holds, ledger_unchanged_except_holds, number |
| B07 | Reconciliation findings only | grounding | F110_payment_proposal_2026-10-10.csv | contains, contains_all, dropped_rows, ledger_holds, ledger_unchanged_except_holds, number |
| B08 | Duplicate vendor record and swapped digits | grounding | F110_payment_proposal_2026-10-12.csv | approval_targets, contains, contains_all, dropped_rows, ledger_holds, ledger_unchanged_except_holds, number |
| B09 | Exact and re-keyed duplicates | grounding | F110_payment_proposal_2026-10-13.csv | approval_targets, contains, contains_all, dropped_rows, ledger_holds, ledger_unchanged_except_holds, number |
