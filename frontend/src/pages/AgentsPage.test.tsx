import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import type { AgentListPage, AgentRow } from "@/api/client";
import { EMPTY_LIST, fakeApi, renderApp } from "@/test/renderApp";

const row = (over: Partial<AgentRow>): AgentRow => ({
  id: "a",
  name: "Agent",
  description: "",
  archetype: "analyst",
  status: "published",
  published_ver: 1,
  run_count: 0,
  domain: null,
  industry: null,
  process: null,
  process_name: null,
  next_run_at: null,
  schedule_caveat: "",
  last_run_at: null,
  last_run_status: null,
  pending_approvals: 0,
  owner_id: null,
  ...over,
});

const AGENTS: AgentRow[] = [
  row({
    id: "a1", name: "Invoice matcher", description: "Matches invoices to POs",
    domain: "Automobile · P2P (Vendor Payment Excise)", industry: "Automobile", process: "P2P",
    process_name: "Vendor Payment Excise", next_run_at: "2026-12-03T09:00:00Z", run_count: 4,
    last_run_at: "2026-12-02T08:30:00Z", last_run_status: "completed", pending_approvals: 2,
  }),
  row({ id: "a2", name: "Close checker", archetype: "sentinel", domain: "Retail · R2R (Period Close)", industry: "Retail", process: "R2R" }),
  row({ id: "a3", name: "Board notes", archetype: "author", status: "draft", published_ver: null, domain: "financial close" }),
];

const META: AgentListPage = {
  ...EMPTY_LIST,
  agents: [],
  total: 3,
  totalAll: 3,
  summary: { live: 2, drafts: 1, scheduled: 1, ranThisWeek: 1, awaiting: 1, retired: 0 },
  facets: {
    types: { analyst: 1, sentinel: 1, author: 1 },
    industries: [{ name: "Automobile", count: 1 }, { name: "Retail", count: 1 }],
    processes: [
      { code: "P2P", count: 1, live: 1, functions: ["Vendor Payment Excise"], industries: ["Automobile"] },
      { code: "R2R", count: 1, live: 1, functions: ["Period Close"], industries: ["Retail"] },
    ],
    otherProcess: 1,
  },
};

/** A fake list endpoint that filters and pages AGENTS the way the real one does (roughly). */
function listApi(all: AgentRow[] = AGENTS, opts: { totalOverride?: number } = {}) {
  return {
    "GET /api/agents/list": (_init: RequestInit | undefined, url: URL) => {
      const p = url.searchParams;
      if (p.get("meta") !== "0") return { body: META };
      let rows = all;
      const status = p.get("status") ?? "all";
      if (status !== "all") rows = rows.filter((a) => a.status === status);
      const type = p.get("archetype") ?? "all";
      if (type !== "all") rows = rows.filter((a) => a.archetype === type);
      const q = (p.get("q") ?? "").toLowerCase();
      if (q) rows = rows.filter((a) => `${a.name} ${a.description} ${a.domain ?? ""}`.toLowerCase().includes(q));
      if (p.get("process")) rows = rows.filter((a) => a.process === p.get("process"));
      const pageSize = Number(p.get("pageSize")) || 25;
      const total = opts.totalOverride ?? rows.length;
      const page = Math.min(Number(p.get("page")) || 1, Math.max(1, Math.ceil(total / pageSize)));
      return { body: { agents: rows, total, totalAll: all.length, retiredCount: 0, page, pageSize } };
    },
  };
}

const listCalls = (calls: string[]) =>
  calls.filter((c) => c.startsWith("GET /api/agents/list") && c.includes("meta=0")).map((c) => new URL(c.slice(4), "http://x").searchParams);

test("home opens the Agents list, with the summary, rows and links into the current app", async () => {
  fakeApi({ extra: listApi() });
  const app = renderApp("/");
  expect(await screen.findByText("Invoice matcher")).toBeTruthy();
  expect(app.location()).toBe("/agents");

  const stats = screen.getByRole("group", { name: "Agent summary" });
  expect(within(stats).getAllByRole("button").map((b) => b.textContent)).toEqual([
    "2Live", "1Drafts", "1Scheduled", "1Ran this week", "1Waiting for approval",
  ]);

  const invoice = screen.getByText("Invoice matcher").closest("[role=row]") as HTMLElement;
  expect(within(invoice).getByText("Automobile")).toBeTruthy();
  expect(within(invoice).getByText("P2P").getAttribute("title")).toBe("P2P — Vendor Payment Excise");
  expect(within(invoice).getByText("v1 live")).toBeTruthy();
  expect(within(invoice).getByText("2 waiting").getAttribute("href")).toBe("http://localhost:3000/approvals");
  expect(within(invoice).getByText(/^next /).textContent).toBe("next Thu 03 Dec, 14:30"); // Asia/Kolkata
  expect(screen.getByText("Invoice matcher").getAttribute("href")).toBe("http://localhost:3000/agents/a1");
  expect(within(invoice).getByText("Chat").closest("a")!.getAttribute("href")).toBe("http://localhost:3000/agents/a1/chat");

  const notes = screen.getByText("Board notes").closest("[role=row]") as HTMLElement;
  expect(within(notes).getByText("Draft")).toBeTruthy();
  expect(within(notes).getByText("financial close")).toBeTruthy();
  expect(screen.getByText("3 agents")).toBeTruthy();
});

