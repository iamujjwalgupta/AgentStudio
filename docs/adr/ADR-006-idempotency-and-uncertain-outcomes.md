# ADR-006: Idempotency keys and uncertain outcomes for side-effecting actions

| | |
|---|---|
| Status | Proposed, amended after Phase 0: accepted by the programme 2026-12-10, Tech Architect sign-off pending |
| Decides | How the platform guarantees that an action changing something outside it (an email, a post, a record) never happens twice, and what happens when it cannot know whether it happened |
| Depends on | ADR-005 (recovery and resume). Validated by Spike 2's kill test; confirmed by Phase 1's kill tests at every step boundary |

## 1. Context

Today, the classic engine runs a tool by calling `ToolDef.run` (`orchestrator.py:666`), or after
an approval (`:828`). Nothing records that an action is about to happen or has happened, apart
from the step written after it returns.

**A crash between "the email was sent" and "the step was saved"** is invisible: a recovered run
would ask the model again, which may send it again. Today that is masked only because nothing
recovers runs (ADR-005 changes that).

Side-effecting actions today:
- `http_request`, `send_email`, `post_message`, `post_teams_message`, `sql_execute`;
- `s3_upload_file`, `jira_create_issue`, `github_create_issue`, `kv_set`, `write_file`;
- `invoke_agent`.

Later: MCP write tools and A2A calls.

## 2. Decision (recommended)

### 2.1 Every side-effecting action goes through the action log

The **shared tool execution layer**, used by both runtimes (ADR-002), wraps every action whose
tool is marked `effects: true` in its definition:

```
1. key   = idempotency_key(run_id, tool_call_id)   -- sha256, hex, 32 chars
2. look up action_log by key
     done                  -> return the recorded result; do not execute
     intended              -> recovery path (§2.4)
     none                  -> continue
3. insert action_log (key, state='intended', request digest)   -- committed before executing
4. execute, passing the key to the target where it supports one (§2.3)
5. update action_log set state='done', result_ref                -- committed before returning
   (on a definite failure: state='failed', error; the model sees the error as today)
```

- `tool_call_id` is the provider's tool-use id on classic (already stored in run state and on
  `approvals.tool_use_id`) and ADK's function-call id on ADK. Both are persisted before the
  action runs, so the key is stable across a resume.
- A child run (`invoke_agent`) uses the same mechanism: a child is created at most once per
  parent tool call.

### 2.2 The table

```sql
create table action_log (
  id              uuid primary key default gen_random_uuid(),
  run_id          uuid not null references runs(id) on delete cascade,
  org_id          uuid not null references orgs(id) on delete cascade,
  tool            text not null,
  tool_call_id    text not null,
  idempotency_key text not null unique,
  state           text not null check (state in ('intended','done','failed','uncertain','confirmed_done','confirmed_not_done')),
  request_digest  text not null,          -- hash of the arguments, never the arguments
  result_ref      jsonb,                   -- what the model was told (DLP applied), or a pointer
  error           text,
  created_at      timestamptz not null default now(),
  updated_at      timestamptz not null default now()
);
```

### 2.3 Per-tool mechanisms

| Class | Behaviour on retry | Tools |
|---|---|---|
| **A. Naturally idempotent** (same input, same end state) | Retried | `write_file`, `s3_upload_file` (deterministic object key), `kv_set` |
| **B. Keyed at the target** | Retried with the same key; the target deduplicates | `http_request` with the `Idempotency-Key` header, **only** when the connection declares the API honours it; `send_email` with a deterministic `Message-ID` *and* the action log (SMTP does not deduplicate, so class D applies after a crash); A2A with a deterministic task id |
| **C. Deduplicated by lookup** | Search for the key marker; create only if absent | `jira_create_issue` (label `as-<key>`), `github_create_issue` (hidden marker in the body); child runs (`invoke_agent`, keyed by the parent call) |
| **D. Not idempotent, no lookup** | **Never retried automatically**; an outcome check (§2.4) | `post_message`, `post_teams_message`, `sql_execute`, `send_email` after a crash, `http_request` without key support, MCP write tools whose servers do not support keys |

