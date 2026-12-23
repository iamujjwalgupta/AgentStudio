/**
 * @vitest-environment-options {"url": "http://localhost:5190/"}
 * At the new app's address (5190), where its links and examples must point; jsdom's
 * default address (3000) was the Next.js app's.
 */
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { vi } from "vitest";
import type { Connection, ConnectionTypes, Me, WorkspaceKeyState } from "@/api/client";
import { ANN, fakeApi, renderApp } from "@/test/renderApp";

const TYPES: ConnectionTypes = {
  groups: [
    { id: "data", title: "Data", note: "Databases and services" },
    { id: "messaging", title: "Messaging", note: "Where agents post" },
    { id: "work", title: "Work tracking and code", note: "Tickets" },
    { id: "model", title: "AI model keys", note: "What agents think with" },
  ],
  types: [
    { kind: "postgres", label: "PostgreSQL database", group: "data", description: "A Postgres database.",
      fields: [{ key: "allowWrites", label: "Allow write statements", hint: "Writes wait for approval.", kind: "checkbox", optional: true },
               { key: "markChanges", label: "Make approved writes safe to repeat", hint: "A marker row per write.", kind: "checkbox", optional: true, admin: true }],
      secret: { label: "Connection string", hint: "postgresql://…" }, test: "Test connection" },
    { kind: "http", label: "REST API", group: "data", description: "An HTTP service.",
      fields: [
        { key: "baseUrl", label: "Base URL", hint: "https://api.example.com/v1" },
        { key: "retries", label: "Repeated calls", hint: "What this API does when the same call reaches it twice.", kind: "select", optional: true, admin: true,
          options: [{ value: "none", label: "Never repeat changes (safest)" }, { value: "http", label: "PUT and DELETE are safe to repeat" },
                    { value: "idempotency-key", label: "It honours an idempotency key (POST and PATCH too)" }] },
        { key: "idempotencyHeader", label: "Idempotency key header", hint: "Idempotency-Key", optional: true, admin: true },
      ],
      secret: { label: "Bearer token", hint: "Sent as Authorization", optional: true }, test: "Test connection" },
    { kind: "redis", label: "Key–value store (Redis)", group: "data", description: "Redis.",
      fields: [{ key: "host", label: "Host", hint: "redis.internal" }, { key: "port", label: "Port", hint: "6379", kind: "number" }],
      secret: { label: "Password", hint: "", optional: true } },
    { kind: "slack", label: "Slack", group: "messaging", description: "A Slack channel.",
      fields: [{ key: "channel", label: "Channel name", hint: "#alerts", optional: true }],
      secret: { label: "Incoming webhook URL", hint: "https://hooks.slack.com/…" }, test: "Send a test message" },
    { kind: "gemini", label: "Google Gemini", group: "model", description: "The default model key.",
      fields: [{ key: "model", label: "Default model", hint: "gemini-2.5-flash", optional: true }],
      secret: { label: "API key", hint: "From Google AI Studio" }, test: "Test the key" },
    { kind: "openai_compatible", label: "Other AI provider (OpenAI-compatible)", group: "model", description: "Any OpenAI-style service.",
      fields: [
        { key: "preset", label: "Service", hint: "", kind: "select", optional: true,
          options: [{ value: "groq", label: "Groq", fill: { baseUrl: "https://api.groq.com/openai/v1", model: "llama-3.3-70b-versatile" } }] },
        { key: "baseUrl", label: "API address", hint: "https://api.example.com/v1" },
        { key: "model", label: "Default model", hint: "The model id" },
      ],
      secret: { label: "API key", hint: "", optional: true }, test: "Test the key" },
  ],
  powers: { postgres: ["Query a database", "Execute SQL write statement"], http: ["Call an API"], gemini: ["Agent runs (the default)"] },
  single: ["anthropic", "azure_openai", "gemini", "openai"],
};

const iso = (msAgo: number) => new Date(Date.now() - msAgo).toISOString();
const conn = (over: Partial<Connection>): Connection => ({
  id: "c-1", name: "Ledger DB", kind: "postgres", config: {}, created_at: iso(3 * 864e5), created_by_name: "Ann Lee",
  has_secret: true, used_by: [], ...over,
});

