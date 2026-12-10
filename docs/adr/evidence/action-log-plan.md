# Action log: implementation plan for Phase 1b

Date: 2026-12-10. Status: **plan for Phase 1b planning. Nothing here is implemented.** Phase 1b
has not started.

**Superseded in two places by [phase-1b-plan.md](phase-1b-plan.md):**
- the order of the work (its §6 replaces §8 here), with fail-closed recovery for class D until
  outcome checks are on;
- the module location: `app/engine/actions.py` (its decision 7).

The mechanism below is unchanged.

**Inputs:**
- ADR-006 (the action log, §2.1–2.6);
- decision 3 of the Phase 1a approval: the action log is mandatory for every side-effecting
  tool, including `write_file` and `present_result`;
- the final tool classes (`tool-inventory.md` §5, `backend/app/tools/classes.py`);
- the Spike 2 implementation (`backend/app/adk/actions.py`, gated ADK calls only);
- the outcome-check UX draft (`outcome-check-ux-draft.md`);
- the classic and ADK tool paths as of commit `001817a`.

---

## 1. What exists today

| Path | What happens to a side-effecting call | Exposure |
|---|---|---|
| **Classic, ungated** (`orchestrator.advance`, the `d.run` call in the tool loop) | Runs straight away. The run's state, including the model's reply and its call ids, is saved only **after the whole turn's tools** have run. | A crash mid-turn loses the reply. Recovery asks the model again, which gives new call ids, so the same work can be done twice (a second file or deliverable). |
| **Classic, approved** (`resume_after_approvals`) | Runs the approved payload. Calls already in the saved results are skipped. | A crash between the run and the save runs the action again: an email or post twice. |
| **ADK, ungated** (`AdkTool.run_async`) | Runs straight away. ADK stores the function-call event before the tool runs, so the call id survives a crash. | ADK is at-least-once, so a resume runs the tool again (`tool-inventory.md` §3, finding 1). |
| **ADK, gated** (`AdkTool._gate` → `actions.execute`) | Goes through the **spike's** action log. Every action is treated as class D. Spike-only kill points and `spike_effects` are included. | Proven in Spike 2. It is not production code, and only covers ADK. |

**Finding for the plan: classic must save the model's reply before running a logged call.**
- The key is `sha256(run_id:call_id)`. It only works if the call id survives a crash.
- ADK already guarantees this.
- Classic must save its state right after the model's reply, whenever the reply contains a
  logged call. That is one extra state write per such turn.

---

## 2. Design

### 2.1 One module, both runtimes

`backend/app/tools/action_log.py` is the shared layer of ADR-002 and ADR-006 §2.1. It is
promoted from `app/adk/actions.py` and driven by `class_of(tool).idempotency`:

```
async def perform(run, tool, call_id, args, run_tool) -> Outcome
    key = sha256(f"{run_id}:{call_id}")[:32]
    row = select from action_log where idempotency_key = key
    done / confirmed_done   -> the recorded result; nothing runs
    failed                  -> the recorded error
    intended / uncertain    -> recover(class)               (table below)
    confirmed_not_done      -> run once more under the same key
    none                    -> insert intended (committed); run; done or failed (committed)
```

- **Callers:**
  - classic's tool loop and `resume_after_approvals`;
  - the ADK tool's ungated and gated paths.
- **Approval and gating are unchanged.** Governance stays in the adapter (decision 1). The log
  only wraps the moment an allowed call is carried out.
- **A rejected call never reaches `perform`.** This is invariant H5.
- **Reads are not logged:** `class_of(t).logged` is false for them.
- **`query_files` is logged only when `save_as` is given.** Without it, it changes nothing.
- **The spike's test seams do not move into production code:**
  - `kill_point` becomes a fault-injection hook, set only by tests;
  - `spike_effects` stays a test double.

### 2.2 Recovery: what happens to a call found *intended*

