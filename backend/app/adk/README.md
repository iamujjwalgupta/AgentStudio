# ADK runtime (Phase 0 spike)

Agents whose published spec says `"runtime": "adk"` run on Google's Agent Development Kit
behind the platform's model, tool and record layers. Design: `docs/adr/ADR-002-adk-integration-boundary.md`.
Plan and criteria: `docs/adr/phase-0-plan.md`. Spike code, not production code.

## The spike environment

`google-adk` is **not** in `pyproject.toml` or `uv.lock`. Locking it there downgrades packages
the app uses (websockets 17.4 → 15.0.1, used by uvicorn; opentelemetry 1.45.3 → 1.45.2;
tenacity 9.2.1 → 9.1.4), which would change every developer's environment. The spike runs
from its own virtualenv, outside the repository, built from the app's locked versions plus ADK:

```bash
cd backend
uv export --frozen --no-hashes --all-groups --no-emit-project \
  | grep -vE "^(websockets|opentelemetry-[a-z-]+|tenacity)==" > /tmp/spike-req.txt
uv venv ../../.venv-adk --python 3.12
uv pip install --python ../../.venv-adk/Scripts/python.exe -r /tmp/spike-req.txt "google-adk==2.15.1"
```

`google-adk` 2.15.1 (released 2026-11-25) is the newest release at least two weeks old on
2026-12-09, as the plan asks. It brings google-genai 2.34.0.

## Running ADK runs

Serve the API from the spike environment against the **test** database, then start runs as
usual (the ADK twin of agent A: `phase0.run_case --runtime adk`):

```bash
DATABASE_URL=<TEST_DATABASE_URL> ../../.venv-adk/Scripts/python.exe -m uvicorn app.main:create_app --factory --port 8011
uv run python -m phase0.run_case --case A01 --runtime adk
../../.venv-adk/Scripts/python.exe -m phase0.adk_check <run id>   # G2/G3 checks
```

The app's own environment never imports this package unless a run asks for ADK.
