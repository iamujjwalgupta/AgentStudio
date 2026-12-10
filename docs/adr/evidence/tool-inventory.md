# Tool inventory: risk, idempotency and concurrency classes

Date: 2026-12-10. Readiness item R3. Status: **proposed, for Tech Architect review**.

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

Each tool's entry in the registry should carry the classes, beside its risk:
- `effect: none | internal | external`;
- `idempotency: natural | keyed | lookup | lookup_internal | none`;
- `concurrency: P | R | X`;
- `verify_hint`.

Proposed shape: extend `catalog.Tool`, or add a sibling table checked by a test, so that a tool
cannot be registered without the classes. This is Phase 1b item 2's first step. Phase 1a only
records the inventory (this document) and adds the test that fails if a registered tool has no
entry here. That test is part of Phase 1a's test strategy.
