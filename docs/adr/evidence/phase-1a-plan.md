# Phase 1a implementation plan: the safety net

Date: 2026-12-10. Status: **implementation-ready, not started.** Decision of 2026-12-10:
start Phase 1a; Claude validation and the full equivalence run remain gates.

**Inputs:**
- [phase-1-readiness.md](phase-1-readiness.md);
- [phase-0-closeout.md](phase-0-closeout.md) §6;
- [spike-code-triage.md](spike-code-triage.md);
- [tool-inventory.md](tool-inventory.md);
- [governance-location.md](governance-location.md);
- ADR-001, ADR-003 and ADR-004 amendments.

---

## 1. Goal, scope and boundaries

**Goal:** put ADK into the app's dependencies safely, and give CI the checks every later phase
relies on:
- a green baseline;
- recorded replays on both runtimes;
- a strict cross-runtime equivalence job;
- zero-cost replay metering;
- the migrations the replays need.

**In scope:**

| Workstream | |
|---|---|
| WS0 | CI baseline green |
| WS1 | ADK dependency integration |
| WS2 | Package-lock strategy |
| WS3 | Runtime switch, off by default |
| WS4 | Migrations |
| WS5 | Record/replay hardening and zero-cost metering |
| WS6 | Evals core and CI replay jobs |
| WS7 | Tool classes as data |

**Out of scope** (Phase 1b or later, or excluded by the decision):
- the ADR-005 interface, queue and worker;
- the shared action log and the per-tool code changes;
- outcome checks and their screen;
- `approvals.kind`;
- governance extraction from `advance`;
- adapter hardening or rewrites;
- any gated-agent work;
- **any user-facing ADK run;**
- any production deploy of ADK behaviour. Section 6 says what a deploy of 1a would and would
  not change.

**Hard gates kept** before any agent is switched to ADK for users. None is touched by 1a:

| Gate | Readiness item |
|---|---|
| Claude validation (C3) | R5 |
| Full equivalence run (C4) | R6 |
| Tech Architect sign-off (C6) | R1 |
| Action log complete (C2, and for all side-effecting tools, [tool-inventory.md](tool-inventory.md) §3) | R10 |

**Ground rules carried over:**
- Branch `agent_studio_og_latest_code_v2`; one commit per logical step; no push unless asked.
- Real database `agent_studio`: read-only. Alembic runs only on test databases and CI.
- LF line endings. No `next build` here. The user's dev servers are left alone.

---

## 2. Workstreams

Effort is in engineer-days, for one engineer who knows the codebase.

### WS0. CI baseline green (0.5–1 day). First, and blocks everything else.

Measured on 2026-12-10: the branch would fail its own CI today.

| Check | Failure | Fix |
|---|---|---|
| `ruff check` | E501 at `tests/test_approvals.py:258` (from commit `2f5c5dc`) | Wrap the line. |
| `ruff format --check` | The same file | `ruff format` on it. |
| `mypy app` | 3 errors at `app/llm/transport.py:191–200` (`Any \| object`) | Type the cassette dictionary. |
| `pytest` | Known local failures: `test_connections` (editing; audit order) and `test_skill_feedback` (attaches). `test_migrate` fails locally only because of the spike tables. In CI's fresh database it should pass. | Reproduce the two in a fresh database. Fix them, or quarantine them with an owner and a dated issue. No silent skips. |

**Done when:** a CI run on the branch is green on all four jobs.

### WS1. ADK dependency integration (1.5–2 days)

**Steps:**
1. `pyproject.toml`: add `"google-adk==2.15.1"` (an exact pin; ADR-001 amendment) to
   `dependencies`.
2. Add the held versions as explicit, commented constraints (decision 4):
   ```toml
   [tool.uv]
   package = false
   # Held back for google-adk 2.15.1 (ADR-001 amendment, phase-0-closeout.md §4).
   # Remove each line only when ADK's own caps allow the newer version AND the upgrade
   # procedure (WS2) has passed.
   constraint-dependencies = [
       "websockets<16",                  # ADK: >=15.0.1,<16    (lock: 17.4 -> 15.0.1)
       "tenacity<9.2.0",                 # google-genai: <9.2.0 (lock: 9.2.1 -> 9.1.4)
       "opentelemetry-api<=1.45.2",      # ADK: <=1.45.2        (lock: 1.45.3 -> 1.45.2)
       "opentelemetry-sdk<=1.45.2",
   ]
   ```
