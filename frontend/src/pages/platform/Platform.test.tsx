import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { vi } from "vitest";
import type { PlatformPolicy, PlatformWorkspaceDetail } from "@/api/platform";
import { ANN, fakeApi, renderApp } from "@/test/renderApp";
import { detailText } from "./ActivityPage";
import { typedUsd } from "./format";

const ACME: PlatformWorkspaceDetail = {
  id: "w-1", name: "Acme", createdAt: "2026-01-05T09:00:00Z", owner: { id: "u-9", name: "Olu Ade", email: "olu@acme.test" },
  suspendedAt: null, suspendedWhy: null, members: 2, publishedAgents: 1, runs30Days: 12, spentThisMonth: 40, ownLimit: null, limit: 50,
  singleSignOn: "on", directory: true, support: [], mayReadRuns: null,
  people: [
    { id: "u-9", name: "Olu Ade", email: "olu@acme.test", role: "admin", disabled: false },
    { id: "u-8", name: "Bo Chen", email: "bo@acme.test", role: "builder", disabled: false },
  ],
};
const POLICY: PlatformPolicy = {
  signUps: "open", signUpDomains: [], creators: "admins", monthlyUsd: null, providers: null, models: [],
  mcp: { allow: "any", hosts: [] }, a2a: { allow: "any", hosts: [] },
};

type Handler = NonNullable<NonNullable<Parameters<typeof fakeApi>[0]>["extra"]>[string];

/** /api/platform as the backend answers it: nothing but /me and /enter without the token. */
function platformApi(opts: { admin?: boolean; extra?: Record<string, Handler> } = {}) {
  let w = ACME;
  let policy = POLICY;
  const sent: [string, unknown][] = [];
  const state = { open: true };
  const guarded = (h: Handler): Handler => (init, url) =>
    state.open && new Headers(init?.headers).get("x-platform-token") === "tok-1"
      ? h(init, url)
      : { status: 403, body: { detail: "Confirm your password.", code: "platform_closed" } };
  const body = (init: RequestInit | undefined) => (init?.body ? JSON.parse(String(init.body)) : undefined);
  const change = (key: string, then: (b: Record<string, unknown>) => unknown): [string, Handler] => [
    key,
    guarded((init) => {
      sent.push([key, body(init)]);
      return { body: then(body(init)) };
    }),
  ];
  const routes: Record<string, Handler> = {
    "GET /api/platform/workspaces": guarded(() => ({
      body: { workspaces: [w], total: 1, page: 1, pageSize: 50, counts: { workspaces: 1, suspended: 0, people: 2, spent: 40 } },
    })),
    "GET /api/platform/workspaces/w-1": guarded(() => ({ body: w })),
    "GET /api/platform/policy": guarded(() => ({
      body: { policy, providers: [{ id: "gemini", label: "Google Gemini" }, { id: "openai", label: "OpenAI" }], installation: { mcp: { off: false, hosts: ["mcp.acme.test"] }, a2a: { off: true, hosts: [] } } },
    })),
    ...Object.fromEntries([
      change("POST /api/platform/workspaces/w-1/suspend", (b) => (w = { ...w, suspendedAt: "2026-12-23T09:00:00Z", suspendedWhy: String(b.reason) })),
      change("POST /api/platform/workspaces/w-1/reactivate", () => (w = { ...w, suspendedAt: null, suspendedWhy: null })),
      change("PATCH /api/platform/workspaces/w-1", (b) => (w = { ...w, ownLimit: b.monthlyUsd as number | null, limit: b.monthlyUsd as number | null })),
      change("PUT /api/platform/policy", (b) => ({ policy: (policy = { ...policy, ...b }), providers: [], installation: {} })),
    ]),
    ...Object.fromEntries(Object.entries(opts.extra ?? {}).map(([k, h]) => [k, guarded(h)])),
  };
  const api = fakeApi({
    me: { ...ANN, platform_admin: opts.admin ?? true },
    extra: {
      "GET /api/platform/me": () =>
        opts.admin === false
          ? { status: 403, body: { detail: "Only platform administrators can do this." } }
          : { body: { id: ANN.id, name: ANN.name, email: ANN.email, hasWorkspace: true } },
      "POST /api/platform/enter": (init) =>
        body(init).password === "right-password"
          ? { body: { token: "tok-1", until: new Date(Date.now() + 1_800_000).toISOString() } }
          : { status: 403, body: { detail: "That is not your password." } },
      ...routes,
    },
  });
  return { ...api, sent, state, set: (p: Partial<PlatformWorkspaceDetail>) => (w = { ...w, ...p }) };
}

async function unlock(password = "right-password") {
  fireEvent.change(await screen.findByLabelText("Password"), { target: { value: password } });
  fireEvent.click(screen.getByRole("button", { name: "Open administration" }));
}