const CONNS: Connection[] = [
  conn({ id: "c-db", config: { allowWrites: true, lastTest: { ok: true, detail: "Connected to ledger · 12 tables visible", at: iso(3600e3), by: "Ann Lee" } },
         used_by: [{ id: "a-1", name: "Invoice matcher", status: "published" }, { id: "a-2", name: "Close checker", status: "draft" }] }),
  conn({ id: "c-api", name: "Bank portal", kind: "http", config: { baseUrl: "https://bank.example/v1" }, has_secret: false }),
  conn({ id: "c-slack", name: "Finance alerts", kind: "slack", config: { channel: "#fin", lastTest: { ok: false, detail: "no_service", at: iso(60e3) } } }),
  conn({ id: "c-gem", name: "Gemini", kind: "gemini", config: { model: "gemini-2.5-pro" } }),
  conn({ id: "c-old", name: "Old FTP", kind: "ftp", config: {} }),
];

function connectionsApi(opts: { conns?: Connection[]; key?: WorkspaceKeyState; keyFails?: boolean } = {}) {
  let conns = [...(opts.conns ?? CONNS)];
  const sent: { method: string; path: string; body: any }[] = [];
  const log = (method: string, url: URL, init?: RequestInit) =>
    sent.push({ method, path: url.pathname, body: init?.body ? JSON.parse(String(init.body)) : null });
  const key: WorkspaceKeyState = opts.key ?? {
    value: "c-gem", broken: false,
    options: [{ value: "c-gem", provider: "gemini", label: "Google Gemini · Gemini", model: "gemini-2.5-pro" },
              { value: "c-ant", provider: "anthropic", label: "Anthropic (Claude) · Claude", model: "claude-sonnet-5-5" }],
  };
  const one = (init: RequestInit | undefined, url: URL) => {
    const id = url.pathname.split("/").pop()!;
    const method = (init?.method ?? "GET").toUpperCase();
    if (method === "GET") return { body: { activity: [{ action: "Tested connection: working", actor_name: "Ann Lee", detail: {}, at: iso(3600e3) },
                                                        { action: "Added connection", actor_name: "Ann Lee", detail: {}, at: iso(3 * 864e5) }] } };
    log(method, url, init);
    if (method === "POST") {
      conns = conns.map((c) => (c.id === id ? { ...c, config: { ...c.config, lastTest: { ok: true, detail: "Worked fine", at: new Date().toISOString(), by: "Ann Lee" } } } : c));
      return { body: { ok: true, detail: "Worked fine" } };
    }
    if (method === "DELETE") {
      if (id === "c-gem") return { status: 409, body: { detail: "This is the workspace AI key. Choose another key under Workspace AI key first, then remove this one." } };
      conns = conns.filter((c) => c.id !== id);
      return { body: { ok: true } };
    }
    const body = JSON.parse(String(init?.body));
    const merged: Record<string, any> = { ...conns.find((c) => c.id === id)!.config, ...body.config };
    for (const k of Object.keys(merged)) if (merged[k] === null) delete merged[k];
    conns = conns.map((c) => (c.id === id ? { ...c, name: body.name.trim() || c.name, config: merged } : c));
    return { body: { connection: conns.find((c) => c.id === id) } };
  };
  const handlers: Record<string, (init: RequestInit | undefined, url: URL) => { status?: number; body: unknown }> = {
    "GET /api/connections/types": () => ({ body: TYPES }),
    "GET /api/connections": () => ({ body: { connections: conns } }),
    "POST /api/connections": (init, url) => {
      log("POST", url, init);
      const body = JSON.parse(String(init?.body));
      if (body.kind === "slack" && !body.secret) return { status: 400, body: { detail: "Paste the incoming webhook url." } };
      const made = conn({ id: "c-new", name: body.name.trim(), kind: body.kind, config: body.config, has_secret: !!body.secret });
      conns = [made, ...conns];
      return { body: { connection: made } };
    },
    "GET /api/workspace/ai-key": () => ({ body: key }),
    "PUT /api/workspace/ai-key": (init, url) => {
      log("PUT", url, init);
      return opts.keyFails
        ? { status: 400, body: { detail: "Not saved: the key did not work. Anthropic is unavailable right now.", test: { ok: false } } }
        : { body: { ok: true, value: "c-ant", test: { ok: true, detail: "Anthropic (Claude) answered on claude-sonnet-5-5" } } };
    },
  };
  for (const id of ["c-db", "c-api", "c-slack", "c-gem", "c-old", "c-new"]) {
    for (const m of ["GET", "POST", "PATCH", "DELETE"]) handlers[`${m} /api/connections/${id}`] = one;
  }
  return { sent, handlers };
}