**A tool's class is part of its definition** (`effects`, `idempotency: natural | keyed |
lookup | none`), reviewed when the tool is added. MCP tools default to `none` until an admin
rates them.

### 2.4 Recovery and uncertain outcomes

When a run resumes (ADR-005: recovery, or after an approval) and finds an action left
*intended*:

| Class | Action |
|---|---|
| A, B, C | Execute again under the same key (the target or the lookup prevents a duplicate), then *done* |
| D | Mark *uncertain*; create an **outcome check** for a person; the run waits (`awaiting_outcome_check`) |

**An outcome check** is an approval of a new *kind*:
- **Storage:** additive column `approvals.kind`, default `action`, new value `outcome_check`.
  It reuses the inbox, notifications, roles and audit.
- **The question:** "Did this happen?", with what was attempted, when, and the target. Arguments
  are shown with DLP applied.
- **Answers,** mapped onto the existing statuses so the database constraint is unchanged:
  - "It happened" (`approved`) → *confirmed_done*. The model is told the action completed
    earlier, as confirmed by the person who answered.
  - "It did not happen" (`rejected`) → *confirmed_not_done*. The action is executed **once more
    under the same key**, then *done* or *failed*.
- **Who may answer:** anyone who may decide approvals in the workspace. Four-eyes does not apply
  (it is a statement of fact, not an authorisation). The answer and its author are audited.

### 2.5 Approvals and idempotency together

- An approved action follows §2.1 as part of resume, so a crash after approval but before
  execution is safe.
- A **rejected** action never gets an *intended* entry (hard invariant H5, ADR-003).

### 2.6 What is not covered

- **Effects inside the target after a successful call** (for example, a webhook the target fires
  on receipt) are the target's concern.
- **Reads** (`sql_query`, `fetch_url`, `read_document`, searches) are not logged. They are
  repeated freely, as today.

## 3. Alternatives considered

| Alternative | Why not |
|---|---|
| At-most-once: never retry after a crash; fail the run | Loses work that was safe to retry (classes A–C); forces people to redo whole runs |
| At-least-once: always retry | Sends duplicate emails and posts (class D); unacceptable for governed agents |
| Transactional outbox for every action | Exactly-once delivery requires the target to participate; most of our targets cannot. The action log *is* an outbox for the cases where they can |
| Ask the model to check whether it already acted | Unreliable and unverifiable; contradicts the governance stance |
| Temporal-style activities | Same guarantees, provided by a platform we chose not to adopt (ADR-005) |

## 4. Consequences

**Positive.**
- No action runs twice silently.
- Every uncertain case is visible to a person and audited.
- The same guarantee holds on both runtimes and for future MCP and A2A tools.

**Negative.**
- Two extra writes per side-effecting action.
- Each tool's idempotency class must be decided and maintained.
- People occasionally answer "Did this happen?" checks.

## 5. Risks and mitigations

| Risk | Mitigation |
|---|---|
| A tool misclassified as A–C that is really D | Class reviewed with the tool; default `none` for anything new (MCP included); kill tests per tool |
| Keys differ across a resume (tool call ids not stable) | Ids persisted before execution (classic state, ADK session); a test that resumes and asserts the same key |
| Outcome checks pile up | Alerts for waiting checks (roadmap initiative 10); the run page shows the check |
| `result_ref` storing sensitive output | DLP applied; a pointer instead of the content for large or sensitive results; deleted with the run |

## 6. Evidence required for acceptance

- **Spike 2:** for one class-D gated action, kill before *intended*, between *intended* and
  *done*, and after *done*:
  - the first resumes normally;
  - the second creates an outcome check and does not execute;
  - the third returns the recorded result without executing.
- **Phase 1 exit (confirms):** the same three cases for every side-effecting tool, on both
  runtimes.

## 7. Tech Architect sign-off questions

1. **Classes:** do you agree with the class of each tool in §2.3, in particular treating
   `send_email` as class D after a crash (SMTP cannot deduplicate)?
2. **Outcome checks:**
   - Is "anyone who may decide approvals, no four-eyes" right for a factual check?
   - Should "It did not happen" execute automatically, or need a second confirmation for
     high-risk tools?
3. **Defaults for new tools:** `none` (never retried, always checked) until rated. Confirm.
4. **`http_request`:** retried with a key only where the connection declares support. Should
   the connection form ask for it, with a default of "not supported"?
5. **Scope:** is cancellation's "done actions are not undone" (ADR-005) consistent with your
   expectations for compensation? Or should compensating actions be designed later?

## Amendments after Phase 0

Accepted by the programme on 2026-12-10, **pending Tech Architect sign-off**. Evidence: `evidence/phase-0-closeout.md` and the spike reports it links.

1. **The action log is mandatory for every agent with side effects, on both runtimes.** On ADK this is a correctness requirement: on resume, ADK re-executes confirmed calls at least once, and it re-runs a parallel batch together.
2. **Outcome checks:**
   - add the `approvals.kind = outcome_check` column and the `awaiting_outcome_check` status, as written;
   - they pause without raising an exception;
   - they have their own inbox card and answers ("Yes, it happened" / "No, it did not happen"), never Approve/Reject. The route refuses an Approve/Reject decision for this kind;
   - four-eyes does not apply.

   Draft: `evidence/outcome-check-ux-draft.md`.
3. **The standard kill-test set** is before *intended*, after *intended*, after execute and after *done*.
4. **Class-D tools** provide a `verify_hint`, pending decision D2.