test("the pages open with the password, kept nowhere but in the page", async () => {
  const store = vi.spyOn(Storage.prototype, "setItem");
  const api = platformApi();
  renderApp("/platform");
  await unlock("wrong");
  expect((await screen.findByRole("alert")).textContent).toBe("That is not your password.");
  expect(api.calls.some((c) => c.includes("/platform/workspaces"))).toBe(false);
  await unlock();
  expect(await screen.findByRole("link", { name: "Acme" })).toBeTruthy();
  expect(store.mock.calls.flat().join(" ") + document.cookie).not.toContain("tok-1");
  // Locking forgets what was shown.
  fireEvent.click(screen.getByRole("button", { name: "Lock" }));
  expect(await screen.findByRole("heading", { name: "Confirm it is you" })).toBeTruthy();
  expect(screen.queryByText("Acme")).toBeNull();
});

test("the pages close when the server says the time is up", async () => {
  const api = platformApi();
  renderApp("/platform/workspaces");
  await unlock();
  await screen.findByRole("link", { name: "Acme" });
  api.state.open = false;
  fireEvent.click(screen.getByRole("link", { name: "Policies" }));
  expect(await screen.findByRole("heading", { name: "Confirm it is you" })).toBeTruthy();
});

test("someone who does not run the platform sees neither the link nor the pages", async () => {
  const api = platformApi({ admin: false });
  renderApp("/platform");
  expect(await screen.findByRole("heading", { name: "For platform administrators" })).toBeTruthy();
  expect(screen.queryByLabelText("Password")).toBeNull();
  fireEvent.click(screen.getByRole("link", { name: "Back to your workspace" }));
  await screen.findByRole("navigation", { name: "Main" });
  expect(screen.queryByRole("link", { name: "Administration" })).toBeNull();
  expect(api.calls).not.toContain("POST /api/platform/enter");
});

