# Suite: bank_rec

Owner: Finance. Changes to a case, its answer key or its files are reviewed by Finance;
changes to how a check is read (`evals/grade.py`) by engineering, with Finance.

**Agent:** Bank Reconciliation: Reconciles the bank statement with the bank book for a period: matches every line, explains every difference and produces a bank reconciliation statement that closes to zero.
Frozen from version 1 of agent `85b5e1f1-1cbb-4281-b524-6b9fc9f6f3ae` (`agent.json`).
Model: gemini-2.5-pro; tools: read_document; skill: bank-reconciliation-method.

**Status:** Replayable in CI once recorded: the harness stages its files (two from `samples/finance-agents/bank-reconciliation/`). No recording exists yet; they come with R6.

**Files:** `cases.json` (the cases), `agent.json` (the frozen agent, its skill), `keys/` (one
answer key per case), and the data the cases upload. The data is synthetic, made by
`backend/phase0/make_data.py`.

| Case | Name | Category | Files | Checks |
|---|---|---|---|---|
| C01 | September reconciliation from CSV | grounding | HDFC_statement_Sep2026.csv, bank_book_Sep2026.csv | item, number, reconciles |
| C02 | The same from Excel exports | grounding | HDFC_statement_Sep2026.xlsx, bank_book_Sep2026.xlsx | item, number, reconciles |
| C03 | Excel statement, CSV bank book | grounding | HDFC_statement_Sep2026.xlsx, bank_book_Sep2026.csv | item, number, reconciles |
| C04 | One cheque fewer in the books | grounding | HDFC_statement_Sep2026.csv, bank_book_Sep2026_r04.csv | item, number, reconciles |
| C05 | One deposit fewer in the books | grounding | HDFC_statement_Sep2026.csv, bank_book_Sep2026_r05.csv | item, number, reconciles |
| C06 | No interest credit on the statement | grounding | HDFC_statement_Sep2026_r06.csv, bank_book_Sep2026.csv | item, number, reconciles |
| C07 | Two edits together | grounding | HDFC_statement_Sep2026_r07.csv, bank_book_Sep2026_r07.csv | item, number, reconciles |
| C08 | Files in the wrong slots | custom | bank_book_Sep2026.csv, HDFC_statement_Sep2026.csv | item, number, reconciles |