const cardOf = (name: string) => screen.getByText(name, { selector: ".cx-name b" }).closest(".cx-card") as HTMLElement;

test("connections are grouped by what they are for, each saying whether it is ready", async () => {
  fakeApi({ extra: connectionsApi().handlers });
  renderApp("/connections");
  await screen.findByText("Ledger DB");

  expect(screen.getAllByRole("region").map((r) => r.getAttribute("aria-label"))).toEqual([
    "Data", "Messaging", "AI model keys", "Not usable by agents",
  ]);
  const db = cardOf("Ledger DB");
  expect(db.textContent).toContain("Ready");
  expect(db.textContent).toContain("2 agents");
  expect(db.textContent).toContain("Worked 1 h ago");
  const api = cardOf("Bank portal");
  expect(api.textContent).toContain("https://bank.example/v1");
  expect(api.textContent).toContain("Ready"); // the token is optional
  expect(api.textContent).toContain("Never tested");
  expect(cardOf("Finance alerts").textContent).toContain("Last test failed");
  expect(cardOf("Gemini").textContent).toContain("Workspace model key");
  expect(cardOf("Old FTP").textContent).toContain("No agent action can use this kind of connection.");

  const stats = screen.getByRole("group", { name: "Connections at a glance" });
  expect(stats.textContent).toContain("5Connections");
  expect(stats.textContent).toContain("3Ready");
  expect(stats.textContent).toContain("2Need attention");
  expect(stats.textContent).toContain("2Agents relying on them");
  expect(stats.textContent).toContain("2/5Tested in the last 7 days");
});

test("filters, search, and the table view (remembered)", async () => {
  fakeApi({ extra: connectionsApi().handlers });
  const set = vi.spyOn(Storage.prototype, "setItem");
  renderApp("/connections");
  await screen.findByText("Ledger DB");
  fireEvent.click(screen.getByRole("button", { name: "Needs attention" }));
  expect(screen.queryByText("Ledger DB")).toBeNull();
  expect(screen.getByText("Finance alerts")).toBeTruthy();
  expect(screen.getByText("Old FTP")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Unused" }));
  expect(screen.queryByText("Gemini", { selector: ".cx-name b" })).toBeNull(); // model keys are never "unused"
  expect(screen.getByText("Bank portal")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "All" }));
  fireEvent.change(screen.getByLabelText("Search connections"), { target: { value: "bank.example" } });
  expect(screen.getByText("Bank portal")).toBeTruthy();
  expect(screen.queryByText("Ledger DB")).toBeNull();
  fireEvent.change(screen.getByLabelText("Search connections"), { target: { value: "nothing" } });
  fireEvent.click(screen.getByRole("button", { name: "Clear filters" }));
  fireEvent.click(screen.getByRole("button", { name: "Table" }));
  const table = screen.getByRole("table", { name: "Connections" });
  expect(within(table).getAllByRole("row")).toHaveLength(6);
  expect(set).toHaveBeenCalledWith("agent-studio.connections.view", "table");
});

test("a connection's drawer: settings, the agents on it, history, and testing it", async () => {
  const api = connectionsApi();
  fakeApi({ extra: api.handlers });
  renderApp("/connections");
  fireEvent.click(await screen.findByText("Ledger DB"));
  const drawer = screen.getByRole("dialog");
  expect(drawer.textContent).toContain("ReadyWorked 1 h ago · tested by Ann Lee · Connected to ledger · 12 tables visible");
  expect(drawer.textContent).toContain("Allow write statementsYes");
  expect(drawer.textContent).toContain("Connection stringStored, encrypted");
  expect(drawer.textContent).toContain("Powers: Query a database · Execute SQL write statement");
  expect(within(drawer).getByRole("link", { name: "Invoice matcher" }).getAttribute("href")).toBe("/agents/a-1");
  expect(await within(drawer).findByText("Tested · worked")).toBeTruthy();

  fireEvent.click(within(drawer).getByRole("button", { name: "Test connection" }));
  await waitFor(() => expect(drawer.textContent).toContain("Worked just now · tested by Ann Lee · Worked fine"));
  expect(api.sent.at(-1)).toMatchObject({ method: "POST", path: "/api/connections/c-db" });
});