test("a workspace is suspended with a reason, and opened again", async () => {
  const api = platformApi();
  renderApp("/platform/workspaces/w-1");
  await unlock();
  fireEvent.click(await screen.findByRole("button", { name: "Suspend" }));
  const dialog = screen.getByRole("dialog", { name: "Suspend this workspace?" });
  const send = within(dialog).getByRole("button", { name: "Suspend workspace" }) as HTMLButtonElement;
  expect(send.disabled).toBe(true);
  fireEvent.change(within(dialog).getByLabelText(/^Why/), { target: { value: "Unpaid." } });
  fireEvent.click(send);
  expect(await screen.findByText(/Unpaid\. Nobody can open it/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Reactivate" }));
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Reactivate" }));
  expect(await screen.findByText("Active again.")).toBeTruthy();
  expect(api.sent).toEqual([
    ["POST /api/platform/workspaces/w-1/suspend", { reason: "Unpaid." }],
    ["POST /api/platform/workspaces/w-1/reactivate", undefined],
  ]);
});

test("a workspace's own limit is set, and an empty one goes back to everyone's", async () => {
  const api = platformApi();
  renderApp("/platform/workspaces/w-1");
  await unlock();
  const setTo = async (value: string) => {
    fireEvent.click(await screen.findByRole("button", { name: "Change limit" }));
    fireEvent.change(screen.getByLabelText(/^Dollars a month/), { target: { value } });
    fireEvent.click(screen.getByRole("button", { name: "Save limit" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  };
  await setTo("$1,250.50");
  await setTo("");
  expect(api.sent.map((s) => s[1])).toEqual([{ monthlyUsd: 1250.5 }, { monthlyUsd: null }]);
});

test("runs stay private until the owner agrees", async () => {
  const api = platformApi({
    extra: {
      "GET /api/platform/workspaces/w-1/runs": () => ({
        body: { runs: [{ id: "run-1", agent: "Invoices", status: "failed", started_at: "2026-12-23T09:00:00Z", ended_at: null, error: "Timed out", cost: 0.2 }] },
      }),
      "GET /api/platform/workspaces/w-1/runs/run-1": () => ({
        body: {
          run: { id: "run-1", agent: "Invoices", status: "failed", started_at: "2026-12-23T09:00:00Z", ended_at: null, error: "Timed out", cost: 0.2, version: 1, trigger: "manual", model: "m", input: "Check them", output: null },
          steps: [{ idx: 1, kind: "tool", tool: "query", title: "Query a database", status: "completed", input: { sql: "select 1" }, output: "1 row", duration_ms: 5 }],
          approvals: [],
        },
      }),
    },
  });
  renderApp("/platform/workspaces/w-1");
  await unlock();
  expect(await screen.findByText(/Private to the workspace/)).toBeTruthy();
  expect(api.calls.some((c) => c.endsWith("/runs"))).toBe(false);
  // The owner agrees; the page is read again.
  api.set({ mayReadRuns: { id: "r", status: "approved", reason: "x", requestedBy: "Ann Lee", createdAt: "2026-12-23T09:00:00Z", decidedBy: "Olu", decidedAt: null, expiresAt: "2026-12-24T09:00:00Z" } });
  fireEvent.click(screen.getByRole("button", { name: "Lock" }));
  await unlock();
  fireEvent.click(await screen.findByRole("button", { name: /^Read Invoices/ }));
  expect(await screen.findByText("Check them")).toBeTruthy();
  expect(screen.getByText(/Query a database/)).toBeTruthy();
});

test("policies are saved one card at a time, with only what that card holds", async () => {
  const api = platformApi();
  renderApp("/platform/policies");
  await unlock();
  fireEvent.click(await screen.findByRole("radio", { name: /Only people who are invited/ }));
  fireEvent.click(screen.getByRole("button", { name: "Save: Joining" }));
  await screen.findByText("Who may join is saved.");
  expect(api.sent).toEqual([["PUT /api/platform/policy", { signUps: "invited", signUpDomains: [], creators: "admins" }]]);

  // What the installation's own settings already rule out is said.
  expect(screen.getByText(/already allow only: mcp\.acme\.test/)).toBeTruthy();
  expect(screen.getByText(/Switched off for this installation/)).toBeTruthy();

  fireEvent.click(within(screen.getByRole("radiogroup", { name: "MCP servers" })).getByRole("radio", { name: /Only on the hosts/ }));
  fireEvent.change(screen.getByLabelText("Allowed hosts for MCP servers"), { target: { value: "*.acme.test" } });
  fireEvent.click(screen.getByRole("button", { name: "Save: MCP servers" }));
  await waitFor(() => expect(api.sent[1]).toEqual(["PUT /api/platform/policy", { mcp: { allow: "listed", hosts: ["*.acme.test"] } }]));

  fireEvent.click(screen.getByRole("checkbox", { name: "OpenAI" }));
  fireEvent.click(screen.getByRole("button", { name: "Save: AI models" }));
  await waitFor(() => expect(api.sent[2]).toEqual(["PUT /api/platform/policy", { providers: ["gemini"], models: [] }]));
});

test("an account is switched off after a question", async () => {
  const done: string[] = [];
  platformApi({
    extra: {
      "GET /api/platform/people": () => ({
        body: { people: [{ id: "u-8", name: "Bo Chen", email: "bo@acme.test", createdAt: "2026-01-05T09:00:00Z", disabledAt: null, managedBy: null, platformAdmin: false, lastSeenAt: null, workspaces: [{ id: "w-1", name: "Acme", role: "builder" }] }], total: 1, page: 1, pageSize: 50 },
      }),
      "POST /api/platform/people/u-8/disable": () => {
        done.push("disable");
        return { body: { ok: true } };
      },
    },
  });
  renderApp("/platform/people");
  await unlock();
  fireEvent.click(await screen.findByRole("button", { name: "Switch off" }));
  expect(done).toEqual([]);
  fireEvent.click(within(screen.getByRole("dialog", { name: "Switch off Bo Chen's account?" })).getByRole("button", { name: "Switch off" }));
  expect(await screen.findByText("Bo Chen's account is off.")).toBeTruthy();
  expect(done).toEqual(["disable"]);
});

test("administrators are added by email; the last one cannot be removed", async () => {
  const admins = [{ id: ANN.id, name: "Ann Lee", email: ANN.email, grantedBy: "the server", grantedAt: "2026-12-01T09:00:00Z" }];
  platformApi({
    extra: {
      "GET /api/platform/admins": () => ({ body: { admins, me: ANN.id } }),
      "POST /api/platform/admins": (init) => {
        const { email } = JSON.parse(String(init?.body));
        if (email !== "pat@example.test") return { status: 404, body: { detail: "No account has that email address. They need to sign up first." } };
        admins.push({ id: "u-7", name: "Pat", email, grantedBy: "Ann Lee", grantedAt: "2026-12-23T09:00:00Z" });
        return { body: { admins, me: ANN.id } };
      },
    },
  });
  renderApp("/platform/admins");
  await unlock();
  expect(await screen.findByText("You")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Remove" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "+ Add administrator" }));
  fireEvent.change(screen.getByLabelText("Email"), { target: { value: "nobody@example.test" } });
  fireEvent.click(screen.getByRole("button", { name: "Add administrator" }));
  expect((await screen.findByRole("alert")).textContent).toMatch(/No account has that email/);
  fireEvent.change(screen.getByLabelText("Email"), { target: { value: "pat@example.test" } });
  fireEvent.click(screen.getByRole("button", { name: "Add administrator" }));
  await waitFor(() => expect(screen.getAllByRole("button", { name: "Remove" })).toHaveLength(2));
});

test("the activity trail reads as sentences and goes back in time", async () => {
  const event = (id: string, action: string, detail: Record<string, unknown>) => ({ id, at: "2026-12-23T09:00:00Z", actor: "Ann Lee", action, workspace: { id: "w-1", name: "Acme" }, detail });
  platformApi({
    extra: {
      "GET /api/platform/audit": (_, url) => ({
        body: url.searchParams.get("before") === "5"
          ? { events: [event("4", "Suspended workspace", { why: "Unpaid", runsStopped: 2 })], next: null }
          : { events: [event("5", "Changed the workspace's spending limit", { from: null, to: 500 })], next: "5" },
      }),
    },
  });
  renderApp("/platform/activity");
  await unlock();
  expect(await screen.findByText("none → 500")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Older" }));
  expect(await screen.findByText("reason: Unpaid · runs stopped: 2")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Newer" }));
  expect(await screen.findByText("none → 500")).toBeTruthy();
});

test("details and amounts are read as they were meant", () => {
  expect(detailText({ mcp: { from: { allow: "any", hosts: [] }, to: { allow: "off", hosts: [] } } })).toBe("MCP servers: allow any, hosts none → allow off, hosts none");
  expect(detailText(null)).toBe("");
  expect([typedUsd(""), typedUsd("0"), typedUsd("99.5"), typedUsd("-1"), typedUsd("1e3"), typedUsd("ten")]).toEqual([null, 0, 99.5, undefined, undefined, undefined]);
});

test("health is counts across the platform, and says which background work is off", async () => {
  let stuck = 0;
  platformApi({
    extra: {
      "GET /api/platform/health": () => ({
        body: {
          now: { running: 3, stuck, interrupted: 1, awaitingApproval: 2, awaitingCheck: 0, lateSchedules: 0, openAlerts: 4 },
          lastDay: { started: 1200, completed: 1100, failed: 8, failedIn: 1, workspaces: 9, notDelivered: 0 },
          workers: { schedules: true, recovery: false, reminders: false, alerts: false, tracing: true },
          build: "abc123",
        },
      }),
    },
  });
  renderApp("/platform/health");
  await unlock();
  const now = await screen.findByRole("region", { name: "Now" });
  expect(now.textContent).toContain("Recovery is off, so nothing carries them on.1");
  expect(now.textContent).toContain("Runs that stopped responding0");
  const day = screen.getByRole("region", { name: "Last 24 hours" });
  expect(day.textContent).toContain("Runs startedIn 9 workspaces1,200");
  expect(day.textContent).toContain("FailedIn 1 workspace8");
  const work = screen.getByRole("region", { name: "Background work" });
  expect(within(work).getAllByText("On")).toHaveLength(2);
  expect(within(work).getAllByText("Off")).toHaveLength(3);
  stuck = 2;
  fireEvent.click(screen.getByRole("button", { name: "Check again" }));
  await waitFor(() => expect(now.textContent).toContain("Runs that stopped responding2"));
});

test("a workspace is made in the administrator's time zone, or another they choose", async () => {
  const made: unknown[] = [];
  platformApi({
    extra: {
      "GET /api/platform/timezones": () => ({ body: { zones: ["UTC", "America/New_York", "Asia/Kolkata"], mine: "America/New_York" } }),
      "POST /api/platform/workspaces": (init) => {
        made.push(JSON.parse(String(init?.body)));
        return { body: { id: "w-1", link: null } };
      },
    },
  });
  renderApp("/platform/workspaces");
  await unlock();
  // No workspace's zone here: the reader's own, and it says so.
  expect(await screen.findByText(/^Times in your own zone, America\/New York/)).toBeTruthy();
  fireEvent.click(await screen.findByRole("button", { name: "+ Create workspace" }));
  fireEvent.change(screen.getByLabelText("Workspace name"), { target: { value: "Tax desk" } });
  fireEvent.change(screen.getByLabelText(/^Owner's email/), { target: { value: "bo@acme.test" } });
  const zone = screen.getByLabelText(/^Time zone/) as HTMLSelectElement;
  await waitFor(() => expect(zone.value).toBe("America/New_York"));
  fireEvent.change(zone, { target: { value: "Asia/Kolkata" } });
  fireEvent.click(screen.getByRole("button", { name: "Create workspace" }));
  await waitFor(() => expect(made).toEqual([{ name: "Tax desk", ownerEmail: "bo@acme.test", timezone: "Asia/Kolkata" }]));
});