3. `uv lock`, then check the diff against the expected change, which was proved in a scratch
   environment on 2026-12-10. Any other movement is investigated before the commit.
   - **15 added:** aiosqlite, attrs, authlib, google-adk, google-auth, google-genai, graphviz,
     joserfc, jsonschema, jsonschema-specifications, pyasn1, pyasn1-modules, referencing,
     rpds-py, watchdog.
   - **10 changed:**
     - websockets → 15.0.1, tenacity → 9.1.4;
     - opentelemetry-api, -sdk, -proto, -exporter-otlp-proto-common and
       -exporter-otlp-proto-http → 1.45.2;
     - semantic-conventions, exporter-http-transport and exporter-otlp-common → 0.66b2.
4. **Import boundary:** ban `google.adk` and `google.genai` outside `app/adk/`, with ruff's
   `flake8-tidy-imports.banned-api` (TID251) and a per-file exemption for `app/adk/**` and its
   tests. The lazy import in `orchestrator.py` stays, so classic runs and API start-up never
   load ADK.
5. **Tests:** remove `pytest.importorskip("google.adk")` from `tests/test_adk_spike.py`, so
   the 11 ADK tests run in CI and a missing ADK fails the run. Add `tests/test_dependency_holds.py`:
   - it asserts the installed websockets, tenacity and opentelemetry versions are within the
     documented holds and that `google-adk` is exactly 2.15.1;
   - when it fails, the message points to WS2's procedure.
6. **Typing:** measured on 2026-12-10, `mypy app` against ADK's real types (not `Any`)
   reports **no errors in `app/adk/`**. The only errors are WS0's three. No extra work is
   expected; a regression appears in CI.
7. **Security check of the held versions (R8):**
   - run `pip-audit` (or OSV) on `uv export --frozen`;
   - record the result in `phase-1-readiness.md`;
   - add a weekly scheduled CI job that runs the same audit and fails on any advisory against
     a held package.
8. **Image:**
   - the `stack-image` job builds and starts the image as today;
   - record the image size before and after in the PR;
   - check the start-up smoke test still answers without importing ADK.
9. Rewrite `app/adk/README.md` and `__init__.py`, which still describe the spike venv. The
   `.venv-adk` spike venv is no longer needed and can be deleted after WS1 merges.

**Done when:**
- CI is green with ADK in the lock;
- the 11 ADK tests and the hold test run;
- the audit is clean, or each finding has a recorded decision;
- the image builds and starts.

### WS2. Package-lock strategy (0.5 day, mostly policy and documentation)

**One lock.** `backend/uv.lock` covers the app with ADK:
- one environment, one image;
- CI and Docker already install with `uv sync --locked`.

**What is not allowed without Tech Architect approval:**
- `override-dependencies` (Option B, the named fallback);
- extras or forks (Option C);
- a separate ADK service (Option D).

**Upgrade procedure** (ADR-001 amendment). It is written into `backend/README.md` and linked
from the constraint comment:
1. On a branch, bump the `google-adk` pin, then run `uv lock --upgrade-package google-adk`.
   No blanket `uv lock --upgrade` in the same change.
2. Review the lock diff, package by package. The PR must list every version change.
3. Full suite, the hold test (update the documented holds if ADK moved its caps) and the
   audit.
4. Strict replay of every recorded cassette on **both** runtimes (WS6 jobs).
5. A live equivalence sample (k = 1, Agent A) when the budget allows. Mandatory before any
   upgrade reaches an environment where users run ADK agents.

**Routine app upgrades** (`uv lock --upgrade` for other packages) keep running as today. The
constraints stop them silently lifting the held packages, and the hold test fails loudly if
anything moves.

**Dropping a hold:** when ADK lifts a cap, remove that constraint line in its own PR, through
the same procedure.

### WS3. Runtime switch: ADK off by default (0.5 day). Lands with or before WS1.

**Why:**
- Today any builder can save `"runtime": "adk"` in a draft (the draft save route keeps
  arbitrary spec keys, `app/api/agent_edit.py:200`) and publish it. Without ADK installed,
  such a run fails on import.
- **Once WS1 installs ADK everywhere, the run would really execute on ADK.** That would be an
  unplanned user-facing rollout.

**Change:**
1. A setting `ADK_RUNTIME_ENABLED`, default **off**. Only the test workspace's environments
   and CI set it.
2. With it off:
   - `advance` and `resume_after_approvals` refuse to dispatch an `adk` run. The run fails
     with "This agent is set to run on ADK, which is not enabled here." and an audit entry;
   - publishing a spec whose `runtime` is anything but absent or `classic` is refused, with a
     clear error.
3. With it on: the behaviour is unchanged.
4. **Tests:** the switch off refuses both dispatch points and the publish; the switch on runs
   as today.

