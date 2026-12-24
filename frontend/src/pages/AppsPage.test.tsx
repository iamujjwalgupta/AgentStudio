/**
 * @vitest-environment-options {"url": "http://localhost:5190/"}
 * At the new app's address (5190), where its links and examples must point; jsdom's
 * default address (3000) was the Next.js app's.
 */
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import type { EmbeddedApp } from "@/api/client";
import { ANN, fakeApi, renderApp } from "@/test/renderApp";

const iso = (daysAgo: number) => new Date(Date.now() - daysAgo * 864e5).toISOString();
const app = (over: Partial<EmbeddedApp>): EmbeddedApp => ({
  id: "a1", org_id: "o-1", name: "Recon App", description: "Bank to ledger matching.", url: "https://recon.example.run.app/",
  category: "dashboard", icon: "chart", display_mode: "canvas", permissions: "proxy", position: 0, is_builtin: false,
  created_by: "u-1", created_by_name: "Ann Lee", created_at: iso(3), updated_at: iso(1), ...over,
});
const APPS: EmbeddedApp[] = [
  app({}),
  app({ id: "a2", name: "Cash Forecast", description: "", url: "https://cash.example/", category: "analytics", permissions: "unrestricted", position: 1, created_at: iso(90) }),
  app({ id: "builtin-gradio-playground", org_id: "system", name: "Gradio AI Assistant Playground", url: "https://gradio.app/", category: "agent-ui", permissions: "allow-scripts allow-same-origin", position: 2, is_builtin: true, created_by: null, created_by_name: undefined, created_at: "2026-01-01T00:00:00Z" }),
];

function appsApi(start: EmbeddedApp[] = APPS) {
  let apps = [...start];
  const sent: { method: string; path: string; body: any }[] = [];
  const log = (method: string, url: URL, init?: RequestInit) =>
    sent.push({ method, path: url.pathname, body: init?.body ? JSON.parse(String(init.body)) : null });
  const handlers: Record<string, (init: RequestInit | undefined, url: URL) => { status?: number; body: unknown }> = {
    "GET /api/apps": () => ({ body: { apps } }),
    "POST /api/apps": (init, url) => {
      log("POST", url, init);
      const b = JSON.parse(String(init?.body));
      const made = app({ ...b, id: "a9", created_at: iso(0), created_by_name: undefined });
      apps = [...apps, made];
      return { status: 201, body: { app: made } };
    },
    "PUT /api/apps/reorder": (init, url) => {
      log("PUT", url, init);
      return { body: { success: true } };
    },
  };
  for (const a of start) {
    handlers[`PUT /api/apps/${a.id}`] = (init, url) => {
      log("PUT", url, init);
      return { body: { app: { ...a, ...JSON.parse(String(init?.body)) } } };
    };
    handlers[`DELETE /api/apps/${a.id}`] = (init, url) => {
      log("DELETE", url, init);
      return { body: { ok: true } };
    };
  }
  return { sent, handlers };
}

const rowOf = (name: string) => screen.getByRole("link", { name }).closest('[role="row"]') as HTMLElement;
const stat = (label: string) => screen.getByRole("button", { name: new RegExp(label) });

