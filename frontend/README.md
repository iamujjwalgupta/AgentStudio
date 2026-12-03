# Agent Studio frontend (React)

The single-page app of the target architecture (`architecture.md`, section 4.7):
**React 18** · **Vite** · **TypeScript (strict)** · **React Router** · **TanStack Query** · **Vitest**.

Status: **early**. Sign-in and sign-out (same accounts and session as the current
app), the rail with workspace switching and creation, the Approvals / Runs / Shares
counts, the **Agents list** (`/agents`, the home page) and a System status page
(`/status`). Screens move here from the Next.js app one at a time.

## Layout

```
frontend/
├─ index.html              fonts (IBM Plex) and the root element
├─ vite.config.ts          dev server on 5190, /api proxied to the backend; Vitest config
├─ src/
│  ├─ main.tsx             React root: QueryClient, router, styles
│  ├─ app/                 route table, RequireAuth (sends signed-out visitors to /login), AppShell (rail),
│  │                       WorkspaceSwitcher, NavIcon
│  ├─ pages/               one component per screen (LoginPage, AgentsPage, StatusPage), with its *.test.tsx
│  ├─ components/          shared pieces: Pagination, icons
│  ├─ lib/                 format.ts (dates in the workspace timezone), domain.tsx (process colours, tags)
│  ├─ api/                 client.ts (typed fetch), queries.ts (TanStack Query hooks)
│  ├─ styles/              globals.css, rail.css, agents.css copied from the Next.js app (design.md); app.css additions
│  └─ test/                setup.ts, renderApp.tsx (real routes + a fake API with sign-in state)
└─ package.json            npm scripts and pinned dependencies (package-lock.json)
```

Planned as screens move across: `features/<area>/` (agents, runs, approvals…),
`components/` (shared UI), and `api/generated/` (a client generated from the
backend's `/api/openapi.json`, replacing hand-written types).

## Run locally

Start the backend first (see `backend/README.md`, port 8010), then:

```bash
cd frontend
npm install
npm run dev            # http://localhost:5190
```

Vite forwards `/api/…` (and nothing else, so pages like `/api-keys` stay pages) to `http://127.0.0.1:8010`. Set `API_URL` to point elsewhere,
and `PORT` if 5190 is taken.

Pages that have not moved yet open in the current app: an agent's name, Chat and
"New agent" on the Agents list, a run's own page, invitation links, and the
example calls on API keys: `VITE_LEGACY_APP_URL`, default `http://localhost:3000`
(see `.env.example`).

Sign in with your existing Agent Studio account. Browsers share `localhost` cookies
across ports, so if you are already signed in to the current app (port 3000) you are
signed in here too, and signing out here signs you out there.

## Checks (what CI runs)

```bash
npm run typecheck
npm test
npm run build          # writes dist/
```
