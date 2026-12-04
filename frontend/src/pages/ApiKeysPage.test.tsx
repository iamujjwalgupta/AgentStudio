/**
 * @vitest-environment-options {"url": "http://localhost:5190/"}
 * At the new app's address (5190), where its links and examples must point; jsdom's
 * default address (3000) was the Next.js app's.
 */
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import type { ApiKeyAgent, ApiKeyRow, Me } from "@/api/client";
import { ANN, fakeApi, renderApp } from "@/test/renderApp";

const iso = (msAgo: number) => new Date(Date.now() - msAgo).toISOString();
const AGENTS: ApiKeyAgent[] = [
  { id: "a-1", name: "Close checker", status: "draft", published_ver: null },
  { id: "a-2", name: "Invoice matcher", status: "published", published_ver: 3 },
];
const KEYS: ApiKeyRow[] = [
  { id: "k-1", name: "ERP integration", prefix: "as_live_AbCd", agent_ids: null, created_by_name: "Ann Lee",
    created_at: iso(40 * 864e5), last_used_at: iso(5 * 60_000), revoked_at: null, runs: 12 },
  { id: "k-2", name: "Bank feed", prefix: "as_live_EfGh", agent_ids: ["a-2"], created_by_name: "Ann Lee",
    created_at: iso(10 * 864e5), last_used_at: null, revoked_at: null, runs: 0 },
  { id: "k-3", name: "Two agents", prefix: "as_live_IjKl", agent_ids: ["a-1", "gone"], created_by_name: "Ada King",
    created_at: iso(9 * 864e5), last_used_at: iso(3 * 3600_000), revoked_at: null, runs: 1 },
  { id: "k-4", name: "Old script", prefix: "as_live_MnOp", agent_ids: null, created_by_name: "Ann Lee",
    created_at: iso(90 * 864e5), last_used_at: null, revoked_at: iso(30 * 864e5), runs: 4 },
];

function keysApi(keys = KEYS) {
  let current = [...keys];
  const sent: unknown[] = [];
  return {
    sent,
    handlers: {
      "GET /api/api-keys": () => ({ body: { keys: current, agents: AGENTS } }),
      "POST /api/api-keys": (init: RequestInit | undefined) => {
        const body = JSON.parse(String(init?.body));
        sent.push(body);
        if (body.name === "Taken") return { status: 400, body: { detail: "Choose at least one agent, or allow all agents." } };
        return { body: { id: "k-9", name: body.name.trim(), prefix: "as_live_QrSt", key: "as_live_QrStSECRET", agentIds: body.agentIds } };
      },
      "DELETE /api/api-keys/k-2": () => {
        sent.push("DELETE k-2");
        current = current.map((k) => (k.id === "k-2" ? { ...k, revoked_at: new Date().toISOString() } : k));
        return { body: { ok: true } };
      },
    },
  };
}

const rowOf = (name: string) => screen.getByText(name).closest("[role=row]") as HTMLElement;

test("each key says what it may run, when it was last used and by whom it was made", async () => {
  fakeApi({ extra: keysApi().handlers });
  renderApp("/api-keys");
  await screen.findByText("ERP integration");

  const erp = rowOf("ERP integration");
  expect(erp.textContent).toContain("as_live_AbCd…");
  expect(erp.textContent).toContain("All agents");
  expect(erp.textContent).toContain("5 minutes ago12 runs");
  expect(erp.textContent).toContain("Ann Lee");
  expect(rowOf("Bank feed").textContent).toContain("Invoice matcher");
  expect(rowOf("Bank feed").textContent).toContain("Never");
  expect(rowOf("Two agents").textContent).toContain("2 agents");
  expect(within(rowOf("Two agents")).getByText("2 agents").getAttribute("title")).toBe("Close checker, A removed agent");
  expect(rowOf("Two agents").textContent).toContain("3 hours ago1 run");

  const old = rowOf("Old script");
  expect(old.classList.contains("ak-revoked")).toBe(true);
  expect(old.textContent).toContain("Revoked");
  expect(within(old).queryByRole("button", { name: "Revoke" })).toBeNull();
  expect(screen.getByText(/Lost a key\?/)).toBeTruthy();
});

test("the examples call a published agent at this app's address", async () => {
  fakeApi({ extra: keysApi().handlers });
  renderApp("/api-keys");
  await screen.findByText("ERP integration");
  expect(window.location.origin).toBe("http://localhost:5190");
  const pre = document.querySelector(".ak-ex pre")!;
  expect(pre.textContent).toContain('Invoke-RestMethod -Method Post -Uri "http://localhost:5190/api/v1/agents/a-2/invoke?wait=true"');
  fireEvent.click(screen.getByRole("tab", { name: "curl" }));
  expect(document.querySelector(".ak-ex pre")!.textContent).toContain('-H "Authorization: Bearer as_live_…your key…"');
});