test("the apps, how each loads, and the numbers that filter them", async () => {
  fakeApi({ extra: appsApi().handlers });
  renderApp("/apps");
  await screen.findByRole("link", { name: "Recon App" });
  expect(stat("Via Agent Studio").textContent).toContain("1");
  expect(stat("Direct").textContent).toContain("1");
  expect(stat("Sandboxed").textContent).toContain("1");
  expect(stat("Added this month").textContent).toContain("1"); // samples never count as added
  expect(stat("Missing a description").textContent).toContain("1");

  const recon = rowOf("Recon App");
  expect(recon.textContent).toContain("recon.example.run.app");
  expect(recon.textContent).toContain("Via Agent Studio");
  expect(within(recon).getByRole("link", { name: /Open/ }).getAttribute("href")).toBe("/apps/a1");
  expect(rowOf("Gradio AI Assistant Playground").textContent).toContain("Sample app");

  fireEvent.click(stat("Direct"));
  expect(screen.queryByRole("link", { name: "Recon App" })).toBeNull();
  expect(screen.getByRole("link", { name: "Cash Forecast" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Clear all" }));
  fireEvent.change(screen.getByRole("textbox", { name: "Search apps" }), { target: { value: "gradio" } });
  expect(screen.getAllByRole("row")).toHaveLength(2); // the heading and Gradio
});

test("adding an app: a name from its address, loaded via Agent Studio unless chosen otherwise", async () => {
  const api = appsApi();
  fakeApi({ extra: api.handlers });
  renderApp("/apps");
  fireEvent.click(await screen.findByRole("button", { name: "+ Add app" }));
  const dialog = screen.getByRole("dialog");
  fireEvent.change(within(dialog).getByPlaceholderText(/reports.example.com/), { target: { value: "cashflow-intelligence-133379243863.asia-south1.run.app" } });
  expect((within(dialog).getByPlaceholderText(/Cashflow Intelligence/) as HTMLInputElement).value).toBe("Cashflow Intelligence");
  fireEvent.click(within(dialog).getByRole("button", { name: "Add app" }));
  expect(await screen.findByText(/Added “Cashflow Intelligence”/)).toBeTruthy();
  expect(api.sent.at(-1)).toEqual({
    method: "POST",
    path: "/api/apps",
    body: {
      name: "Cashflow Intelligence", url: "https://cashflow-intelligence-133379243863.asia-south1.run.app", description: "",
      category: "agent-ui", icon: "globe", permissions: "proxy",
    },
  });
});

test("editing, removing and arranging", async () => {
  const api = appsApi();
  fakeApi({ extra: api.handlers });
  renderApp("/apps");
  await screen.findByRole("link", { name: "Recon App" });

  fireEvent.click(within(rowOf("Recon App")).getByRole("button", { name: "More actions for Recon App" }));
  fireEvent.click(screen.getByRole("menuitem", { name: /Edit/ }));
  const dialog = screen.getByRole("dialog");
  fireEvent.click(within(dialog).getByRole("radio", { name: /Direct/ }));
  fireEvent.click(within(dialog).getByRole("button", { name: "Save changes" }));
  expect(await screen.findByText("Saved “Recon App”.")).toBeTruthy();
  expect(api.sent.at(-1)).toMatchObject({ method: "PUT", path: "/api/apps/a1", body: { permissions: "unrestricted", url: "https://recon.example.run.app/" } });

  fireEvent.click(screen.getByRole("button", { name: /Arrange/ }));
  fireEvent.click(within(rowOf("Recon App")).getByRole("button", { name: "Move later" }));
  await waitFor(() => expect(api.sent.at(-1)).toEqual({ method: "PUT", path: "/api/apps/reorder", body: { appIds: ["a2", "a1", "builtin-gradio-playground"] } }));
  fireEvent.click(screen.getByRole("button", { name: /Done arranging/ }));

  fireEvent.click(within(rowOf("Cash Forecast")).getByRole("button", { name: "More actions for Cash Forecast" }));
  fireEvent.click(screen.getByRole("menuitem", { name: /Remove/ }));
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Remove app" }));
  expect(await screen.findByText(/Removed “Cash Forecast” from Apps/)).toBeTruthy();
  expect(screen.queryByRole("link", { name: "Cash Forecast" })).toBeNull();
  const tail = api.sent.slice(-2);
  expect(tail[0]).toEqual({ method: "DELETE", path: "/api/apps/a2", body: null });
  expect(tail[1]).toEqual({ method: "PUT", path: "/api/apps/reorder", body: { appIds: ["a1", "builtin-gradio-playground"] } });
});

test("a quick look, with the views saved in this browser", async () => {
  localStorage.setItem("agent_studio_bookmarks_a1", JSON.stringify([{ id: "v1", title: "Exceptions", url: "https://recon.example.run.app/exceptions" }]));
  fakeApi({ extra: appsApi().handlers });
  renderApp("/apps");
  fireEvent.click(await screen.findByRole("button", { name: "Quick look at Recon App" }));
  const look = screen.getByRole("dialog", { name: "App quick look" });
  expect(look.textContent).toContain("by Ann Lee");
  expect(look.textContent).toContain("1 of 3");
  expect(look.textContent).toContain("Your saved views (1)");
  expect(look.textContent).toContain("/exceptions");
});

test("no apps yet, and the rail", async () => {
  fakeApi({ extra: appsApi([]).handlers });
  renderApp("/apps");
  expect(await screen.findByText("No apps yet")).toBeTruthy();
  const work = screen.getByRole("group", { name: "Work" });
  expect(within(work).getAllByRole("link").map((a) => a.getAttribute("href"))).toEqual(["/apps", "/approvals", "/runs"]);
});

test("members without the permission open apps, but are not offered to change them", async () => {
  fakeApi({ me: { ...ANN, is_owner: false, role: "builder", permissions: [] }, extra: appsApi().handlers });
  renderApp("/apps");
  await screen.findByRole("link", { name: "Recon App" });
  expect(screen.queryByRole("button", { name: "+ Add app" })).toBeNull();
  expect(screen.queryByRole("button", { name: /Arrange/ })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "More actions for Recon App" }));
  expect(screen.getAllByRole("menuitem").map((m) => m.textContent?.trim())).toEqual(["Open in a new tab", "Copy address"]);
  fireEvent.click(screen.getByRole("button", { name: "Quick look at Recon App" }));
  const peek = screen.getByRole("dialog", { name: "App quick look" });
  expect(within(peek).queryByRole("button", { name: "Edit" })).toBeNull();
  expect(within(peek).getByRole("button", { name: "Open" })).toBeTruthy();
});

test("a removed sample can be brought back, by those who manage apps", async () => {
  const { handlers, sent } = appsApi();
  let restored = 0;
  const extra = { ...handlers, "POST /api/apps/restore": () => ({ body: { success: true, apps: APPS, restored: ++restored } }) };
  fakeApi({ extra });
  renderApp("/apps");
  await screen.findByRole("link", { name: "Gradio AI Assistant Playground" });
  expect(screen.queryByRole("button", { name: /Bring back sample apps/ })).toBeNull();

  fireEvent.click(within(rowOf("Gradio AI Assistant Playground")).getByRole("button", { name: /More/ }));
  fireEvent.click(screen.getByRole("menuitem", { name: /Remove/ }));
  fireEvent.click(screen.getByRole("button", { name: "Remove app" }));
  fireEvent.click(await screen.findByRole("button", { name: "Bring back sample apps (1)" }));

  expect(await screen.findByRole("link", { name: "Gradio AI Assistant Playground" })).toBeTruthy();
  expect(restored).toBe(1);
  expect(sent.some((x) => x.method === "DELETE")).toBe(true);
  expect(screen.queryByRole("button", { name: /Bring back sample apps/ })).toBeNull();
});