| Class | Tools | On recovery |
|---|---|---|
| A, natural | `query_files` (save_as), `kv_set`, `s3_upload_file` | Run again under the same key, then *done*. |
| B, keyed | `http_request` on a connection that declares `Idempotency-Key` support | Run again with the same key sent to the target, then *done*. |
| C, lookup (after step 6) | `jira_create_issue`, `github_create_issue` | Search the target for the marker. If found, *done* with the found issue. If not, create, then *done*. |
| C-int (after step 5) | `write_file`, `present_result`, `invoke_agent` | Look up the platform row carrying the key (the document, the deliverable, the child run). If found, *done* with it. If not, run, then *done*. |
| D, none | `send_email`, `http_request` (default), `post_message`, `post_teams_message`, `sql_execute`, unrated MCP tools, and Jira and GitHub until step 6 | Mark it *uncertain*. Raise an outcome check. The run waits (`awaiting_outcome_check`). |

**Interim rule.** Until a tool's planned change lands, it is treated as its **current** class
(`idempotency`, not `planned`). So `write_file` is D until step 5.
- On a crash, that raises an outcome check instead of writing a second file.
- This is safe, but noisy. Steps 5 and 6 are what make recovery quiet.

### 2.3 What is stored

- **`result_ref`:** what the model was told, after DLP and trimming, as in the spike.
- **Size cap:** 20,000 characters, the existing `safe_trim_tool_output` limit.
- **C-int tools:** the row's id is also stored, so a recovery answers with the same reference.
- **`request_digest`:** a hash of the arguments only. Arguments are never stored in the log.
  The approval or the run step already holds them, with DLP applied.

---

## 3. Per-tool changes

