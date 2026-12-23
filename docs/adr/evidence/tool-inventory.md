# Tool inventory: risk, idempotency and concurrency classes

Date: 2026-12-10. Readiness item R3. Status: **final for Phase 1b planning** (WS6 part 2).
The classes are in code (`backend/app/tools/classes.py`, WS7) and §5 is checked against it by
`tests/test_tool_classes.py`. The two ADR-006 corrections in §3 still need Tech Architect sign-off.

**Companion documents:**
- `action-log-plan.md`: how Phase 1b puts these classes to work;
- §6 below: which tools may run in parallel, and which stay sequential.

**Inputs:**
- ADR-006 §2.3 (idempotency classes A–D);
- ADR-002 amendment 2 (sequential by default until each tool has a concurrency class);
- the code of all 21 tools in `backend/app/tools/` (registry `catalog.py`, actions
  `actions_*.py`), read on 2026-12-10.

---

## 1. The classes

**Risk** (existing, from `catalog.py`). The gate floor in `run_input.effective_gate`:
- *medium* and *high* always wait for approval, whatever the spec says;
- *low* follows the spec;
- runtime-granted tools run on their own.

**Effect:**
- **none:** reads only;
- **internal:** writes platform rows or files, inside the workspace;
- **external:** changes something outside the platform.

**Idempotency class** (ADR-006):

| Class | Meaning | On retry or recovery |
|---|---|---|
| A | Naturally idempotent: the same input gives the same end state | Retried under the same key |
| B | Keyed at the target: the target deduplicates on a key we send | Retried under the same key |
| C | Deduplicated by lookup: we search for our key marker, then create only if absent | Look up, then create if absent |
| C-int | **New:** the same as C, but the lookup is in the platform's own tables (the action key stored on the row written) | Look up, then write if absent |
| D | Neither: no key, no lookup | Never retried automatically; an outcome check ("Did this happen?") |
| — | Read only | Not logged; repeated freely (ADR-006 §2.6) |

**Concurrency class** (new; it decides what may run at the same time within one model turn):

| Class | Meaning |
|---|---|
| **P** (parallel-safe) | No side effects, and no dependence on another call in the same turn. |
| **R** (run-serial) | Reads or writes run-scoped state that a later call in the same turn may depend on: the run's steps, files, views or deliverables. |
| **X** (exclusive) | An external write. It runs alone, in the order the model asked, under the action log. |

**The scheduling rule** (proposed for Phase 2, when the adapter is hardened):
- A turn's calls run concurrently **only if every call in the turn is P**.
- Any R or X call makes the whole turn run one call at a time, in the model's order. This is
  what the spike does today for every turn (`AdkRun.tool_lock`), and what classic does.
- The rule is deliberately coarse. Concurrency only gains time on read-heavy turns, which
  is where P applies.

---

## 2. The inventory

