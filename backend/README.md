# Agent Studio backend (Python)

The API and agent runtime of the target architecture (`architecture.md`, section 4):
**FastAPI** (async) · **SQLAlchemy 2 + asyncpg** · **Alembic** · **LangGraph** · **Langfuse** · **PostgreSQL**.

Status: **early**. It serves health, **sign-in / sign-out and `/api/me`** (compatible
with the Next.js app's session cookie), and a developer-only LangGraph smoke endpoint.
Features move here from the Next.js app one route at a time.

## Layout

```
backend/
├─ app/
│  ├─ main.py               create_app(): settings, logging, DB engine, tracing, routers
│  ├─ core/config.py        settings from the environment (refuses to start without required values)
│  ├─ core/logging.py       structlog (JSON outside local) + request id on every request
│  ├─ db/session.py         async engine and per-request session
│  ├─ api/                  one router per domain, mounted under /api (thin: parse, call, respond)
│  │  ├─ deps.py            current_user: who is signed in (port of getUser in src/lib/auth.ts)
│  │  ├─ auth.py            POST /api/auth/login, /api/auth/logout, GET /api/me (+ POST /api/auth, the Next.js shape)
│  │  ├─ health.py          GET /api/health  {ok, db, build}
│  │  └─ dev.py             POST /api/dev/graph-smoke (local/test only)
│  ├─ security/             session cookie (same JWT as Next.js), bcrypt passwords, login lock-out
│  ├─ repositories/         SQL per domain; identity.py (users, memberships, audit)
│  ├─ schemas/              request/response models; identity.py (Me, Permission)
│  ├─ runtime/graphs/       LangGraph graphs (smoke.py proves the wiring; the run engine comes later)
│  └─ observability/        Langfuse tracing (off unless keys are set; never blocks a run)
├─ migrations/              Alembic. 0001_baseline = today's schema (sql/0001_baseline.sql)
├─ tests/                   pytest (async). Database tests run when TEST_DATABASE_URL is set
├─ pyproject.toml, uv.lock  dependencies, pinned by uv
└─ .env.example             copy to .env
```

Planned as features move across: `domain/` (business rules), `tools/`,
`integrations/`, `llm/` (model gateway), and `worker.py` (the run engine).

## Run locally

Needs Python 3.12 and [uv](https://docs.astral.sh/uv/), and a PostgreSQL database
(`docker compose up -d` at the repo root, or your own Postgres).

```bash
cd backend
uv sync                                   # create .venv from uv.lock
cp .env.example .env                      # then edit the URLs and AUTH_SECRET
uv run uvicorn app.main:create_app --factory --reload --port 8010
```

`DATABASE_URL` is the Next.js app's database, which already has its tables. For the
tests, build the separate, empty test database once (and after each new migration):

```bash
DATABASE_URL="<your TEST_DATABASE_URL>" uv run alembic upgrade head
```

Then open http://localhost:8010/api/health and the API docs at http://localhost:8010/api/docs.

**Never run `alembic upgrade` against a database the Next.js app already set up.**
Mark it as at the baseline instead: `uv run alembic stamp 0001`.

### Schema changes in production

Deploys run `python -m app.db.migrate` (a Cloud Run job, `deploy/4-deploy-stack.sh`),
which does the right thing for each kind of database:

| Database | What it does |
|---|---|
| Already managed by Alembic | `alembic upgrade head` |
| Empty | `alembic upgrade head` (builds the baseline) |
| Built by the Next.js app (no version table) | checks every baseline table and column is there, then `alembic stamp 0001` and `upgrade head`. The baseline SQL itself is never run on it (it carries one-time backfills that are on hold). Anything missing stops the job with the list, changing nothing |

`python -m app.db.migrate --check` says what it would do and changes nothing (it runs
in a read-only transaction), so it is safe against any database. Only one migration
runs at a time (an advisory lock).

From the first stamp on, **schema changes are Alembic migrations only**; `db/schema.sql`
(the Next.js app's) is frozen. While the Next.js service still runs, keep them additive
(new tables, new nullable columns), since it does not know about them. After a migration
that changes tables or columns, rebuild the test database and refresh the baseline
check's snapshot: `DATABASE_URL="<TEST_DATABASE_URL>" uv run python -m app.db.migrate --snapshot`
(a test fails until it matches).

## Sign-in and the Next.js app

The session cookie is the Next.js app's own (`as_session`, an HS256 JWT with the
user id, 7 days), signed with the same `AUTH_SECRET`; passwords are the same bcrypt
hashes. Point `DATABASE_URL` at the Next.js app's database and use the same
`AUTH_SECRET`: signing in to either app signs you in to both. Registration and
invitations still happen in the Next.js app.

`tests/test_compat_with_nextjs.py` checks a token and hashes made by the Next.js
app's own libraries (`tests/fixtures/make_node_auth.mjs`).

Some requests are still answered by the Next.js app, at `LEGACY_APP_URL`
(default http://localhost:3000). Deciding an approval is one: it carries out the
approved action and resumes the run, and the run engine has not moved yet, so
`POST /api/approvals/{id}` hands the decision to the Next.js route with the
person's own session and passes its answer back. In production `LEGACY_APP_URL`
must be reachable from this service.

## Encryption keys

Connection secrets are sealed with AES-256-GCM. With `ENCRYPTION_KEYS` empty the key is derived
from `AUTH_SECRET`, which is what the Next.js app does. With it set, they are sealed with a key of
their own, so sessions and stored secrets no longer depend on the same value. **The Next.js app
cannot read secrets sealed that way: set it only where that app no longer uses the database.**

To start using a key, or to replace one:

1. `python -m app.security.rotate --new-key` prints a new `id:key`. Keep it in the secret manager.
2. Add it **after** the key in use and deploy: `ENCRYPTION_KEYS=k1:...,k2:...`. Every instance can
   now read it and none writes with it yet. The very first key goes after the word
   `auth-secret`, which stands for the key derived from `AUTH_SECRET`:
   `ENCRYPTION_KEYS=auth-secret,k1:...`.
3. Put it **first** and deploy: `ENCRYPTION_KEYS=k2:...,k1:...`. New secrets use it.
4. `python -m app.security.rotate` shows how many secrets each key still seals, and changes
   nothing. Add `--apply` to move them. It can run while people work, and be stopped and repeated.
5. When it ends with "Everything is on the current key" (exit code 0), remove the old key.

To go back to the Next.js format, put `auth-secret` first again and run the same command.

A key removed too early is reported when the API starts (`encryption_keys.missing`) and the
secrets it sealed can be opened again as soon as it is put back. Database backups still hold
secrets sealed with older keys: keep a retired key for as long as you keep backups made with it.

The keys a team's outside agents are called with are sealed the same way, inside the agent
(`app/security/worker_keys.py`), and moved by the same command. Each opens only for its workspace
and the address it was entered for, and is left out of shared and exported agents. Keys saved
before this are plain text and still work, but are shown to nobody. The command lists them as
`not encrypted`; `--apply` seals them, and removes them from finished runs, offers and
evaluations, which have no more use for them. It also names each key that went to another
workspace with an offered agent before this (`REPLACE THIS KEY`): only a new key at the outside
agent takes that back. A key written into the address itself (`https://user:password@...`,
`?api_key=...`) cannot be sealed there: it is shown to nobody and leaves with nothing, and no agent
can be saved with a new one. Adding the outside agent again with an access token replaces it; the
command names the ones there are (`MOVE THIS KEY`). What an outside agent answers is kept without
the key it was called with. The Next.js app cannot call an outside agent whose key is sealed.

`AUTH_SECRET` can be replaced once no secret is sealed with it (step 4 lists it as `auth-secret`).
That signs everyone out.

## Masking personal data

A workspace's admins choose what is masked in **every** run (`app/security/masking.py`): card
numbers, passwords and keys, national ID numbers, phone numbers, email addresses. No agent can
switch it off; an agent's own masking comes on top. A new workspace starts with the first three
on. One made before this masks nothing for everybody until an admin decides, so its agents carry
on as they were.

Masked: what a run is asked, what the model is told, the answer, and the steps people read. Not
masked: an action held for approval (it is carried out exactly as shown), uploaded files, tables
and files a run builds straight from a database, and an ADK run's raw events in the database.

## Text from outside (prompt injection)

What an agent reads (pages, files, databases, APIs, outside agents) is treated as data, on both
runtimes (`app/security/untrusted.py`):

- It reaches the model marked as data it must not obey. `MARK_UNTRUSTED_OUTPUT=false` switches
  that off for new runs; evaluations recorded with it on or off are out of date after a change.
- Wording that reads like instructions to an AI is noted on the step, put in the run's review and
  shown to whoever approves the run's next action. It is a hint: a clever attack can be worded
  around it, which is why medium and high risk actions always wait for a person.
- After such text, the run opens only web addresses it was given, so it cannot carry data out in
  one it makes up. A workspace's admins can switch this off (`urlsAfterWarning`).

A read-only query may not call functions that act outside it (`app/tools/sql_safety.py`). Give
agents a database user that may only read: that is the protection that holds.

A **live evaluation** simulates every action that changes something outside. Its reads are real,
so it opens only web addresses it was given, and calls no database function that may have effects.

## MCP servers

`app/integrations/mcp.py` is the client and `oauth.py` the sign-in; `app/tools/mcp_tools.py` makes
approved tools ordinary tools, so both runtimes use them alike. Streamable HTTP servers only: no
local commands (stdio), no older HTTP+SSE servers.

- `MCP_ENABLED=false` switches all of it off: no server is contacted, and a run whose agent uses
  one ends at once and says so.
- `MCP_ALLOWED_HOSTS=mcp.example.com,*.example.com` limits which servers can be used. Empty: any
  on the public internet that an owner or admin adds.
- `MCP_ALLOW_PRIVATE_URLS=true` allows private addresses and plain http, for a developer's machine.
- Signing in needs `APP_URL`: the server sends people back to `APP_URL/api/oauth/callback`.

Access tokens are encrypted with the connection keys, belong to one person, and are never shown
to the agent. What a server says about its tools, and what they return, is text from outside.

## Outside agents (A2A)

An agent that runs somewhere else is a connection of the kind "Outside agent (A2A)".
`app/integrations/a2a.py` reads its Agent Card and gives it tasks (A2A 1.0 and 0.3, JSON-RPC).
Its card is one tool that an admin approves, with everything said above about an MCP server's
tools: a changed card waits for approval again, and each task goes through gates and the action
log. A credential goes only to the site an admin entered, whatever the card says.

- `A2A_ENABLED`, `A2A_ALLOWED_HOSTS` and `A2A_ALLOW_PRIVATE_URLS` work as the three for MCP do.
- Both runtimes can use one as a tool. Only teams on ADK can have one as a member; teams on
  classic keep the addresses typed into them.
- Not supported: gRPC and HTTP+JSON, streaming, push notifications, files, OAuth.

**Agents that start other agents**, on either runtime: `DELEGATION_MAX_RUNS` (25) and
`DELEGATION_MAX_USD` (10) bound everything one run may set going, at any depth. 0 is no limit.
Both are checked before each start, so agents already at work side by side can go a little over.

## Company sign-in and the directory

A workspace's owner connects its identity provider (OpenID Connect) and directory (SCIM 2.0) under
**Company sign-in**. Nothing changes for anyone until they do. The code: `app/api/sso.py`,
`app/api/scim.py`, `app/api/identity.py`.

- Sign-ins are kept in `auth_sessions`, so ending one works at once, for every copy of the
  cookie. People see and end theirs under **Your sign-ins**.
- Signing in through a workspace's provider opens that workspace only. An address that already
  has an account elsewhere has to show its password once before it is connected.
- **Require it** closes the workspace to password sessions, except its owner's, so a provider
  that stops working locks nobody out for good.
- The directory adds, changes and switches off people at `/api/scim/v2` with a token from that
  page. Switching someone off ends their access here, their sign-ins to MCP servers and their
  API keys. It cannot end the owner's access.
- `SSO_ENABLED=false` turns sign-in through providers off. `SSO_ALLOW_PRIVATE_URLS=true` allows
  a provider on this machine.

To try it, `python -m tests.oidc_stub` is a provider at `http://localhost:9100/acme` (client ID
`studio`, secret `trial-secret`) that signs in whoever you type.

## Platform administrators

At `/platform` they see every workspace, its people and what it spends; suspend and reopen
workspaces; set spending limits; and decide who may sign up and which models, MCP servers and
outside agents may be used. The role is separate from any workspace. Make the first one on the
server:

    python -m app.platform_admin grant someone@example.com

- They need a password session, and type the password again to open the pages for 30 minutes.
- What is in a workspace stays closed to them. To read runs they ask its owner, who agrees for
  an hour, a day or a week. Each run read is in both audit trails.
- Everything they do is in `platform_audit_events`, and in the workspace's own trail when it is
  about one.
- The Next.js app knows none of this: a suspended workspace, an ended session or a required
  company sign-in still opens there. Do not run it beside this app where these must hold.

## Workspaces kept apart (row-level audit)

Every query names its workspace itself. `app/db/tenancy.py` says the same a second time, in one
place: which rows of each table are a workspace's, and which workspace a request or a run works
for. `app/db/rls_audit.py` compares the two. It reports; it enforces nothing, and changes no
answer.

- **The statements**: `RLS_AUDIT=1 uv run pytest -q -m "not evals"` (CI's `workspaces` job), or
  `RLS_AUDIT=true` on staging. Each statement made for a workspace also runs, undone, against that
  workspace's rows alone. A difference fails the test, or is logged as `tenancy.violation`. Every
  statement runs twice, so it is refused in production.
- **The data**: `uv run python -m app.db.rls_audit`, read only, on any database. Every table must
  have a rule, and no row may refer to another workspace's. Prints counts and ids, never contents;
  exit code 1 when it finds something.

A new table needs a line in `ROWS` (or in `SHARED`, with the reason). Work that reaches another
workspace on purpose (offering an agent, answering an invitation, starting a workspace) says so
where it does it: `with cross_workspace("why"):`. Work for no one workspace (signing in, the
scheduler, recovery) is not checked, but each run it drives is, against that run's workspace.

## Checks (what CI runs)

```bash
uv run ruff check app tests migrations    # lint
uv run ruff format --check app tests migrations
uv run mypy app                           # types
uv run pytest -q                          # tests (add TEST_DATABASE_URL=... for the database ones)
```

## ADK and the packages held for it

`google-adk` is pinned exactly in `pyproject.toml`. Three packages are held back for it, as
explicit `constraint-dependencies` under `[tool.uv]`, each with its reason. As locked
(ADR-001 amendment):

| Package | Held at | Was | Constrained by |
|---|---|---|---|
| websockets | 15.0.1 (`<16`) | 17.4 | ADK `>=15.0.1,<16` |
| tenacity | 9.1.4 (`<9.2.0`) | 9.2.1 | google-genai `<9.2.0` |
| opentelemetry-api, -sdk (with -proto, -exporter-otlp-proto-common, -exporter-otlp-proto-http) | 1.45.2 (`<=1.45.2`) | 1.45.3 | ADK `<=1.45.2` |
| opentelemetry-semantic-conventions, -exporter-http-transport, -exporter-otlp-common | 0.66b2 | 0.66b3 | follow the above |

**Rules:**
- Only `app/adk/` imports `google.adk` or `google.genai`. Ruff's banned-api rule (TID251)
  enforces it.
- Classic runs never load ADK.
- ADK runs only where `ADK_RUNTIME_ENABLED` is on. It is off by default, and is the kill
  switch: agents on ADK then run on Classic. Moving agents to ADK and back:
  `app/adk/README.md`.
- **Not allowed without the Tech Architect's approval:**
  - `override-dependencies` to lift ADK's caps;
  - extras or forked resolutions;
  - a separate ADK service.

### Upgrading ADK

1. **On a branch,** bump the pin, then run `uv lock --upgrade-package google-adk`. Never
   combine it with a blanket `uv lock --upgrade`.
2. **Review the lock diff** package by package, and list every version change in the pull
   request.
3. **If ADK lifted a cap,** remove that hold in its own commit and update the table above.
4. **Run:**
   - the checks above;
   - `tests/test_dependency_holds.py`;
   - `tests/test_adk_*.py`;
   - the dependency audit.
5. **Strict replay** of every recorded cassette on both runtimes (the `evals` CI job).
6. **A live equivalence sample** (k = 1, Agent A) when the budget allows. It is required
   before the upgrade reaches an environment where people run ADK agents.

Routine upgrades of other packages (`uv lock --upgrade`) carry on as usual. The holds stop
them lifting the held packages, and `test_dependency_holds.py` fails if anything drifts.

## Operations: health, alerts and traces

**Operations** in the app (and **Health** on an agent) shows, for 7, 30 or 90 days: runs, success
rate, spend, working time, approvals, which actions fail or are slow, and what needs attention.
It is worked out from the runs themselves, so nothing has to be switched on. Tests, dry runs and
evaluations are left out. The code: `app/repositories/operations.py`.

- **Success rate** is the runs that completed with nothing for a person to review, out of those
  that completed or failed. **Working time** leaves out the time a run waited for a person.
- **What needs attention**: an action that may or may not have happened; a run that stopped
  making progress; a schedule that could not start; an agent that keeps failing; approvals that
  waited too long; spending far above an agent's usual. The owner and admins set the limits, and
  can say they know about something.
- **Alerts**: with `ALERTS_ENABLED=true` the app looks every `ALERTS_INTERVAL_SECONDS` (300) and
  tells the owner and admins once about each new thing, through the workspace's own email and
  Slack. Off by default. Several instances may have it on.
- **Platform administrators** see counts across all workspaces at `/platform/health`, never
  whose.

**Traces** (OpenTelemetry), off by default. `OTEL_EXPORTER=console`, `file` (JSON lines under the
storage folder) or `otlp` with `OTEL_ENDPOINT` (any collector's OTLP/HTTP address, path included)
and `OTEL_HEADERS`. Each run is one trace, on either runtime:

    run
      invoke_agent            each stretch of work, from a start or an answer to the next stop
        chat <model>          each model call, with its tokens
        execute_tool <tool>   each action
      wait_for_person         each approval, from asked to answered

- The trace id comes from the run's, so a run carried on elsewhere stays in one trace. The run
  page shows it to the owner and admins.
- **No content, ever**: only the attributes in `ALLOWED` (`app/observability/otel.py`) leave, all
  ids, names, counts and times. A new one has to be added there.
- ADK makes spans of its own that hold whole prompts by default. `app/adk/__init__.py` turns that
  off, so that Langfuse does not send them out either.
- `OTEL_SAMPLE_RATIO` (1.0) traces a share of the runs, each whole or not at all. A collector
  that is down never slows or fails a run; what it missed is lost.

## Langfuse

Create a project at https://cloud.langfuse.com (free tier), put its keys in `.env`,
restart, then `POST /api/dev/graph-smoke`: the response carries a `trace_id` and,
once the project has been looked up, a `trace_url`. Tracing is best effort: when
Langfuse is unreachable, runs still succeed.
