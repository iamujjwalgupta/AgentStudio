# ADK runtime

Agents whose published spec says `"runtime": "adk"` run on Google's Agent Development Kit,
behind the platform's own model, tool and record layers. Design:
`docs/adr/ADR-002-adk-integration-boundary.md` and its amendments.

## Status

This code was **proven in Phase 0 but is not yet production code.** Each file has a verdict in
`docs/adr/evidence/spike-code-triage.md`:
- `sessions.py`, `project.py`, `compile.py` and the conversion in `llm.py` are hardened in
  Phase 2;
- `runtime.py`, `actions.py`, `tools.py` and `state.py` are rewritten against the ADR-005
  interface and the shared action log (Phases 1b and 2).

## Installed, but off

`google-adk` is in the app's lock (Phase 1a), pinned exactly, with three packages held back for
it. The table and the upgrade procedure are in `backend/README.md`.

ADK runs only where **`ADK_RUNTIME_ENABLED`** is on (`app/engine/runtime_choice.py`). It is off
by default. While it is off:
- a run of an ADK version fails with the reason;
- publishing an ADK version is refused.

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