**Rollback value:** this is also the kill switch for every later phase. Turning it off stops
new ADK dispatch without a deploy of code.

### WS4. Migrations (1–1.5 days)

**Approach for all of Phase 1:**
- **Alembic only**, numbered after `0004_document_run`. No table is created by scripts outside
  Alembic any more (the spike's `setup_lighthouse` DDL is retired at teardown).
- **Expand-only in Phase 1:** new tables, new nullable columns, or columns with a constant
  default. No renames, no drops, and no type or constraint tightening on existing columns.
  As a result:
  - an older app version runs against the newer schema, so the app can roll back without a
    database rollback;
  - on Postgres 16 a constant-default column is a catalogue change, not a table rewrite.
- **Every migration has a real `downgrade()`.** CI applies `upgrade head`, then
  `downgrade -1`, then `upgrade head`, on the empty database. The `test_migrate` snapshot is
  updated in the same commit.
- **Where migrations run:**
  - CI's fresh Postgres;
  - the test databases (`agent_studio_v2`; ap_demo_test has no Alembic schema);
  - production only through the deploy procedure, when a deploy is separately approved.
  - **Never `agent_studio` from a developer machine.**

**Phase 1a migrations:**

| Migration | Change | Why in 1a |
|---|---|---|
| `0005_usage_replayed` | `usage_events.replayed boolean not null default false`, plus a partial index `where replayed` | Zero-cost replay metering (decision 3). Limits also count **tokens**, not only dollars (`repositories/usage.py`, `used_since`, `share_of`), so a zero cost alone would still let replays use up token limits. Replayed rows must be identifiable and excluded. |
| `0006_adk_sessions` | `adk_sessions` and `adk_events`, the same columns as the spike: `adk_sessions(id text pk, app_name, user_id, state jsonb, created_at, updated_at)` and `adk_events(session_id fk cascade, seq int, event jsonb, created_at, pk(session_id, seq))`, plus an index on `adk_sessions(app_name, user_id)` | The cross-runtime replay job (WS6) runs ADK, and ADK runs store their session there. The tables are inert in any environment where WS3's switch is off. |

**Deferred to Phase 1b** (listed so the numbering and review are planned):
- `action_log`;
- `approvals.kind`;
- the `awaiting_outcome_check` run status;
- the `documents` and `deliverables` action-key columns;
- the child-run key.

**Adopting the spike tables in `agent_studio_v2`.** The Phase 0 workspace still needs its ADK
sessions: three runs are left waiting for the R9 re-check, and R5 and R6 run on it.
`0006` would fail there with "relation already exists". The one-off procedure (a script in
`phase0/`, test database only):
1. Check that the spike tables' columns equal `0006`'s.
2. Rename `adk_sessions` and `adk_events` to `phase0_adk_sessions` and `phase0_adk_events`.
3. Run `alembic upgrade head`.
4. Copy the rows: `insert … select`.
5. Count-check, then drop the renamed tables.

`action_log` and `spike_effects` stay as spike tables until the Phase 1b migration and
teardown. The adoption is rehearsed first on a copy of the database.

### WS5. Record/replay hardening and zero-cost metering (3–4 days)

Hardens `app/llm/transport.py` per the triage.

1. **Explicit per-run cassette binding** replaces the `next.json` claim, which races when two
   runs start at once, as CI will do:
   - the test harness binds `(run_id → cassette path)` before it starts the run;
   - the binding is passed with the run's start, not taken from a shared file;
   - the cursor file stays, for resume.
2. **`StepOut.replayed = True`** for replayed calls. `record_usage` then writes `cost_usd = 0`
   and `replayed = true` (decision 3).
3. **Exclude replayed rows** from:
   - the limit check (`used_since`);
   - the Usage & limits views (`repositories/usage.py`);
   - the run's cost.

   Tokens stay recorded, so replays remain visible to tests and diagnostics.
4. **Production refusal** stays. Add a test: `MODEL_MODE` other than `live` with `ENV=production`
   refuses to start.
5. `MODEL_SEEN` diagnostics only with `ENV` = test or dev.
6. **Cassette policy** (ADR-004 amendment):
   - test data only, kept in the repository under `backend/evals/cassettes/<suite>/<case>/<runtime>.json`;
   - requests are stored as digest plus canonical form, never in full;
   - size reviewed in the PR;
   - a drift error names the call and the case, and the fix is to record again.
7. **Tests**, added to `test_model_transport.py`:
   - two runs replaying at once;
   - the replayed flag;
   - zero-cost metering;
   - limits not consumed by replays;
   - production refusal.

### WS6. Evals core and CI replay jobs (5–7 days)

1. **Promote the tooling** (triage §3) into `backend/evals/`:
   - `grade.py` (rule grader, with its 2026-12-09 fixes and tests);
   - `replay.py`, `equivalence.py`, the offline API as a fixture;
   - a case runner built from `run_case.py`.

   The eval suites move from `phase0/data/` to `backend/evals/suites/<suite>/`, each with an
   owner (Finance) and a `README` listing its cases.
2. **A seeded test workspace fixture:**
   - a module that creates, in the CI database, an org, a user, the suite's agent specs (classic
     and ADK twins), uploaded files and a **dummy** provider key;
   - replays never call a provider, and production refusal keeps it that way.