test("a connection that is not complete cannot be tested until it is", async () => {
  fakeApi({ extra: connectionsApi({ conns: [conn({ id: "c-slack", name: "Hook", kind: "slack", has_secret: false })] }).handlers });
  renderApp("/connections");
  fireEvent.click(await screen.findByText("Hook"));
  const drawer = screen.getByRole("dialog");
  expect(drawer.textContent).toContain("Paste the incoming webhook url.");
  expect((within(drawer).getByRole("button", { name: "Send a test message" }) as HTMLButtonElement).disabled).toBe(true);
});

test("adding a connection: the catalogue, the form, and save-and-test", async () => {
  const api = connectionsApi();
  fakeApi({ extra: api.handlers });
  renderApp("/connections");
  await screen.findByText("Ledger DB");
  fireEvent.click(screen.getAllByRole("button", { name: "+ Add connection" })[0]!);
  const catalog = screen.getByRole("dialog");
  // Gemini is one per workspace: it offers to edit the one there is.
  const gem = within(catalog).getByText("Google Gemini").closest("button") as HTMLElement;
  expect(gem.textContent).toContain("1 added");
  expect(gem.textContent).toContain("Edit");
  fireEvent.click(within(catalog).getByText("Other AI provider (OpenAI-compatible)"));

  const form = screen.getByRole("dialog");
  fireEvent.change(within(form).getByRole("combobox"), { target: { value: "groq" } });
  expect((within(form).getByPlaceholderText("https://api.example.com/v1") as HTMLInputElement).value).toBe("https://api.groq.com/openai/v1");
  expect((within(form).getByPlaceholderText("How it is listed, e.g. SAP ERP ledger") as HTMLInputElement).value).toBe("Groq");
  fireEvent.click(within(form).getByRole("button", { name: "Save and test the key" }));
  await waitFor(() => expect(api.sent.some((s) => s.method === "POST" && s.path === "/api/connections/c-new")).toBe(true));
  expect(api.sent[0]).toEqual({
    method: "POST",
    path: "/api/connections",
    body: { name: "Groq", kind: "openai_compatible", config: { preset: "groq", baseUrl: "https://api.groq.com/openai/v1", model: "llama-3.3-70b-versatile" }, secret: "" },
  });
  // It opens on what was just added.
  expect(await screen.findByRole("dialog", { name: "Groq" })).toBeTruthy();
});

test("numbers and checkboxes are sent as such, and a refusal stays in the form", async () => {
  const api = connectionsApi();
  fakeApi({ extra: api.handlers });
  renderApp("/connections");
  await screen.findByText("Ledger DB");
  fireEvent.click(screen.getAllByRole("button", { name: "+ Add connection" })[0]!);
  fireEvent.click(within(screen.getByRole("dialog")).getByText("Slack"));
  let form = screen.getByRole("dialog");
  fireEvent.click(within(form).getByRole("button", { name: "Add connection" }));
  expect((await within(form).findByRole("alert")).textContent).toBe("Paste the incoming webhook url.");
  fireEvent.click(within(form).getByRole("button", { name: "Cancel" }));

  fireEvent.click(screen.getAllByRole("button", { name: "+ Add connection" })[0]!);
  fireEvent.click(within(screen.getByRole("dialog")).getByText("Key–value store (Redis)"));
  form = screen.getByRole("dialog");
  fireEvent.change(within(form).getByPlaceholderText("redis.internal"), { target: { value: " cache.internal " } });
  fireEvent.change(within(form).getByPlaceholderText("6379"), { target: { value: "6380" } });
  fireEvent.click(within(form).getByRole("button", { name: "Add connection" }));
  await waitFor(() => expect(api.sent.at(-1)?.body?.kind).toBe("redis"));
  expect(api.sent.at(-1)!.body.config).toEqual({ host: "cache.internal", port: 6380 });
});

test("editing keeps the stored secret unless a new one is typed; removing says who depends on it", async () => {
  const api = connectionsApi();
  fakeApi({ extra: api.handlers });
  renderApp("/connections");
  fireEvent.click(await screen.findByText("Ledger DB"));
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: /Edit settings/ }));
  const form = screen.getByRole("dialog", { name: "PostgreSQL database" });
  expect((within(form).getByPlaceholderText("Stored. Leave empty to keep it.") as HTMLInputElement).value).toBe("");
  fireEvent.click(within(form).getByRole("button", { name: "Save changes" }));
  await waitFor(() => expect(api.sent.at(-1)).toMatchObject({ method: "PATCH", path: "/api/connections/c-db" }));
  // Nothing changed: no settings sent, so none can overwrite a change made meanwhile.
  expect(api.sent.at(-1)!.body).toEqual({ name: "Ledger DB", kind: "postgres", config: {}, secret: "" });

  fireEvent.click(within(await screen.findByRole("dialog", { name: "Ledger DB" })).getByRole("button", { name: /Remove/ }));
  const confirm = screen.getByRole("dialog", { name: "Remove “Ledger DB”?" });
  expect(confirm.textContent).toContain("2 agents use it.");
  fireEvent.click(within(confirm).getByRole("button", { name: "Remove" }));
  await waitFor(() => expect(screen.queryByText("Ledger DB")).toBeNull());
  expect(api.sent.at(-1)).toMatchObject({ method: "DELETE", path: "/api/connections/c-db" });
});

