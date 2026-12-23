# ADK runtime

Agents whose published spec says `"runtime": "adk"` run on Google's Agent Development Kit,
behind the platform's own model, tool and record layers. Design:
`docs/adr/ADR-002-adk-integration-boundary.md` and its amendments.

## Status

The runtime core is production code (workstream A). An ADK run has classic's guarantees:
- **Action log.** Every side-effecting call goes through the shared action layer
  (`app/engine/actions.perform`) under the per-call idempotency classes. ADK runs always log.
- **Recovery.** An ADK run started with `ACTION_LOG_ENABLED` on is `runs.resumable`. The
  recovery worker carries it on from its stored session after a crash, a hand-back or an
  answered outcome check. A call that cannot be repeated waits for an outcome check, or
  fails closed.
- **Lease.** The lease is checked before every model call, every tool call and every event
  saved. A worker that lost the run writes nothing more.
- **Cancel.** Cancel stops the run at its next step boundary.
- **Governance (workstream B).** Classic's own controls, at ADK's hooks, with no rule of ADK's
  own: approval gates and the risk floor, masking, usage and rate limits, metering, the step
  budget, made-up actions (`governance.py` maps each control to where it is enforced).
- **Stopping from outside.** The runner is closed with ADK's private "caller closed early"
  sentinel, so ADK leaves calls under way open, as a crash would. The session store also
  refuses ADK's abort events (`sessions.ABORTED`), so this holds on an ADK without that name.
- **Choosing it.** The builder offers ADK as an agent's runtime where `ADK_RUNTIME_ENABLED` is
  on. Saving a switch to ADK is refused elsewhere; publishing checks it again. Published
  versions keep the runtime they were published with.

- **Teams (workstream G).** Pipelines, agents side by side and a supervisor that chooses
  (`teams.py`). Every teammate is a run of its own, with its own version, tools, gates, limits,
  action log, lease and recovery; its parent is `runs.parent_run_id`. A team waits while a
  teammate waits for a decision, and is carried on when that one ends. The bounds that keep
  agents from handing work round and round are in `app/engine/delegation.py`, for classic too.
- **Agents that run somewhere else (A2A)** are tools an admin approved, alone or in a team
  (`app/integrations/a2a.py`; backend README, "Outside agents").

Not built: offering our own agents to others over A2A.

## Installed, but off

`google-adk` is in the app's lock (Phase 1a), pinned exactly, with three packages held back for
it. The table and the upgrade procedure are in `backend/README.md`.

ADK runs only where **`ADK_RUNTIME_ENABLED`** is on (`app/engine/runtime_choice.py`). It is off
by default. While it is off:
- a run of an ADK version fails with the reason;
- publishing an ADK version is refused;
- the builder does not offer ADK, and a draft cannot be switched to it.

Turning it off is the kill switch. Nothing user-facing runs on ADK until the go-live gates are
met (`docs/adr/evidence/phase-1-readiness.md`).

**Imports:**
- Only this package imports `google.adk` or `google.genai`. Ruff's TID251 rule enforces this.
- The orchestrator imports `app.adk.runtime` lazily, so classic runs never load ADK.

## Running ADK runs (test workspace only)

```bash
cd backend
ADK_RUNTIME_ENABLED=1 DATABASE_URL=<TEST_DATABASE_URL> uv run uvicorn app.main:create_app --factory --port 8011
uv run python -m phase0.run_case --case A01 --runtime adk
```
