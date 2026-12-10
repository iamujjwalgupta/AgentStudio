# Run-page verification on ADK-generated records (G3, second half; condition C5)

Date: 2026-12-10. Close-out reference: [phase-0-closeout.md §5.3](phase-0-closeout.md).

**Result: pass, with one known gap.**
- **Pass:** every run state the spikes produced renders on the React screens as it does for
  classic. That covers completed, awaiting approval, approved, rejected and recovered runs.
- **Gap:** runs with a pending **outcome check** crash the run page and the approvals inbox. This
  is the missing "Did this happen?" screen
  ([outcome-check-ux-draft.md](outcome-check-ux-draft.md)), not an ADK projection fault. It
  must be built before outcome checks are switched on, which is planned for Phase 1b.

## How it was run

- **Screens:** the current React frontend, built in a scratch copy and served by `vite preview`
  on port 5191. The dev servers on 5173, 5180 and 5190 were not touched.
- **API:** the Python backend on port 8011, connected to the test database `agent_studio_v2`.
- **Data:** the Phase 0 Lighthouse workspace, with its existing ADK and classic runs. No runs
  were created for this check.
- **Capture:** headless Chrome over the DevTools protocol, signed in as the Phase 0 owner. For
  each page the script saved a full-page screenshot, the visible text and the browser console.
  ADK and classic pages were compared by diffing the visible text.
- **Cleanup:** both servers were stopped and ports 8011 and 5191 are free again.

## Results

| # | State | ADK run | Classic run | Result |
|---|---|---|---|---|
| 1 | Completed, **same model replies** on both runtimes | `8fb390e7` (A01, live) | `b9eec11a` (classic replay of the ADK recording) | **Pass.** The visible text is identical except the agent name, the timestamps and the step durations. |
| 2 | Completed, same replies, other direction | `4551cd46` (ADK replay of the classic recording) | `5c0b8d63` (A01, live) | **Pass,** as in row 1. One `write_file` step shows "0.0s" on one side and no duration on the other. This is timing only (31 ms against 0 ms). |
| 3 | Awaiting approval: pending step, approval card | `4a7ff3de` | `f42263d4` | **Pass.** The two pages look the same. |
| 4 | Approved and resumed, live (Agent B, gemini-2.5-pro) | `e6ff2e78` | an earlier classic B run | **Pass.** Deliverables, checked CSV, summary, steps, cost and tokens all render. |
| 5 | Rejected, with the run continuing | `b1c80403` | (live classic rejection, for layout only) | **Pass.** The note is shown, the step reads "rejected", and the run carries on. |
| 6 | Recovered after a crash; outcome check answered "happened" or "did not happen" | `e5699664`, `08c7c239` | n/a | **Pass.** The run renders. Classic also keeps the "waiting for approval" step after a decision, so this matches. |
| 7 | Runs list | 22 ADK and 25 classic AP runs, plus TB runs | | **Pass.** ADK runs are listed, filtered and counted like classic runs. |
| 8 | Approvals inbox list | ADK and classic items side by side | | **Pass.** |
| 9 | **Run page with a pending outcome check** | `e6c20d84` | n/a (no classic equivalent yet) | **Fail. Expected gap.** |
| 10 | **Inbox: opening the outcome-check item** | `e6c20d84` | n/a | **Fail. Expected gap.** |

**Not a fault:** some ADK runs (rows 5 and 6) show "Completed – needs review". Those runs used
the scripted model from Spike 2, which never writes the checked copy that the agent's output
declares. The platform's output check flags this correctly. A live ADK run (row 4) shows
"Succeeded".

## The gap (rows 9 and 10)

- **Symptom:** both pages fail with "Unexpected Application Error! Cannot read properties of
  undefined (reading 'map')".
- **Cause:** the approval card passes `impact` to
  [ApprovalImpact.tsx:102](../../../frontend/src/components/ApprovalImpact.tsx#L102). That
  component reads `impact.changes` and `impact.rows`, but an outcome-check row stores
  `impact.outcomeCheck` and has neither field.
- **Related:** once decided, an outcome check appears in the Decisions panel as
  APPROVED/REJECTED, with the "teach" icon. Both are wrong for this kind of item (see the UX
  draft §2).
- **Fix, already scoped in the UX draft:**
  - an `approvals.kind` column;
  - a separate card for outcome checks;
  - answers that are distinct from approve and reject;
  - no teach action and no four-eyes for this kind.

  This is Phase 1b work, item 4. Until it ships, outcome checks must stay off for any run that
  users can see.

## Effect on condition C5

| Scope | C5 status |
|---|---|
| Ungated ADK agents (Agent A) | **Met.** Nothing else blocks showing their runs. |
| Gated ADK agents: approvals and rejections | **Met** for the approval states. |
| Recovery with outcome checks | **Not met.** It closes when the outcome-check screen ships (Phase 1b), followed by a re-run of rows 9 and 10. |

## Artefacts

- **In the repository:** [run-page/](run-page/) holds four screenshots: ADK and classic awaiting
  approval, and the two outcome-check failures.
- **Full set:** 18 screenshots with text and console captures, about 11 MB, kept in the session
  scratchpad only. They are reproducible: start the API on 8011 and the scratch build on 5191,
  then open the run ids above.
