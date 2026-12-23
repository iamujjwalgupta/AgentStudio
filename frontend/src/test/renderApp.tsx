import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import { MemoryRouter, useLocation, useRoutes } from "react-router-dom";
import { vi } from "vitest";
import type { Me } from "@/api/client";
import { routes } from "@/app/router";

export const ANN: Me = {
  id: "u-1",
  email: "ann@example.test",
  name: "Ann Lee",
  org_id: "o-1",
  org_name: "Acme Finance",
  role: "admin",
  is_owner: true,
  timezone: "Asia/Kolkata",
  memberships: [
    { org_id: "o-1", org_name: "Acme Finance", role: "admin", is_owner: true },
    { org_id: "o-2", org_name: "Beta Ltd", role: "approver", is_owner: false },
  ],
  permissions: ["manage_members", "publish_agents", "create_workspace", "decide_approvals", "manage_connections", "manage_apps"],
  can_manage_members: true,
  can_publish: true,
};

type Reply = { status?: number; body: unknown };

export const EMPTY_LIST = {
  agents: [],
  total: 0,
  totalAll: 0,
  retiredCount: 0,
  page: 1,
  pageSize: 25,
  summary: { live: 0, drafts: 0, scheduled: 0, ranThisWeek: 0, awaiting: 0, retired: 0 },
  facets: { types: {}, industries: [], processes: [], otherProcess: 0 },
};
type Handler = (init: RequestInit | undefined, url: URL) => Reply;

/**
 * A fake API with sign-in state: GET /api/me answers 401 until a sign-in succeeds,
 * and again after sign-out. `extra` adds or overrides routes ("METHOD /path").
 */
export function fakeApi(opts: { me?: Me | null; password?: string; extra?: Record<string, Handler> } = {}) {
  let current: Me | null = opts.me === undefined ? ANN : opts.me;
  const calls: string[] = [];
  const handlers: Record<string, Handler> = {
    "GET /api/me": () => (current ? { body: current } : { status: 401, body: { detail: "Sign in to continue." } }),
    "POST /api/auth/login": (init) => {
      const { password } = JSON.parse(String(init?.body ?? "{}"));
      if (password !== (opts.password ?? "right-password")) {
        return { status: 401, body: { detail: "That email and password do not match." } };
      }
      current = ANN;
      return { body: { ok: true } };
    },
    "POST /api/auth/logout": () => {
      current = null;
      return { body: { ok: true } };
    },
    "GET /api/health": () => ({ body: { ok: true, db: true, build: "abc123" } }),
    "GET /api/nav-counts": () => ({ body: { approvals: 0, shares: 0, running: 0 } }),
    "GET /api/invitations": () => ({ body: { invitations: [] } }),
    // An empty workspace unless a test supplies agents.
    "GET /api/agents/list": () => ({ body: EMPTY_LIST }),
    // Switch ({orgId}) or create ({action: "create", name}), as the real API does.
    "POST /api/workspace": (init) => {
      if (!current) return { status: 401, body: { detail: "Sign in to continue." } };
      const body = JSON.parse(String(init?.body ?? "{}"));
      if (body.action === "create") {
        const created = { org_id: `o-new-${current.memberships.length + 1}`, org_name: body.name, role: "admin", is_owner: true };
        current = { ...current, memberships: [...current.memberships, created], org_id: created.org_id, org_name: created.org_name, role: "admin", is_owner: true };
        return { body: { ok: true, orgId: created.org_id, name: created.org_name } };
      }
      const m = current.memberships.find((x) => x.org_id === body.orgId);
      if (!m) return { status: 403, body: { detail: "You are not a member of that workspace." } };
      current = { ...current, org_id: m.org_id, org_name: m.org_name, role: m.role, is_owner: m.is_owner };
      return { body: { ok: true } };
    },
    ...opts.extra,
  };
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const method = (init?.method ?? "GET").toUpperCase();
    const url = new URL(String(input), "http://app.test");
    const key = `${method} ${url.pathname}${url.search}`;
    calls.push(key);
    // An exact match (with query string) first, then the path alone.
    const handler = handlers[key] ?? handlers[`${method} ${url.pathname}`];
    const reply = handler ? handler(init, url) : { status: 404, body: { detail: "Not Found" } };
    return new Response(JSON.stringify(reply.body), { status: reply.status ?? 200 });
  });
  return { calls };
}

/**
 * Renders the real route table at `path`. Uses MemoryRouter + useRoutes rather than
 * a data router: under jsdom, a data router builds fetch Requests with jsdom's
 * AbortSignal, which Node's Request rejects. Same routes, same components.
 */
export function renderApp(path = "/") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const where = { pathname: path };
  function App() {
    where.pathname = useLocation().pathname;
    return useRoutes(routes);
  }
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <App />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { location: () => where.pathname };
}