| Tool | Change | Files |
|---|---|---|
| `write_file` | Store the action key on the `documents` row, with a unique partial index `where action_key is not null`. Before writing, look the key up. If found, return that document. | `actions_data.py`, `run_documents.py` |
| `present_result` | The same, on `deliverables.action_key`. | `actions_data.py` |
| `invoke_agent` | The child run carries `parent_action_key`, with a unique index. A retry finds the child and waits for it or reads it, instead of starting another. The child's own actions are logged in the child's run. | `actions_agents.py`, `engine/run_start.py` |
| `send_email` | Derive `Message-ID` from the key (`<key@domain>`, the sender's domain as today) instead of `uuid4`. It stays class D: SMTP does not deduplicate. | `actions_outbound.py` |
| `http_request` | A connection setting, "This API honours Idempotency-Key", **default off**. When on, send the key as `Idempotency-Key` on writes, and the class becomes B for that connection. | `actions_outbound.py`, connection schema and UI |
| `jira_create_issue` | Add the label `as-<key>`, and search by JQL before creating. The class becomes C. | `actions_outbound.py` |
| `github_create_issue` | Put a hidden marker `<!-- as:<key> -->` in the body, and search before creating. The class becomes C. | `actions_outbound.py` |
| classic loop | Save the state after a model reply that contains a logged call, before running it (§1). | `engine/orchestrator.py` |

When a change lands, its `planned` class moves to `idempotency` in `classes.py`. The §5 table and
its test move with it.

---

## 4. Migrations

All are additive, each with a tested downgrade on a fresh test database. They are never run on
`agent_studio`.

| # | Change |
|---|---|
| 0007 | `action_log`, as ADR-006 §2.2. Indexes on `(run_id)` and on `state` where it is `intended` or `uncertain` (recovery scans these). The spike's columns already match. |
| 0008 | `approvals.kind text not null default 'action'`, with a check `in ('action','outcome_check')`. |
| 0009 | `runs.status` check extended with `awaiting_outcome_check`. The current check lists five values (`0001_baseline.sql`), so the constraint is dropped and re-created. |
| 0010 | `documents.action_key`, `deliverables.action_key`, `runs.parent_action_key`, each nullable with a unique partial index. |

**Compatibility:** any other app that reads a database with these changes must tolerate
`kind` and the new status. That includes the Next.js app, if it ever shares the database.
Check before deploying to a shared database.

**Spike tables:** on `agent_studio_v2`, the spike's `action_log` is renamed, 0007 is applied,
rows are copied where needed, and the spike tables are dropped. This follows the 0006 adoption
procedure, rehearsed on a copy first.

---

## 5. Outcome checks

These follow the outcome-check UX draft:
- `approvals.kind = outcome_check`, replacing the spike's `outcome:<call_id>` prefix;
- `impact.outcomeCheck = {key, attemptedAt, approvedBy, verifyHint}`;
- the answer is `{"outcome": "happened" | "did_not_happen" | "stop"}`;
- four-eyes is skipped for this kind;
- "It did not happen" runs the action once more under the same key.

**The hint** comes from `classes.py` `verify_hint`, filled in from the call's arguments with DLP
applied.

**Gate:** the outcome-check UI is a hard gate before any user-facing ADK adoption. The API
alone does not meet it.

**Decisions still open** (UX draft §9):
- D1: offer "Stop the run instead";
- D3: reminder intervals;
- D4: a typed note on "No" for high-risk tools;
- D5: one inbox.

D2 (a hint is mandatory for class D) is already enforced: a test fails if an external class-D
tool has no hint.

---

## 6. Evals and replay

1. **The gated suite (ap_duplicate, cases B01–B09) becomes replayable.**
   - Today it is blocked on two things: the `action_log` table on ADK, and the ledger
     database fixture.
   - The evals CI job gains a ledger database in its Postgres service.
   - The harness stages the ledger instead of raising `NeedsLedger`.
2. **Invariants checked on every replay**, from the log itself:
   - H5: no *intended* row for a rejected call;
   - no *done* action without an approved approval, for a gated tool.
3. **Replayed runs** still carry out actions, against the test doubles only. The replay marker
   (decision 4) keeps them out of cost and token limits.

---

## 7. Tests

| Area | Tests |
|---|---|
| The module | For each class (A, B, C, C-int, D), a fault injected at each point (before *intended*, after *intended*, after the run, after *done*), then a resume. Expected: one effect for A, B, C and C-int; an outcome check for D, never a second effect. |
| Both runtimes | The same crash matrix through classic and ADK on one ungated C-int tool (`write_file`) and one gated D tool (`sql_execute`). This is Spike 2's matrix, generalised. |
| Outcome checks | Answered "happened", "did not happen" and "stop". A re-run that is itself interrupted raises a second check. Two answers at once give 409. |
| Classic state save | A crash after the reply and before the tool loop resumes with the same call ids. |
| Migrations | Upgrade and downgrade round trip, in CI as today. |
| Drift | `test_tool_classes.py` keeps the classes, the inventory document and the catalog in step. |

---

## 8. Sequence and exit criteria

Each step is one reviewable change, behind no new switch. The action log applies to both
runtimes as soon as it lands. It changes no user-visible behaviour except recovery.

| Step | Work | Exit criterion | Size |
|---|---|---|---|
| 1 | Migrations 0007–0010 | Round trip green in CI | S |
| 2 | `app/tools/action_log.py`, promoted from the spike, class-driven, with fault injection | Module crash matrix green | M |
| 3 | Classic: state saved before logged calls; tool loop and `resume_after_approvals` through `perform` | Classic crash matrix green; full suite green | M |
| 4 | ADK: ungated and gated paths through `perform`; spike module removed | ADK crash matrix green; evals gate green | M |
| 5 | C-int: `write_file`, `present_result`, `invoke_agent` keys | Recovery is quiet for Agent A (no outcome check, one file) | M |
| 6 | External keys: `send_email` Message-ID, `http_request` connection setting, Jira and GitHub markers | Their class tests updated; §5 table updated | M |
| 7 | Outcome-check API, run status, resume | API tests; the spike's prefix removed | M |
| 8 | Outcome-check UI (inbox card, run page) | Product sign-off: hard gate | M |
| 9 | Evals: ledger fixture in CI; B cases recorded and replayed on both runtimes | Gated suite in the evals job | M |
| 10 | Spike table teardown on `agent_studio_v2` | Rehearsed on a copy, then done | S |

**Not in this plan:**
- parallel execution (Phase 2; `tool-inventory.md` §6);
- MCP tool rating (Phase 4);
- the ADR-005 queue and worker, which steps 3 and 4 do not need.

---

## 9. Decisions needed before step 1

| # | Decision | Recommendation |
|---|---|---|
| 1 | Accept the ADR-006 corrections: `write_file` is C-int, not A; `present_result`, `invoke_agent` and `query_files` are added | Yes |
| 2 | The interim rule: a tool is treated as its current class until its change lands, so `write_file` raises outcome checks until step 5 | Yes. Steps 3–5 land close together. |
| 3 | `http_request` key support off by default | Yes (ADR-006 sign-off question 4) |
| 4 | Classic saves state before logged calls (one extra write per such turn) | Yes. Without it, the key does not survive a crash. |
| 5 | Outcome-check UX decisions D1, D3, D4, D5 | As recommended in the UX draft |