3. **CI jobs**, in a new `evals` job in `ci.yml`, after `backend`, with the same Postgres
   service. Both set `ADK_RUNTIME_ENABLED=1` and `MODEL_MODE=replay`.

   | Job | What it runs | Pass |
   |---|---|---|
   | `replay-classic` | Every recorded case of every suite on classic, strict | The grader's verdict matches the recording's; steps and deliverables are identical |
   | `replay-cross` | Each case's classic cassette on ADK and its ADK cassette on classic, strict (ADR-003 amendment) | No drift: the canonical requests are identical; the projected steps are equal |

   Measured in Spike 3, a replay takes seconds per case, so the target is under 10 minutes for
   all suites.
4. **Recordings:**
   - **What exists:** scripted cassettes (free) and a few A01 recordings, which are kept
     outside the repository.
   - **The recordings CI needs:** the 15 A cases × 2 runtimes. They are recorded **during
     R6**: R6's live runs use `MODEL_MODE=record`, so the cassettes come free with the
     equivalence run.
   - **Until R6:**
     - the jobs run on the scripted cassettes plus any A01 recordings re-recorded for about
       $0.04 each;
     - `replay-cross` is **required** from the start, because it costs nothing;
     - the per-suite coverage target (15+ cases) is reached when R6 and R11 are done.
5. **What stays outside CI:** live runs (they cost money and are non-deterministic). Live
   equivalence stays a scheduled, budgeted activity (R6), not a CI job.

### WS7. Tool classes as data (0.5 day)

- Add `app/tools/classes.py`. It holds the inventory from [tool-inventory.md](tool-inventory.md)
  for each tool: effect, idempotency, concurrency and `verify_hint`. It is declarative and not
  yet used by the runtime.
- A test fails when a tool registered in `catalog.TOOLS` has no entry, or when an entry names
  a tool that does not exist.
- Phase 1b's action log reads these classes.

---

## 3. Sequence, owners and estimate

| Order | Workstream | Owner | Effort (days) | Depends on |
|---|---|---|---|---|
| 1 | WS0 CI baseline | Engineer | 0.5–1 | — |
| 2 | WS3 runtime switch | Engineer | 0.5 | WS0 |
| 3 | WS1 ADK dependency, with the R8 audit | Engineer, Security for the audit | 1.5–2 | WS0, WS3 (merged first or together) |
| 4 | WS2 lock strategy (documentation and the hold test, with WS1) | Engineer; Tech Architect reviews | 0.5 | WS1 |
| 5 | WS4 migrations 0005, 0006, and the adoption on `agent_studio_v2` | Engineer | 1–1.5 | WS0 |
| 6 | WS5 record/replay hardening, zero-cost metering | Engineer | 3–4 | WS4 (0005) |
| 7 | WS7 tool classes | Engineer; Tech Architect reviews the classes | 0.5 | WS0 |
| 8 | WS6 evals core and CI jobs | Engineer; Finance for the suites | 5–7 | WS1, WS4 (0006), WS5 |
| | **Total** | | **13–17 engineer-days**, about 3 to 3.5 weeks for one engineer | |

**Commits:**
- one per logical step, in the order above;
- WS3 lands in the same commit series as WS1, and never after it;
- each workstream ends green in CI before the next merges.

**Parallel, not code:**
- R1 (Tech Architect sign-off), R2 (D1–D5), R4 (budget and key), R11 (cases).
- R5 and R6 run when budget and key arrive. R6's recordings feed WS6.

---

## 4. Test strategy

