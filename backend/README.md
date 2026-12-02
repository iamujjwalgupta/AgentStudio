# Agent Studio backend (Python)

The API and agent runtime of the target architecture (`architecture.md`, section 4):
**FastAPI** (async) · **SQLAlchemy 2 + asyncpg** · **Alembic** · **LangGraph** · **Langfuse** · **PostgreSQL**.

Status: **skeleton**. It serves `/api/health` and a developer-only LangGraph smoke
endpoint. Features move here from the Next.js app one route at a time.

## Layout

```
backend/
├─ app/
│  ├─ main.py               create_app(): settings, logging, DB engine, tracing, routers
│  ├─ core/config.py        settings from the environment (refuses to start without required values)
│  ├─ core/logging.py       structlog (JSON outside local) + request id on every request
│  ├─ db/session.py         async engine and per-request session
│  ├─ api/                  one router per domain, mounted under /api (thin: parse, call, respond)
│  │  ├─ health.py          GET /api/health  {ok, db, build}
│  │  └─ dev.py             POST /api/dev/graph-smoke (local/test only)
│  ├─ runtime/graphs/       LangGraph graphs (smoke.py proves the wiring; the run engine comes later)
│  └─ observability/        Langfuse tracing (off unless keys are set; never blocks a run)
├─ migrations/              Alembic. 0001_baseline = today's schema (sql/0001_baseline.sql)
├─ tests/                   pytest (async). Database tests run when TEST_DATABASE_URL is set
├─ pyproject.toml, uv.lock  dependencies, pinned by uv
└─ .env.example             copy to .env
```

Planned as features move across: `domain/` (business rules), `repositories/`
(queries, always scoped by org_id), `schemas/` (request/response models), `tools/`,
`integrations/`, `llm/` (model gateway), and `worker.py` (the run engine).

## Run locally

Needs Python 3.12 and [uv](https://docs.astral.sh/uv/), and a PostgreSQL database
(`docker compose up -d` at the repo root, or your own Postgres).

```bash
cd backend
uv sync                                   # create .venv from uv.lock
cp .env.example .env                      # then edit DATABASE_URL and AUTH_SECRET
uv run alembic upgrade head               # create the schema in an EMPTY database
uv run uvicorn app.main:create_app --factory --reload --port 8010
```

Then open http://localhost:8010/api/health and the API docs at http://localhost:8010/api/docs.

**Never run `alembic upgrade` against a database the Next.js app already set up.**
Mark it as at the baseline instead: `uv run alembic stamp 0001`.

## Checks (what CI runs)

```bash
uv run ruff check app tests migrations    # lint
uv run ruff format --check app tests migrations
uv run mypy app                           # types
uv run pytest -q                          # tests (add TEST_DATABASE_URL=... for the database ones)
```

## Langfuse

Create a project at https://cloud.langfuse.com (free tier), put its keys in `.env`,
restart, then `POST /api/dev/graph-smoke`: the response carries a `trace_id` and,
once the project has been looked up, a `trace_url`. Tracing is best effort: when
Langfuse is unreachable, runs still succeed.