test("creating a key for chosen agents shows the key once, with a call to try", async () => {
  const api = keysApi();
  fakeApi({ extra: api.handlers });
  renderApp("/api-keys");
  fireEvent.click((await screen.findAllByRole("button", { name: "+ Create key" }))[0]!);
  const dialog = screen.getByRole("dialog");
  const create = within(dialog).getByRole("button", { name: "Create key" }) as HTMLButtonElement;
  expect(create.disabled).toBe(true);
  expect(dialog.textContent).toContain("Give the key a name to continue.");

  fireEvent.change(within(dialog).getByPlaceholderText("e.g. ERP integration"), { target: { value: "Payroll sync" } });
  fireEvent.click(within(dialog).getByRole("radio", { name: /Only the agents I choose/ }));
  expect(dialog.textContent).toContain("Tick at least one agent to continue.");
  expect(within(dialog).getByText("Not published")).toBeTruthy();
  fireEvent.click(within(dialog).getByRole("checkbox", { name: /Close checker/ }));
  fireEvent.click(create);

  expect(await within(dialog).findByText("“Payroll sync” is ready")).toBeTruthy();
  expect(api.sent).toEqual([{ name: "Payroll sync", agentIds: ["a-1"] }]);
  expect(within(dialog).getByText("as_live_QrStSECRET")).toBeTruthy();
  expect(dialog.textContent).toContain("Anyone who has it can run these agents");
  // Only a draft is allowed, so the example says to publish it first.
  expect(dialog.textContent).toContain("Try it: this runs Close checker (publish it first, or the call is refused)");
  expect(dialog.querySelector("pre")!.textContent).toContain("Bearer as_live_QrStSECRET");
  // Clicking outside does not lose a key that is only shown once.
  fireEvent.mouseDown(document.querySelector(".modal-back")!);
  expect(screen.getByRole("dialog")).toBeTruthy();
  fireEvent.click(within(dialog).getByRole("button", { name: "Done" }));
  expect(screen.queryByRole("dialog")).toBeNull();
});

test("a refusal shows in the dialog", async () => {
  fakeApi({ extra: keysApi().handlers });
  renderApp("/api-keys");
  fireEvent.click((await screen.findAllByRole("button", { name: "+ Create key" }))[0]!);
  const dialog = screen.getByRole("dialog");
  fireEvent.change(within(dialog).getByPlaceholderText("e.g. ERP integration"), { target: { value: "Taken" } });
  fireEvent.click(within(dialog).getByRole("button", { name: "Create key" }));
  expect((await within(dialog).findByRole("alert")).textContent).toBe("Choose at least one agent, or allow all agents.");
});

test("revoking a key", async () => {
  const api = keysApi();
  fakeApi({ extra: api.handlers });
  renderApp("/api-keys");
  await screen.findByText("Bank feed");
  fireEvent.click(within(rowOf("Bank feed")).getByRole("button", { name: "Revoke" }));
  const dialog = screen.getByRole("dialog", { name: "Revoke “Bank feed”?" });
  expect(dialog.textContent).toContain("Any application using as_live_EfGh… stops working straight away.");
  fireEvent.click(within(dialog).getByRole("button", { name: "Revoke key" }));
  expect(await screen.findByText("Revoked “Bank feed”. Calls with it now fail.")).toBeTruthy();
  await waitFor(() => expect(rowOf("Bank feed").classList.contains("ak-revoked")).toBe(true));
  expect(api.sent).toEqual(["DELETE k-2"]);
});

test("no keys yet", async () => {
  fakeApi({ extra: keysApi([]).handlers });
  renderApp("/api-keys");
  expect(await screen.findByText("No keys yet")).toBeTruthy();
  expect(screen.queryByText(/Lost a key\?/)).toBeNull();
});

test("someone who is not an admin is told who to ask, and nothing is fetched", async () => {
  const bob: Me = { ...ANN, is_owner: false, role: "builder", permissions: [], can_manage_members: false, can_publish: false };
  const { calls } = fakeApi({ me: bob, extra: keysApi().handlers });
  renderApp("/api-keys");
  expect(
    await screen.findByText("Only workspace admins can create and revoke API keys. Ask an admin of Acme Finance if an application needs one."),
  ).toBeTruthy();
  expect(calls.some((c) => c.includes("/api/api-keys"))).toBe(false);
  expect(screen.queryByRole("link", { name: "API keys" })).toBeNull();
});