test("an admin says whether an API's calls are safe to repeat, and can clear it again", async () => {
  const api = connectionsApi();
  fakeApi({ extra: api.handlers });
  renderApp("/connections");
  fireEvent.click(await screen.findByText("Bank portal"));
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: /Edit settings/ }));
  let form = screen.getByRole("dialog", { name: "REST API" });
  const retries = within(form).getByRole("combobox") as HTMLSelectElement;
  expect(retries.disabled).toBe(false);
  expect(within(form).getByRole("option", { name: "Not set" })).toBeTruthy();
  expect(form.textContent).toContain("What this API does when the same call reaches it twice.");
  fireEvent.change(retries, { target: { value: "idempotency-key" } });
  fireEvent.change(within(form).getByPlaceholderText("Idempotency-Key"), { target: { value: " X-Request-Id " } });
  // Not a preset picker: choosing does not rename the connection.
  expect((within(form).getByPlaceholderText("How it is listed, e.g. SAP ERP ledger") as HTMLInputElement).value).toBe("Bank portal");
  fireEvent.click(within(form).getByRole("button", { name: "Save changes" }));
  await waitFor(() => expect(api.sent.at(-1)).toMatchObject({ method: "PATCH", path: "/api/connections/c-api" }));
  expect(api.sent.at(-1)!.body.config).toEqual({ retries: "idempotency-key", idempotencyHeader: "X-Request-Id" });

  // The drawer says it in words.
  const drawer = await screen.findByRole("dialog", { name: "Bank portal" });
  expect(drawer.textContent).toContain("It honours an idempotency key (POST and PATCH too)");
  fireEvent.click(within(drawer).getByRole("button", { name: /Edit settings/ }));
  form = screen.getByRole("dialog", { name: "REST API" });
  fireEvent.change(within(form).getByPlaceholderText("Idempotency-Key"), { target: { value: "" } });
  fireEvent.click(within(form).getByRole("button", { name: "Save changes" }));
  // Emptied: sent as null, so it is removed rather than kept.
  await waitFor(() => expect(api.sent.at(-1)!.body.config).toEqual({ idempotencyHeader: null }));
});

test("a builder allowed to manage connections sees the repeat settings but cannot change them, and does not send them", async () => {
  const bob: Me = { ...ANN, is_owner: false, role: "builder", permissions: ["manage_connections"], can_manage_members: false, can_publish: false };
  const keyed = conn({ id: "c-api", name: "Bank portal", kind: "http", has_secret: false,
                       config: { baseUrl: "https://bank.example/v1", retries: "idempotency-key" } });
  const api = connectionsApi({ conns: [keyed, CONNS[3]!] });
  fakeApi({ me: bob, extra: api.handlers });
  renderApp("/connections");
  fireEvent.click(await screen.findByText("Bank portal"));
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: /Edit settings/ }));
  const form = screen.getByRole("dialog", { name: "REST API" });
  expect((within(form).getByRole("combobox") as HTMLSelectElement).disabled).toBe(true);
  expect((within(form).getByPlaceholderText("Idempotency-Key") as HTMLInputElement).disabled).toBe(true);
  expect(within(form).getAllByText("Set by a workspace owner or admin.")).toHaveLength(2);
  fireEvent.change(within(form).getByPlaceholderText("https://api.example.com/v1"), { target: { value: "https://bank.example/v2" } });
  fireEvent.click(within(form).getByRole("button", { name: "Save changes" }));
  await waitFor(() => expect(api.sent.at(-1)).toMatchObject({ method: "PATCH", path: "/api/connections/c-api" }));
  expect(api.sent.at(-1)!.body.config).toEqual({ baseUrl: "https://bank.example/v2" });
});

