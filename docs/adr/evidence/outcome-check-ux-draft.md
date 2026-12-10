# Outcome check ("Did this happen?"): UX and approval flow, draft

Date: 2026-12-10. Status: **draft for product and Tech Architect review.** No code yet.

Basis:
- ADR-006 §2.4 (uncertain outcomes);
- the Spike 2 implementation (`backend/app/adk/actions.py`);
- today's approvals inbox (`frontend/src/pages/ApprovalsPage.tsx`) and decision route
  (`backend/app/api/approvals.py`).

## 1. When it appears

An outcome check is raised **only** in this situation:
- an action reached the log as *intended*;
- the run then stopped before the action was marked *done*, through a crash, a deploy or a
  timeout;
- the tool is **class D** (ADR-006 §2.3), meaning the platform cannot tell by itself whether
  the action took effect.

Classes A–C never ask a person. They run again under the same key, and the key or a lookup
prevents a duplicate.

The question is **a statement of fact, not an authorisation.** That one difference drives most
of the design below.

## 2. Why the current approval card cannot be reused as it is

If an outcome check is stored as an `approvals` row (as in the spike), today's inbox renders it
as an ordinary approval. Five things go wrong:

| Today's card shows | Problem for an outcome check |
|---|---|
| "What would happen if you approve" | Nothing will happen on "yes". The question is what already happened. |
| **Approve and continue** / **Reject** | "Reject" means "it did not happen", which **runs the action again.** A reviewer who rejects out of caution causes a re-execution. That is the most dangerous mistake in this flow. |
| **Reject and teach** | Meaningless here: the agent did nothing wrong. |
| Four-eyes block ("you started this run…") | ADR-006 says four-eyes does not apply to a statement of fact. The person who started the run is often the one who knows the answer. |
| "Approved" / "Rejected" in history | Misleading in the audit trail and the decided list. |

**Conclusion:** the inbox needs a distinct card for `kind = outcome_check`. The API needs
distinct answers. Approvals data, notifications, roles and audit can all be reused.

## 3. The flow end to end

```
Run ──► gated action ──► Approval (today's flow) ──► approved
                                                      │
                                         action log: intended
                                                      │
                                   process stops here ✕ (crash / deploy)
                                                      │
          sweeper claims the expired lease ──► runtime.resume
                                                      │
                     log entry still "intended", tool is class D
                                                      │
                   log → uncertain; outcome check created; run → awaiting_outcome_check
                                                      │
                       notification ──► inbox card "Did this happen?"
                                    │                              │
                         "Yes, it happened"             "No, it did not happen"
                                    │                              │
                 log → confirmed_done            confirmation step ("run it again once?")
                 model told: "carried out                          │
                 earlier, confirmed by <name>"         log → confirmed_not_done
                                    │                  action runs once, same key
                                    │                  → done / failed (model told as usual)
                                    └──────────────┬───────────────┘
                                                   ▼
                                            run continues
```

A third answer is **proposed, not in ADR-006 yet:** **"Stop the run instead."**
- The action is neither repeated nor assumed done, and the run is cancelled (needs ADR-005
  Cancel).
- This is for when the person cannot find out, or does not want the agent to continue.
- **Decision needed (D1).**

## 4. Inbox

### 4.1 List

Outcome checks sort **above** approvals, because a run is stuck mid-action. Each carries a
distinct badge:

```
┌ Approvals ────────────────────────────────────────────────────────────────────┐
│ Waiting 3   Decided                                                           │
│                                                                               │
│ ◆ DID THIS HAPPEN?  Put invoice 1073 on payment hold      AP Duplicate Checker│
│                     interrupted 12 min ago · run a1b2c3                       │
│ ● High risk         Send remittance email to vendor       AP Notifier         │
│ ● Medium risk       Post journal JE-2026-114              GL Poster           │
└───────────────────────────────────────────────────────────────────────────────┘
```

- **Summary tiles:** add **"Need a check"** (count, warning tone) beside "Waiting for a
  decision".
- **Decided tab:** answers show as **"Happened"** / **"Did not happen — run again"** /
  **"Run stopped"**, never as Approved or Rejected. Add these values to the outcome filter.

### 4.2 Detail card

```
┌──────────────────────────────────────────────────────────────────────────────┐
│ ◆ Outcome check · interrupted 12 min ago · since 10 Dec 14:02                │
│ Did this happen?  Put invoice 1073 on payment hold                           │
│ AP Duplicate Checker · Open the run · started by Asha R.                     │
│                                                                              │
│ WHAT WE KNOW                                                                 │
│  The agent started this action at 14:02:11 (approved by Ravi K. at 14:01).   │
│  The system stopped before it could record the result, so we cannot tell    │
│  whether it took effect.                                                     │
│                                                                              │
│ WHAT WAS ATTEMPTED                                                           │
│  [ApprovalImpact: the same preview reviewers saw when approving it]          │
│  Show the exact data ▾      Reference: 7f3c…e21 (idempotency key)            │
│                                                                              │
│ HOW TO CHECK                                                                 │
│  Look in AP ledger (ap_demo): invoice 1073 — is "payment hold" set?          │
│                                                                              │
│ Note (optional, kept in the audit trail)                                     │
│ [ e.g. Checked in SAP: hold is set, set by the agent at 14:02. ]             │
│                                                                              │
│  [ Stop the run instead ]          [ No, it did not happen ] [ Yes, it happened ] │
│                                                                              │
│  Yes → the agent continues and does not repeat it.                           │
│  No  → the platform carries it out once more, then the agent continues.      │
└──────────────────────────────────────────────────────────────────────────────┘
```