| Tool | Risk (gate) | Effect | Idempotency | Concurrency | Action log | Notes and required changes |
|---|---|---|---|---|---|---|
| `web_search` | low | none (paid provider call) | — | P | No | Costs money per call but changes nothing. A repeat is safe. |
| `fetch_url` | low | none | — | P | No | A GET with SSRF checks on every hop. |
| `read_document` | low | none | — | P | No | |
| `load_skill` | low, runtime | none | — | P | No | |
| `load_skill_resource` | low, runtime | none | — | P | No | One file of an attached skill. |
| `github_read_file` | low | none | — | P | No | |
| `jira_search_issues` | low | none | — | P | No | |
| `kv_get` | low | none | — | P | No | Sees `kv_set` only when not in the same turn. The scheduling rule guarantees this, because `kv_set` is X. |
| `sql_query` | low | none | — | P | No | Already enforced read-only (`default_transaction_read_only = on`). |
| `query_files` | low, runtime | internal when `save_as` is used | A (`file_views` upserts on `run_id, name`) | **R** | Yes, when `save_as` is used | A saved view is read by later calls in the run, so the order matters. |
| `write_file` | low | internal: a file plus a `documents` row | **C-int**, after a change | **R** | **Yes** | **Not idempotent today.** Each call writes a timestamped file and inserts a new `documents` row, so a retry duplicates the deliverable. ADR-006 §2.3 lists it as A; this corrects that. **Change:** store the action key on the `documents` row (or derive the path from it), and look it up before writing. Its figures check and `source_document` read the run's earlier steps, hence R. |
| `present_result` | low, implicit | internal: a `deliverables` row | **C-int**, after a change | **R** | **Yes** | **Not idempotent today:** each call inserts a `deliverables` row. **Change:** store the action key on the row. It reads the run's earlier queries (figures), hence R. |
| `invoke_agent` | low | internal: a child run, which may itself act | **C-int** (a child is created at most once per parent call, ADR-006 §2.1) | **R** | **Yes** | **Change:** key the child run on the parent's call (`runs.parent_call_key`, or the action log's `result_ref`), so a retry finds the child instead of starting another. Its effects belong to the child's own run and are logged there. |
| `kv_set` | medium (approval) | external | A | X | Yes | Idempotent for the same value. **Caveat:** a retry after another writer changed the key overwrites the newer value. This is accepted, because the call was approved with this value. |
| `s3_upload_file` | medium (approval) | external | A | X | Yes | The object key comes from the arguments, so the same call writes the same object. |
| `send_email` | medium (approval) | external | **D** (B when the server supports it, see notes) | X | Yes | **Change:** derive `Message-ID` from the action key; today it is `uuid4`. SMTP does not deduplicate, so after a crash between *intended* and *done* the class is **D**, as ADR-006 already says. |
| `http_request` | medium (approval) | external for writes; none for GET/HEAD/OPTIONS | Writes: **D** by default; **B** when the connection declares `Idempotency-Key` support. Reads: — | X (P for GET/HEAD/OPTIONS later; X until then) | Yes, for writes | **Change:** a connection setting, "API honours Idempotency-Key", default **off** (ADR-006 sign-off question 4). When it is on, send the action key as `Idempotency-Key`. |
| `jira_create_issue` | medium (approval) | external | **D now; C** after a change | X | Yes | **Change for C:** add the label `as-<key>`, and search for it before creating. Until then it is D. |
| `github_create_issue` | medium (approval) | external | **D now; C** after a change | X | Yes | **Change for C:** put a hidden marker `<!-- as:<key> -->` in the body, and search for it before creating. Until then it is D. |
| `post_message` (Slack) | medium (approval) | external | **D** | X | Yes | Incoming webhooks cannot deduplicate or be searched. |
| `post_teams_message` | medium (approval) | external | **D** | X | Yes | As Slack. |
| `sql_execute` | **high** (approval) | external | **D** | X | Yes | Already checks that it changes exactly the approved records (`_execute_as_approved`). **Candidate for automatic verification later:** the approved impact lists the records, so the platform could check their state instead of asking a person. Until then: an outcome check. |

**Totals:**

| Group | Count | Tools |
|---|---|---|
| P, read only | 8 | |
| R | 4 | `query_files`, `write_file`, `present_result`, `invoke_agent` |
| X | 9 | |
| **Under the action log** | 13 | the R and X tools, with `query_files` only when `save_as` is used |
| Class D today | 7 | `send_email`, `http_request` writes, `jira_create_issue`, `github_create_issue`, `post_message`, `post_teams_message`, `sql_execute` |
| Class D after the planned changes | 5 | Jira and GitHub move to C, so the list is `send_email`, `http_request` writes without key support, `post_message`, `post_teams_message`, `sql_execute` |

---

## 3. Findings that change earlier documents