| Layer | What | Where | New in 1a |
|---|---|---|---|
| Static | ruff (with the ADK import ban), ruff format, mypy against real ADK types | `backend` CI job | Import ban; ADK typed for real |
| Unit | The rules, the transport, metering, the grader, the hold test, tool classes completeness, the runtime switch | `pytest` | Transport concurrency, replay flag, zero-cost metering, token limits ignoring replays, production refusal, holds, classes, switch |
| ADK adapter | The 11 spike tests (`to_messages`, notes, projector, sessions) | `pytest`, no longer skipped | Run in CI for the first time |
| Migrations | `upgrade head` from empty; `downgrade -1` and `upgrade head` round trip; schema snapshot | `backend` CI job | Round trip; snapshot updated for 0005 and 0006 |
| Recorded replays | Every suite case on classic, strict, graded | `evals` CI job | New |
| Cross-runtime equivalence | Each cassette on the other runtime, strict | `evals` CI job | New, required |
| Image | Build, start, `/agents`, `/api/me` returns 401; image size noted | `stack-image` CI job | Size recorded |
| Security | Dependency audit | Weekly CI job and on WS1 | New |
| Live (manual, budgeted) | R5 Claude and R6 full equivalence | Phase 0 tooling, test workspace | Not in CI |

**Regression bar** (ADR-003, with the amendments):
- the deterministic layers are **exact**: same steps, same deliverables, same canonical
  requests;
- graded runs must match their recording's verdict;
- any difference fails the job.

**Flaky test policy:**
- a flaky job is fixed or quarantined within two working days, with an owner;
- quarantine never applies to `replay-cross`;
- a quarantined test is listed in the readiness checklist until fixed.

---

## 5. Rollback plan

| What fails | Detected by | Rollback | Data effect |
|---|---|---|---|
| ADK in the lock breaks something (WS1) | CI, the hold test, the image smoke test, the audit | Revert the WS1 commit (`pyproject.toml`, `uv.lock`, the ban). The app returns to websockets 17.4, tenacity 9.2.1, OpenTelemetry 1.45.3. WS3's switch keeps `adk` specs refused. | None. No data depends on the packages. |
| A security advisory against a held version | Weekly audit | Assess. If exploitable in our use (the app has no WebSocket endpoints; websockets only serves uvicorn's protocol support), move to Option B (overrides) with Tech Architect approval, after the strict replay passes. Or revert WS1. | None |
| An ADK run starts where it should not | The audit entry from WS3; runs with `runtime = adk` | Set `ADK_RUNTIME_ENABLED` off (configuration, no deploy). Runs refuse to dispatch. | Started runs keep their records. A paused ADK run cannot resume while the switch is off; it is failed with a clear message. |
| Migration 0005 or 0006 misbehaves | CI round trip; the adoption count check | `alembic downgrade` to `0004` (both are additive, with real downgrades). An app rollback alone is also safe, because the schema is expand-only. | `0005` downgrade drops the replayed marker; real usage rows are unaffected. `0006` downgrade drops ADK sessions: only test-workspace data. |
| The adoption on `agent_studio_v2` fails mid-way | The count check | The renamed `phase0_adk_*` tables are kept until the counts match: rename them back. | None |
| Zero-cost metering wrong (WS5) | Unit tests; the Usage page on the test workspace | Revert WS5. Replays are only possible with `MODEL_MODE=replay`, which production refuses, so production metering is never affected. | None in production |
| CI replay jobs flaky or too slow (WS6) | CI timings | Mark `replay-classic` non-required temporarily, with an owner. `replay-cross` stays required, so the fix is to the cassette or the code. | None |

**Rollback principle:** every 1a change is revertible by itself, in reverse order. The switch
(WS3) and the expand-only schema (WS4) mean no rollback needs a data migration.

---

## 6. If Phase 1a is deployed

1a does not need a production deploy. If one is approved for other reasons, it changes:
- **for users:** nothing. ADK is installed but refused by the switch. The new column and
  tables are unused. Replays cannot run in production;
- **for operations:** websockets, tenacity and OpenTelemetry move to the held versions, and
  the image is larger (measured in WS1).

---

## 7. Exit criteria for Phase 1a

1. CI green on all jobs. The ADK tests, the hold test and the tool-classes test run.
2. `google-adk==2.15.1` in the lock, with the documented holds and the ban on imports outside
   `app/adk/`.
3. The R8 audit recorded; the weekly audit job in place.
4. `ADK_RUNTIME_ENABLED` off by default and tested at both dispatch points and at publish.
5. Migrations 0005 and 0006 applied in CI with round trips. The adoption done on
   `agent_studio_v2`.
6. Zero-cost replay metering in place, and replays excluded from the limits.
7. `replay-classic` and `replay-cross` running in CI and required. The cassette coverage plan
   tied to R6.
8. Tool classes recorded as data, with the completeness test.
9. No user-facing ADK change, and none of Phase 1b started.
