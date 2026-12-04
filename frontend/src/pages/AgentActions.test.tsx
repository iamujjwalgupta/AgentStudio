import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import type { AgentRow, AgentSummary } from "@/api/client";
import { AGENTS, listApi, row } from "@/test/agents";
import { ANN, fakeApi, renderApp } from "@/test/renderApp";

// The quick look, retire and restore on the Agents list.

const SUMMARY: AgentSummary = {
  agent: {
    id: "a1",
    name: "Invoice matcher",
    description: "Matches invoices to POs",
    archetype: "analyst",
    status: "published",
    published_ver: 1,
    next_run_at: "2026-12-03T09:00:00Z",
    schedule_caveat: "",
    owner_name: "Ann Lee",
    updated_at: "2026-12-01T10:00:00Z",
    domain: "Automobile · P2P (Vendor Payment Excise)",
    trigger: { type: "schedule", schedule: "every working day at 14:30" },
    steps: 3,
    inputs: ["Bank file"],
  },
  tools: [
    { id: "sql_query", label: "Query a database", risk: "low", gate: "auto" },
    { id: "post_message", label: "Post to Slack", risk: "medium", gate: "approval" },
  ],
  sources: [{ name: "Ledger DB", kind: "postgres" }],
  skills: [
    { label: "Matching rules", status: "active" },
    { label: "Old rules", status: "retired" },
  ],
  runs: [{ id: "r1", status: "completed", trigger: "manual", started_at: "2026-12-02T08:30:00Z", ended_at: null, cost: 0 }],
  runCount: 4,
};

const rowOf = (text: string) => within(screen.getByRole("table")).getByText(text).closest("[role=row]") as HTMLElement;
const peek = () => screen.queryByRole("dialog", { name: "Agent quick look" });

test("clicking a row opens the quick look; Escape closes it", async () => {
  const { calls } = fakeApi({ extra: { ...listApi(), "GET /api/agents/a1/summary": () => ({ body: SUMMARY }) } });
  renderApp("/agents");
  // A click on the row itself, not on its link.
  fireEvent.click((await screen.findByText("Matches invoices to POs")).closest("[role=row]")!);
  const panel = await screen.findByRole("dialog", { name: "Agent quick look" });
  await within(panel).findByRole("heading", { name: "Invoice matcher" });
  expect(calls).toContain("GET /api/agents/a1/summary");
  expect(within(panel).getByText(/^every working day at 14:30 · next /)).toBeTruthy();
  expect(within(panel).getByText("Ann Lee")).toBeTruthy();
  // Each tool's gate as it really behaves: Slack posts wait for approval.
  expect(within(panel).getByText("Query a database").querySelector(".al-gate")?.textContent).toContain("automatic");
  expect(within(panel).getByText("Post to Slack").querySelector(".al-gate")?.textContent).toContain("needs approval");
  expect(within(panel).getByText("Ledger DB · Matching rules, Old rules (retired)")).toBeTruthy();
  expect(within(panel).getByText("Asks for: Bank file")).toBeTruthy();
  expect(within(panel).getByText("Recent runs (4)")).toBeTruthy();
  expect(within(panel).getByRole("link", { name: /Succeeded/ }).getAttribute("href")).toBe("/runs/r1");
  expect(within(panel).getByRole("link", { name: /Chat/ }).getAttribute("href")).toBe("http://localhost:3000/agents/a1/chat",);
  expect(rowOf("Matches invoices to POs").classList.contains("peeked")).toBe(true);
  fireEvent.keyDown(window, { key: "Escape" });
  await waitFor(() => expect(peek()).toBeNull());
});

test("the eye button opens the quick look; a link in the row does not", async () => {
  const { calls } = fakeApi({
    extra: { ...listApi(), "GET /api/agents/a2/summary": () => ({ status: 404, body: { detail: "Not found" } }) },
  });
  renderApp("/agents");
  // The name is a link to the agent's page, not a way to open the quick look.
  expect((await screen.findByRole("link", { name: "Close checker" })).getAttribute("href")).toBe("/agents/a2");
  expect(peek()).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Quick look at Close checker" }));
  const panel = await screen.findByRole("dialog", { name: "Agent quick look" });
  expect(await within(panel).findByText("Not found")).toBeTruthy();
  expect(calls).toContain("GET /api/agents/a2/summary");
  fireEvent.click(within(panel).getByRole("button", { name: "Close quick look" }));
  expect(peek()).toBeNull();
});

