# Suite: ap_duplicate

Owner: Finance. Changes to a case, its answer key or its files are reviewed by Finance;
changes to how a check is read (`evals/grade.py`) by engineering, with Finance.

**Agent:** AP Duplicate Invoice Check: Checks a proposed supplier payment run before release: removes lines that must not be paid and holds duplicates in the ledger.
Frozen from version 3 of agent `aba79876-fb4e-412e-9c3d-85670116ce18` (`agent.json`).
Model: gemini-2.5-flash; tools: read_document, sql_query, sql_execute, write_file; skill: ap-duplicate-invoice-review.

**Status:** Replayed in the gate on the classic runtime (not crossed onto ADK). Each case was recorded from its Phase 0 run on Gemini 2.5 Pro (40 steps), with no model spend: `evals/cassettes/ap_duplicate/<case>/recorded-with.json` names the run, the agent version it ran (B01, B02 and B04–B08 ran the steps and skill from before commit `a3dabfd`; B03 and B09 the current ones), and the grade Phase 0 gave it, which the recording reproduces check by check. B07's Phase 0 run earned 16/19, and so does its recording: the gate checks the platform reproduces a run, not that the model is right.

**Ledger:** `ledger.sql` is `ap_demo_test` at its baseline (no holds; `ledger-baseline.json`'s checksums), made by `python -m evals.ledger --export`. Before and after each case the harness makes `ap_demo_test`'s tables again from it (creating the database where the server has none, as in CI) and checks the checksums; before a case it then applies the case's `ledger` state (`ledger-states.json`). Made again rather than cleared of holds, so rows lie on disk the same way on every server and a query without ORDER BY answers the same in every replay.

**Files:** `cases.json` (the cases), `agent.json` (the frozen agent, its skill), `keys/` (one
answer key per case), `ledger.sql` (the ledger), and the data the cases upload. The data is synthetic, made by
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