Rules:
- **Answers name the fact.** "Yes, it happened" and "No, it did not happen", each with its
  consequence printed underneath. Never Approve or Reject.
- **"No" asks for confirmation,** because it repeats a side effect:

  > Run "Put invoice 1073 on payment hold" again now? Only choose this if you have checked
  > that it did not happen. [Cancel] [Run it again]

  - For high-risk tools, the confirmation also requires the note.
- **"How to check"** comes from a new optional `ToolDef` field (`verify_hint`) with the target
  filled in from the arguments. If a tool has none, the line reads "Check the target system
  for this action before answering." **Decision (D2):** make `verify_hint` mandatory for
  class-D tools.
- **No four-eyes, no self-approval banner.** Anyone who may decide approvals in the workspace
  may answer, including the person who started the run.
- **No "teach" action.**
- **DLP applies to the arguments shown,** as on approval cards.

## 5. Run page

| Moment | Status chip | Timeline step |
|---|---|---|
| Waiting | **Waiting for a check** (new; amber) | "Put invoice 1073 on payment hold — interrupted; did it happen?" with a link to the inbox card |
| Answered "Yes" | back to Running → Completed | "Put invoice 1073 on payment hold — carried out earlier (confirmed by Asha R.)" |
| Answered "No" | Running | "Confirmed not done by Asha R. — carried out once more", then the normal tool step |
| Stopped | Cancelled | "Run stopped by Asha R. at an outcome check" |

The run list's status filter gains **"Waiting for a check."** The run page check (§5.3 of the
close-out) must include these states.

## 6. Notifications

The same channels as approvals, with distinct wording:

> **AP Duplicate Checker stopped mid-action.** Please confirm whether "Put invoice 1073 on
> payment hold" happened. The run waits until someone answers.

- **Audience:** the people who may decide approvals, plus the person who started the run.
- **Reminders:** after 4 hours, then daily (D3: intervals).
- **Never auto-answered.** ADR-006: an uncertain action is never repeated without a person.

## 7. Data and API (for the Phase 1 design; additive only)

| Item | Proposal |
|---|---|
| `approvals.kind` | New column, default `action`, value `outcome_check` (ADR-006 §2.4). |
| Link to the action | `approvals.tool_use_id` = the original call id; `impact.outcomeCheck` = `{key, attemptedAt, approvedBy, verifyHint}`. The spike's `outcome:<call_id>` prefix goes away once `kind` exists. |
| Run status | `awaiting_outcome_check`. Additive; screens that do not know it show "Waiting". |
| Answer | `POST /api/approvals/{id}` with `{"outcome": "happened" \| "did_not_happen" \| "stop", "comment"}` for `kind = outcome_check`. Stored on the existing statuses (`approved` / `rejected`; `stop` as `rejected` plus a run cancel) so the database constraint is unchanged. **`{"decision": …}` is refused for outcome checks (400),** so an older client cannot answer one with Approve/Reject by mistake. |
| Permission | `can_decide(role)` only. `decision_check`'s segregation-of-duties branch is skipped for this kind. |
| Audit | "Outcome confirmed: happened", "Outcome confirmed: did not happen — action run again", "Run stopped at an outcome check", each with tool, run, key and note. |
| List API | `kind` returned on each item. The `canDecide` and `blocked` computation ignores four-eyes for this kind. |
| Both runtimes | The action log and outcome checks apply to classic and ADK alike (the condition: the action log is mandatory for side effects). |

## 8. Edge cases

1. **Several uncertain actions in one run** (a parallel batch): one card per action, grouped
   under the run. The run continues when all are answered.
2. **The re-run fails:** normal tool error. The model is told, the log reads *failed*, and no
   further check is raised.
3. **The re-run is itself interrupted:** a new check is raised for the same key, and the card
   says "second attempt".
4. **The run is cancelled while waiting:** the card closes as "Run cancelled", with no answer
   recorded.
5. **The agent was unpublished or changed while waiting:** the answer is still accepted. The
   run resumes on the version it started with, as approvals do today.
6. **The answer arrives from two people at once:** the first wins. The second sees "Already
   answered by …" (409, as today).

## 9. Decisions needed

| # | Decision | Recommendation |
|---|---|---|
| D1 | Offer "Stop the run instead" | Yes. It needs ADR-005 Cancel, which is in Phase 1 anyway. |
| D2 | `verify_hint` mandatory for class-D tools | Yes. Without it, the person may guess. |
| D3 | Reminder intervals | 4 hours, then daily. |
| D4 | Typed note required on "No" for high-risk tools | Yes. |
| D5 | A separate "Checks" tab instead of a section in Approvals | No. Keep one inbox; badge and sort first. |