1. **Ungated agents have side effects too.** `write_file`, `present_result`, `invoke_agent`
   and `query_files save_as` are low-risk and run without approval. On ADK, a crash between a
   tool's run and the stored event re-runs the tool on resume (ADK is at-least-once). For
   Agent A (Trial Balance), which writes files and presents results, that means a duplicate
   deliverable. So decision 6 ("the action log is mandatory for every ADK agent with side
   effects") **covers Agent A.** The spike only routed *gated* calls through the action log
   (`app/adk/tools.py`, `_gate`). The ungated path must use it too.
   - **Effect on gates:** the "action log complete" gate applies before **any** user-facing
     ADK switch, including ungated agents. That matches the gate list you set.
2. **ADR-006 §2.3 needs two corrections:**
   - `write_file` is C-int (after a change), not A;
   - the table should list `present_result`, `invoke_agent` and `query_files` as C-int or A.

   Proposed as an ADR-006 amendment at sign-off.
3. **Five code changes are needed** before the action log can treat these tools by their
   class. Each is small, and all are Phase 1b work:
   - `documents` and `deliverables` key columns (`write_file`, `present_result`);
   - child-run key (`invoke_agent`);
   - `Message-ID` from the key (`send_email`);
   - the connection setting for `Idempotency-Key` (`http_request`);
   - lookup markers (Jira, GitHub).
4. **`verify_hint` for the class-D tools** (decision D2), as shown to the person in an
   outcome check:

   | Tool | Hint |
   |---|---|
   | `send_email` | "Check the recipients' inboxes or your sent log for subject *S* around *time*." |
   | `post_message`, `post_teams_message` | "Look in *channel* for a message around *time* starting '*first 80 characters*'." |
   | `http_request` | "Check *connection*'s system for the effect of *METHOD path* around *time*." |
   | `jira_create_issue`, `github_create_issue` (while D) | "Search *project or repo* for an issue titled *title*." |
   | `sql_execute` | "Check whether these *N* records (listed) already show the change: *purpose*." |

5. **Not covered here:** MCP tools (Phase 4). They default to idempotency `none` (class D)
   and concurrency X until an admin rates them (ADR-006 sign-off question 3).

---

## 4. Where the classes live

- **In code:** `backend/app/tools/classes.py` (WS7). One `ToolClass` per tool in
  `catalog.TOOLS`: `effect`, `idempotency`, `concurrency`, `logged`, `verify_hint`, and
  `planned` (the class a tool moves to once its Phase 1b change lands).
- **Unrated tools** (MCP, until an admin rates them) get `UNRATED`: external, class D,
  concurrency X, logged.
- **`may_run_together(tool_ids)`** is the scheduling rule of §1. Nothing calls it yet; every
  turn still runs one call at a time (decision 5).
- **Checked by `tests/test_tool_classes.py`:**
  - every registered tool has an entry, so a tool cannot be added unclassified;
  - medium- and high-risk tools are never reads;
  - the totals in §2;
  - §5 below equals the code.

---

## 5. Final classification (the Phase 1b input)

This table is the consumable. It is compared with `classes.py` by a test, so a change to
either without the other fails CI.

- **Idempotency** uses the code's names:
  - `natural` = A;
  - `keyed` = B;
  - `lookup` = C;
  - `lookup_internal` = C-int;
  - `none` = D;
  - `—` = a read.
- **Planned** is the class after the Phase 1b change, if it differs.
- `write_file`, `present_result` and `invoke_agent` moved from D to C-int in Phase 1b stage 4
  (their rows carry the call's action key).
- `jira_create_issue` and `github_create_issue` moved from D to C in Phase 1b stage 7: each
  issue carries the call's key as a marker, and a repeat looks for its own issue first. The
  hint is kept for when it cannot tell (too many new issues to look through).
- **Hint** marks the tools that carry a "Did this happen?" hint.

<!-- classes:begin -->
| Tool | Effect | Idempotency | Planned | Concurrency | Logged | Hint |
|---|---|---|---|---|---|---|
| `web_search` | none | — | — | P | no | no |
| `fetch_url` | none | — | — | P | no | no |
| `read_document` | none | — | — | P | no | no |
| `load_skill` | none | — | — | P | no | no |
| `load_skill_resource` | none | — | — | P | no | no |
| `github_read_file` | none | — | — | P | no | no |
| `jira_search_issues` | none | — | — | P | no | no |
| `kv_get` | none | — | — | P | no | no |
| `sql_query` | none | — | — | P | no | no |
| `query_files` | internal | natural | — | R | yes | no |
| `write_file` | internal | lookup_internal | — | R | yes | no |
| `present_result` | internal | lookup_internal | — | R | yes | no |
| `invoke_agent` | internal | lookup_internal | — | R | yes | no |
| `kv_set` | external | natural | — | X | yes | no |
| `s3_upload_file` | external | natural | — | X | yes | no |
| `send_email` | external | none | — | X | yes | yes |
| `http_request` | external | none | — | X | yes | yes |
| `jira_create_issue` | external | lookup | — | X | yes | yes |
| `github_create_issue` | external | lookup | — | X | yes | yes |
| `post_message` | external | none | — | X | yes | yes |
| `post_teams_message` | external | none | — | X | yes | yes |
| `sql_execute` | external | none | — | X | yes | yes |
| *unrated (MCP)* | external | none | — | X | yes | yes |
<!-- classes:end -->

**Notes:**
- **Per call (stage 7, `app/tools/call_class.py`).** The table gives each tool's default. Two
  tools are safer for some calls:

  | Tool | Call | Connection setting | Class |
  |---|---|---|---|
  | `http_request` | GET, HEAD, OPTIONS | any | natural (A) |
  | `http_request` | PUT, DELETE | `retries: "http"` or `"idempotency-key"` | natural (A) |
  | `http_request` | POST, PATCH | `retries: "idempotency-key"` (header: `idempotencyHeader`, default `Idempotency-Key`) | keyed (B) |
  | `http_request` | anything else | none | none (D) |
  | `sql_execute` | INSERT, UPDATE, DELETE | `markChanges: true` (keeps `agent_studio_changes` in that database) | lookup (C) |
  | `sql_execute` | INSERT, UPDATE, DELETE | none | none (D) |

  The settings are set through the connections API for now (the Connections form does not show
  them). A call whose first attempt ran as D is never repeated as anything safer
  (`action_log.attempted_as`).
- **`send_email`** stays D even after its `Message-ID` change. SMTP does not deduplicate on
  `Message-ID`; the change only makes duplicates recognisable to the recipient's client.

---

## 6. Parallel execution: which tools may run together

**The question.** When one model turn asks for several calls, may they run at the same time?

**The answer:**
- **Yes, only when every call in the turn is P.**
- **Otherwise the whole turn runs one call at a time, in the model's order.**
- Decision 5 keeps every turn sequential until this rule is implemented. That is Phase 2
  (adapter hardening), not Phase 1b.

### 6.1 May run in parallel (P): 8 tools

Each one changes nothing, and none writes the shared `ToolContext`. Checked on 2026-12-10:
- `ctx.extra` is read only by R and X actions (`write_file`, `present_result`, `sql_execute`,
  and a helper of theirs);
- `approved_impact` is set only around a gated (X) call.

| Tool | Why it is safe | Caveat for the Phase 2 implementation |
|---|---|---|
| `load_skill` | Reads the agent's attached skills from `ctx.skills` | None |
| `read_document` | Reads workspace files | Large files are parsed in memory, so cap concurrent parses |
| `kv_get` | A read | It must not share a turn with `kv_set`. The rule ensures this, because `kv_set` is X |
| `sql_query` | Runs in a read-only transaction (`default_transaction_read_only = on`) | Each call takes a connection from the target's pool, so cap per connection at its pool size |
| `fetch_url` | A GET, with SSRF checks on every hop | Per-host politeness: cap concurrent fetches to one host |
| `web_search` | A paid read | Cost: check the spend limit for the whole turn before starting, so parallel calls cannot overshoot a cap together |
| `github_read_file` | A read | GitHub penalises concurrent requests with secondary rate limits, so cap per connection at 2 |
| `jira_search_issues` | A read | Rate limits per site, so cap per connection at 2 |

### 6.2 Must stay sequential (R and X): 13 tools, plus every unrated tool

| Group | Tools | Why |
|---|---|---|
| **R** (run state) | `query_files`, `write_file`, `present_result`, `invoke_agent` | Each reads or writes something a later call in the turn may use: a saved view, the run's earlier steps (figures checks), a deliverable, a child run. Their order is part of the result. |
| **X** (external writes) | `kv_set`, `s3_upload_file`, `send_email`, `http_request`, `jira_create_issue`, `github_create_issue`, `post_message`, `post_teams_message`, `sql_execute` | Each changes another system. It runs alone, in the model's order, under the action log. An approval or an outcome check can pause the run between two of them, which a parallel batch cannot do cleanly. |
| **Unrated** | MCP tools | Unknown effects, so they are treated as X until an admin rates them. |

**Later candidates** (not proposed now):
- `http_request` with GET, HEAD or OPTIONS could become P once the method is known before the
  call is scheduled.
- `query_files` without `save_as` changes nothing and could become P. It is R today because
  the class is per tool, not per call.

### 6.3 Evidence: how often parallelism would apply

Source: the 81 Phase 0 recordings in `backend/phase0/results/cassettes` (real Gemini runs of
the three lighthouse agents, both runtimes).

| Turns | Count | Share |
|---|---|---|
| Turns with at least one tool call | 1,090 | 100% |
| Turns with more than one call | 84 | 7.7% |
| All P, so they could run in parallel | 42 (89 calls) | **3.9%** |
| Mixed P and X (`sql_query` with `sql_execute`) | 21 | 1.9% |
| R only (two `write_file` calls) | 21 | 1.9% |

- **What the parallel turns contain:**
  - 37 are `load_skill` with `read_document`, at the start of a run;
  - 5 also add `sql_query`.
- **The gain is about one tool latency per run.** That is small against model latency. The
  mixed turns show why the rule must look at the whole turn: running `sql_query` beside
  `sql_execute` would make the read's result depend on timing.

**Recommendation:**
- Keep sequential execution as the only mode through Phase 1b.
- In Phase 2, implement the rule behind a setting, default off. Turn it on only after the
  equivalence run passes with it on.

### 6.4 Conditions for implementing the rule (Phase 2)

1. **Results in the model's order.**
   - Tool results go back to the model in call order, not completion order.
   - Steps are written in call order, after the batch completes. The run page, snapshots and
     the evals gate then see the same sequence as today.
   - The model's next request is unchanged, so cassettes recorded sequentially still replay.
2. **Per-call failures.** A failing call does not cancel its siblings. The repeated-failure
   counter (`same_failures`) is computed in call order after the batch.
3. **Limits.**
   - A per-turn cap (proposed: 4);
   - the per-connection caps in §6.1;
   - spend and token limits checked for the whole batch before it starts.
4. **Tests.**
   - A P tool must not write `ToolContext`: a test, by inspecting each P action's writes or by
     running it against a frozen context.
   - `may_run_together` is the only place the decision is made, for both runtimes.
5. **Evals.** The equivalence run with the setting on must match the run with it off.