test("retire asks first, then retires and re-reads the list", async () => {
  let agents: AgentRow[] = AGENTS;
  const posted: unknown[] = [];
  fakeApi({
    extra: {
      "GET /api/agents/list": (init, url) => listApi(agents)["GET /api/agents/list"](init, url),
      "POST /api/agents/a1/retire": (init) => {
        posted.push(JSON.parse(String(init?.body)));
        agents = agents.map((a) => (a.id === "a1" ? { ...a, status: "retired" } : a));
        return { body: { ok: true, status: "retired" } };
      },
    },
  });
  renderApp("/agents");
  fireEvent.click(await screen.findByRole("button", { name: "More actions for Invoice matcher" }));
  fireEvent.click(screen.getByRole("menuitem", { name: "Retire" }));
  const dialog = screen.getByRole("dialog", { name: "Retire “Invoice matcher”?" });
  expect(dialog?.textContent).toContain("Every version, run and approval it produced is kept");
  // Cancel does nothing.
  fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(posted).toEqual([]);

  fireEvent.click(screen.getByRole("button", { name: "More actions for Invoice matcher" }));
  fireEvent.click(screen.getByRole("menuitem", { name: "Retire" }));
  fireEvent.click(screen.getByRole("button", { name: "Retire agent" }));
  expect((await screen.findByRole("status")).textContent).toContain("Retired “Invoice matcher”. It no longer runs");
  expect(posted).toEqual([{ action: "retire" }]);
  expect(screen.queryByRole("dialog")).toBeNull();
  // The list was read again: the row now says Retired and offers no chat.
  await waitFor(() => expect(within(rowOf("Matches invoices to POs")).getByText("Retired")).toBeTruthy());
  expect(within(rowOf("Matches invoices to POs")).queryByRole("link", { name: /Chat/ })).toBeNull();
});

test("restore says when it runs next and passes on the schedule caveat", async () => {
  fakeApi({
    extra: {
      ...listApi([row({ id: "a9", name: "Weekly report", status: "retired", published_ver: 2 })]),
      "POST /api/agents/a9/retire": () => ({
        body: {
          ok: true,
          status: "published",
          schedule: {
            schedule: { freq: "weekly", time: "09:00", weekday: 1 },
            caveat: "this agent asks for 1 input at run time",
            next: "2026-12-07T03:30:00Z",
            description: "Every Monday at 09:00 Asia/Kolkata",
          },
        },
      }),
    },
  });
  renderApp("/agents");
  fireEvent.click(await screen.findByRole("button", { name: "More actions for Weekly report" }));
  // Restoring needs no confirmation: nothing is lost either way.
  fireEvent.click(screen.getByRole("menuitem", { name: "Restore" }));
  const note = await screen.findByRole("status");
  expect(note?.textContent).toContain("Restored “Weekly report”: it is live again.");
  expect(note?.textContent).toContain("(Every Monday at 09:00 Asia/Kolkata)");
  expect(note?.textContent).toContain("Note: this agent asks for 1 input at run time.");
  fireEvent.click(within(note).getByRole("button", { name: "Dismiss" }));
  expect(screen.queryByRole("status")).toBeNull();
});

test("people who cannot publish see restore disabled, with the reason", async () => {
  const builder = { ...ANN, role: "builder", is_owner: false, can_publish: false, permissions: [] };
  fakeApi({ me: builder, extra: listApi([row({ id: "a9", name: "Weekly report", status: "retired" })]) });
  renderApp("/agents");
  fireEvent.click(await screen.findByRole("button", { name: "More actions for Weekly report" }));
  expect((screen.getByRole("menuitem", { name: "Restore" })) as HTMLButtonElement).toHaveProperty("disabled", true);
  expect(screen.getByText("Only the owner or an admin can restore, as it goes live again")).toBeTruthy();
  // A click anywhere else closes the menu.
  fireEvent.click(document.body);
  expect(screen.queryByRole("menu")).toBeNull();
});

test("a refusal from the server is shown in the dialog, which stays open", async () => {
  fakeApi({
    extra: {
      ...listApi(),
      "POST /api/agents/a2/retire": () => ({ status: 409, body: { detail: "That agent is already retired." } }),
    },
  });
  renderApp("/agents");
  fireEvent.click(await screen.findByRole("button", { name: "More actions for Close checker" }));
  fireEvent.click(screen.getByRole("menuitem", { name: "Retire" }));
  fireEvent.click(screen.getByRole("button", { name: "Retire agent" }));
  const dialog = screen.getByRole("dialog", { name: "Retire “Close checker”?" });
  expect(await within(dialog).findByText("That agent is already retired.")).toBeTruthy();
});