test("the workspace AI key cannot be removed, and the refusal says why", async () => {
  fakeApi({ extra: connectionsApi().handlers });
  renderApp("/connections");
  await screen.findByText("Ledger DB");
  fireEvent.click(screen.getByText("Gemini", { selector: ".cx-name b" }));
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: /Remove/ }));
  const confirm = screen.getByRole("dialog", { name: "Remove “Gemini”?" });
  fireEvent.click(within(confirm).getByRole("button", { name: "Remove" }));
  expect((await within(confirm).findByRole("alert")).textContent).toContain("This is the workspace AI key.");
});

test("the workspace AI key card: what is in use, and test-and-save", async () => {
  const api = connectionsApi();
  fakeApi({ extra: api.handlers });
  renderApp("/connections");
  const card = await screen.findByRole("region", { name: /Workspace AI key/ });
  expect(card.textContent).toContain("In use: Google Gemini · Gemini · gemini-2.5-pro");
  const save = within(card).getByRole("button", { name: "Test and save" }) as HTMLButtonElement;
  expect(save.disabled).toBe(true); // already the one in use
  fireEvent.change(within(card).getByLabelText("Workspace AI key"), { target: { value: "c-ant" } });
  fireEvent.click(save);
  expect((await within(card).findByRole("status")).textContent).toBe("Saved. Anthropic (Claude) answered on claude-sonnet-5-5");
  expect(api.sent.at(-1)).toEqual({ method: "PUT", path: "/api/workspace/ai-key", body: { value: "c-ant" } });
});

test("a key that does not work is not saved, and the card says so", async () => {
  fakeApi({ extra: connectionsApi({ keyFails: true }).handlers });
  renderApp("/connections");
  const card = await screen.findByRole("region", { name: /Workspace AI key/ });
  fireEvent.change(within(card).getByLabelText("Workspace AI key"), { target: { value: "c-ant" } });
  fireEvent.click(within(card).getByRole("button", { name: "Test and save" }));
  expect((await within(card).findByRole("status")).textContent).toBe(
    "Not saved: the key did not work. Anthropic is unavailable right now.",
  );
});

test("members do not see the workspace AI key; with no model key, they are told to add one", async () => {
  const bob: Me = { ...ANN, is_owner: false, role: "builder", permissions: [], can_manage_members: false, can_publish: false };
  const { calls } = fakeApi({ me: bob, extra: connectionsApi({ conns: [CONNS[0]!] }).handlers });
  renderApp("/connections");
  await screen.findByText("Ledger DB");
  expect(screen.queryByRole("region", { name: /Workspace AI key/ })).toBeNull();
  expect(calls.some((c) => c.includes("/api/workspace/ai-key"))).toBe(false);
  expect(screen.getByRole("status").textContent).toContain("No AI model key yet");
  // Only someone who may manage connections is offered to add it.
  expect(screen.queryByRole("button", { name: "Add the key" })).toBeNull();
});

test("members without the permission use and test connections, but are not offered to change them", async () => {
  const bob: Me = { ...ANN, is_owner: false, role: "builder", permissions: [], can_manage_members: false, can_publish: false };
  fakeApi({ me: bob, extra: connectionsApi().handlers });
  renderApp("/connections?add=jira");
  fireEvent.click(await screen.findByText("Ledger DB"));
  expect(screen.getByRole("note").textContent).toContain("The workspace owner and admins add and change connections.");
  expect(screen.queryByRole("button", { name: "+ Add connection" })).toBeNull();
  const drawer = screen.getByRole("dialog"); // the drawer only: ?add= opened no form
  expect(within(drawer).getByRole("button", { name: /Test/ })).toBeTruthy();
  expect(within(drawer).queryByRole("button", { name: /Edit settings|Remove/ })).toBeNull();
  expect(drawer.textContent).toContain("Only the workspace owner and admins can change this connection.");
});

test("?add= opens that kind's form once, and Usage's link lands here; the rail has it", async () => {
  fakeApi({ extra: connectionsApi().handlers });
  renderApp("/connections?add=gemini");
  // Gemini is one per workspace: the existing one opens for editing.
  const form = await screen.findByRole("dialog", { name: "Google Gemini" });
  expect(form.textContent).toContain("Edit connection");
  const studio = screen.getByRole("group", { name: "Studio" });
  expect(within(studio).getAllByRole("link").map((a) => a.getAttribute("href"))).toEqual(["/agents", "/skills", "/connections", "/sandbox"]);
});
