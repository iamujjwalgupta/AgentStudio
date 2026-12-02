# Agent Studio frontend (React)

The single-page app of the target architecture (`architecture.md`, section 4.7):
**React 18** · **Vite** · **TypeScript (strict)** · **React Router** · **TanStack Query** · **Vitest**.

Status: **skeleton**. One page (System status) calls the new API's health and
LangGraph smoke endpoints. Screens move here from the Next.js app one at a time.

## Layout

```
frontend/
├─ index.html              fonts (IBM Plex) and the root element
├─ vite.config.ts          dev server on 5190, /api proxied to the backend; Vitest config
├─ src/
│  ├─ main.tsx             React root: QueryClient, router, styles
│  ├─ app/                 AppShell (rail + page area) and the route table
│  ├─ pages/               one component per screen, with its *.test.tsx
│  ├─ api/                 client.ts (typed fetch), queries.ts (TanStack Query hooks)
│  ├─ styles/              globals.css + rail.css copied from the Next.js app (design.md), app.css additions
│  └─ test/setup.ts        test cleanup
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

Vite forwards `/api` to `http://127.0.0.1:8010`. Set `API_URL` to point elsewhere,
and `PORT` if 5190 is taken.

## Checks (what CI runs)

```bash
npm run typecheck
npm test
npm run build          # writes dist/
```