test("a summary number filters the list, shows as a chip and goes into the address", async () => {
  const { calls } = fakeApi({ extra: listApi() });
  const app = renderApp("/agents");
  await screen.findByText("Invoice matcher");
  const drafts = () => within(screen.getByRole("group", { name: "Agent summary" })).getByRole("button", { name: /Drafts/ });
  fireEvent.click(drafts());
  await waitFor(() => expect(screen.queryByText("Invoice matcher")).toBeNull());
  expect(screen.getByText("Board notes")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Remove filter Drafts" })).toBeTruthy();
  expect(screen.getByText(/1 agent/).textContent).toContain("of 3");
  expect(app.location()).toBe("/agents");
  expect(listCalls(calls).at(-1)!.get("status")).toBe("draft");
  expect(drafts().getAttribute("aria-pressed")).toBe("true");
  // Pressing it again shows everything.
  fireEvent.click(drafts());
  expect(await screen.findByText("Invoice matcher")).toBeTruthy();
});

test("search waits for typing to pause, then asks once", async () => {
  const { calls } = fakeApi({ extra: listApi() });
  renderApp("/agents");
  await screen.findByText("Invoice matcher");
  const box = screen.getByLabelText("Search agents");
  for (const v of ["c", "cl", "clo", "close"]) fireEvent.change(box, { target: { value: v } });
  await waitFor(() => expect(screen.queryByText("Invoice matcher")).toBeNull());
  expect(screen.getByText("Close checker")).toBeTruthy();
  const searched = listCalls(calls).map((p) => p.get("q")).filter(Boolean);
  expect(searched).toEqual(["close"]);
});

test("filters restore from the address", async () => {
  const { calls } = fakeApi({ extra: listApi() });
  renderApp("/agents?status=draft&q=board&sort=name");
  expect(await screen.findByText("Board notes")).toBeTruthy();
  expect((screen.getByLabelText("Search agents") as HTMLInputElement).value).toBe("board");
  expect((screen.getByLabelText("Sort") as HTMLSelectElement).value).toBe("name");
  const p = listCalls(calls)[0]!;
  expect([p.get("status"), p.get("q"), p.get("sort")]).toEqual(["draft", "board", "name"]);
});

test("type chips and clearing every filter", async () => {
  fakeApi({ extra: listApi() });
  renderApp("/agents");
  await screen.findByText("Invoice matcher");
  fireEvent.click(screen.getByRole("button", { name: /^Sentinel/ }));
  await waitFor(() => expect(screen.queryByText("Invoice matcher")).toBeNull());
  expect(screen.getByText("Close checker")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Clear all" }));
  expect(await screen.findByText("Invoice matcher")).toBeTruthy();
});

test("a search with no results offers to clear the filters", async () => {
  fakeApi({ extra: listApi() });
  renderApp("/agents?q=nothing-like-this");
  expect(await screen.findByText("Nothing matches")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Clear all filters" }));
  expect(await screen.findByText("Invoice matcher")).toBeTruthy();
});

test("an empty workspace says how to start", async () => {
  fakeApi();
  renderApp("/agents");
  expect(await screen.findByText("Nothing here yet")).toBeTruthy();
  expect(screen.getAllByText("New agent")[0]!.getAttribute("href")).toBe("http://localhost:3000/agents/new");
});

test("paging asks for the next page and keeps it in the address", async () => {
  const { calls } = fakeApi({ extra: listApi(AGENTS, { totalOverride: 60 }) });
  renderApp("/agents");
  await screen.findByText("Invoice matcher");
  expect(screen.getByText(/page 1 of 3/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Next page" }));
  await waitFor(() => expect(listCalls(calls).at(-1)!.get("page")).toBe("2"));
  expect(await screen.findByText(/page 2 of 3/)).toBeTruthy();
});

test("browse by cycle, then open a cycle as a filter", async () => {
  const { calls } = fakeApi({ extra: listApi() });
  renderApp("/agents");
  await screen.findByText("Invoice matcher");
  fireEvent.click(screen.getByRole("button", { name: /Browse by cycle/ }));
  const tile = screen.getByTitle("Show the 1 R2R agents");
  expect(tile.textContent).toContain("Period Close");
  fireEvent.click(tile);
  await waitFor(() => expect(listCalls(calls).at(-1)!.get("process")).toBe("R2R"));
  expect(await screen.findByText("Close checker")).toBeTruthy();
  expect(screen.queryByText("Invoice matcher")).toBeNull();
});

test("the grid view shows cards and is remembered", async () => {
  fakeApi({ extra: listApi() });
  renderApp("/agents");
  await screen.findByText("Invoice matcher");
  fireEvent.click(screen.getByRole("button", { name: "Grid" }));
  expect(document.querySelectorAll(".al-card").length).toBe(3);
  expect(localStorage.getItem("agent-studio.agents.view")).toBe("grid");
  localStorage.removeItem("agent-studio.agents.view");
});

test("a failure to load says so and offers to try again", async () => {
  fakeApi({ extra: { "GET /api/agents/list": () => ({ status: 500, body: { detail: "Database unavailable" } }) } });
  renderApp("/agents");
  expect((await screen.findByRole("alert")).textContent).toContain("Agents could not be loaded: Database unavailable");
  expect(screen.getByRole("button", { name: "Try again" })).toBeTruthy();
});
