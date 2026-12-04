# Agent Studio frontend (React)

The single-page app of the target architecture (`architecture.md`, section 4.7):
**React 18** · **Vite** · **TypeScript (strict)** · **React Router** · **TanStack Query** · **Vitest**.

Status: **every screen of the Next.js app is here**: sign-in, sign-up and invitations,
the Agents list, the builder, New agent, chat, runs and the run form, approvals,
skills, connections, apps, the sandbox, results, members, API keys, the audit trail,
usage and shares. In production the API serves this app's build (`deploy/stack/`).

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

Sign in with your existing Agent Studio account, or sign up. Browsers share
`localhost` cookies across ports, so if you are signed in to the Next.js app (port
3000) you are signed in here too, and signing out here signs you out there.

## Checks (what CI runs)

```bash
npm run typecheck
npm test
npm run build          # writes dist/
```
