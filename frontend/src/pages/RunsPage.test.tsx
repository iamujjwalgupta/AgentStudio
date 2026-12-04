import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import type { RunListPage, RunRow, RunSummary } from "@/api/client";
import { fakeApi, renderApp } from "@/test/renderApp";

const MIN = 60_000;
const iso = (msAgo: number) => new Date(Date.now() - msAgo).toISOString();

const run = (over: Partial<RunRow>): RunRow => ({
  id: "r1",
  status: "completed",
  trigger: "manual",
  trigger_kind: "manual",
  started_at: iso(10 * MIN),
  ended_at: iso(10 * MIN - 95_000),
  input: "Check this week's payment run",
  version: 3,
  agent_id: "a1",
  agent_name: "Invoice matcher",
  started_by_name: "Ann Lee",
  cost_usd: 0.0123,
  tokens: 15_400,
  dry_run: false,
  parent_run_id: null,
  steps: 4,
  waiting: 0,
  stuck: false,
  ...over,
});

const SUMMARY: RunSummary = {
  total: 4, running: 1, stuck: 1, waiting: 1, failed: 0, rejected: 0, completed: 1, cost: 1.5, avg_seconds: 95,
  agents: [{ id: "a1", name: "Invoice matcher", n: 3 }, { id: "a2", name: "Close checker", n: 1 }],
};

const ROWS: RunRow[] = [
  run({ id: "r1" }),
  run({ id: "r2", status: "running", ended_at: null, started_at: iso(2 * MIN), agent_name: "Close checker", agent_id: "a2",
        trigger: "schedule", trigger_kind: "schedule", input: "", cost_usd: 0, tokens: 0, steps: 1 }),
  run({ id: "r3", status: "running", stuck: true, ended_at: null, started_at: iso(45 * MIN), trigger: "swarm:child",
        trigger_kind: "team", version: 2 }),
  run({ id: "r4", status: "awaiting_approval", waiting: 2, ended_at: null }),
];

/** The list endpoint; records each request's filters. */
function runsApi(rows: RunRow[] = ROWS, summary: RunSummary = SUMMARY) {
  const asked: URLSearchParams[] = [];
  return {
    asked,
    handlers: {
      "GET /api/runs/list": (_init: RequestInit | undefined, url: URL) => {
        asked.push(url.searchParams);
        const page: RunListPage = { runs: rows, total: rows.length, page: 1, pageSize: 25, summary, timezone: "UTC" };
        return { body: page };
      },
    },
  };
}

const rowOf = (text: string) => screen.getAllByText(text)[0]!.closest("[role=row]") as HTMLElement;

test("each run says what happened, when, how it started, how long it took and what it cost", async () => {
  fakeApi({ extra: runsApi().handlers });
  renderApp("/runs");
  await screen.findAllByText("Check this week's payment run");

  const r1 = rowOf("Invoice matcher");
  expect(within(r1).getByText("Invoice matcher").getAttribute("href")).toBe("/runs/r1");
  expect(r1.textContent).toContain("Succeeded");
  expect(r1.textContent).toContain("10 min ago");
  expect(r1.textContent).toContain("ManualAnn Lee");
  expect(r1.textContent).toContain("1m 35s4 steps");
  expect(r1.textContent).toContain("$0.0115.4k tokens");

  const r2 = rowOf("Close checker");
  expect(r2.textContent).toContain("Running");
  expect(r2.textContent).toContain("so far");
  expect(r2.textContent).toContain("Scheduledv3");
  expect(within(r2).getByText("No task text — it ran from its instructions")).toBeTruthy();

  const r3 = screen.getAllByRole("row")[3]!;
  expect(r3.classList.contains("rn-stuck")).toBe(true);
  expect(r3.textContent).toContain("Stopped responding");
  expect(r3.textContent).toContain("Team (sub-agent)v2");

  const r4 = screen.getAllByRole("row")[4]!;
  expect(within(r4).getByText("2 waiting").getAttribute("href")).toBe("/approvals");

  const stats = screen.getByRole("group", { name: "Run summary" });
  expect(stats.textContent).toContain("1Stopped responding");
  expect(stats.textContent).toContain("$1.50Model cost, last 30 days · avg 1m 35s");
});

test("a summary number filters the list and goes into the address", async () => {
  const api = runsApi();
  fakeApi({ extra: api.handlers });
  const { location } = renderApp("/runs");
  await screen.findAllByText("Check this week's payment run");
  fireEvent.click(screen.getByRole("button", { name: /Failed/ }));
  await waitFor(() => expect(api.asked.at(-1)!.get("status")).toBe("failed"));
  expect(api.asked.at(-1)!.get("summary")).toBe("1");
  expect(location()).toBe("/runs");
  expect(screen.getByRole("button", { name: "Remove filter Failed" })).toBeTruthy();
  // Pressing it again shows everything.
  fireEvent.click(within(screen.getByRole("group", { name: "Run summary" })).getByRole("button", { name: /Failed/ }));
  await waitFor(() => expect(api.asked.at(-1)!.get("status")).toBe(""));
});

test("filters by agent, trigger, period and search", async () => {
  const api = runsApi();
  fakeApi({ extra: api.handlers });
  renderApp("/runs");
  await screen.findAllByText("Check this week's payment run");
  expect([...(screen.getByLabelText("Agent") as HTMLSelectElement).options].map((o) => o.textContent)).toEqual([
    "All agents",
    "Invoice matcher (3)",
    "Close checker (1)",
  ]);
  fireEvent.change(screen.getByLabelText("Agent"), { target: { value: "a2" } });
  fireEvent.change(screen.getByLabelText("Trigger"), { target: { value: "schedule" } });
  fireEvent.change(screen.getByLabelText("Period"), { target: { value: "7" } });
  fireEvent.change(screen.getByLabelText("Search runs"), { target: { value: "payment" } });
  await waitFor(() => expect(api.asked.at(-1)!.get("q")).toBe("payment"));
  const last = api.asked.at(-1)!;
  expect([last.get("agent"), last.get("trigger"), last.get("days"), last.get("page")]).toEqual(["a2", "schedule", "7", "1"]);
  expect(screen.getByRole("button", { name: "Remove filter Close checker" })).toBeTruthy();
  expect(screen.getByRole("button", { name: "Remove filter Scheduled" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Clear all" }));
  await waitFor(() => expect(api.asked.at(-1)!.get("agent")).toBe(""));
  expect(api.asked.at(-1)!.get("days")).toBe("7"); // the period is not a filter chip
});

test("filters come back from the address", async () => {
  const api = runsApi();
  fakeApi({ extra: api.handlers });
  renderApp("/runs?status=stuck&days=0&q=close&page=2");
  await screen.findAllByText("Check this week's payment run");
  const first = api.asked[0]!;
  expect([first.get("status"), first.get("days"), first.get("q"), first.get("page")]).toEqual(["stuck", "0", "close", "2"]);
  expect(screen.getByRole("button", { name: "Remove filter Stopped responding" })).toBeTruthy();
  expect((screen.getByLabelText("Search runs") as HTMLInputElement).value).toBe("close");
});

test("clicking a row opens the run's page", async () => {
  fakeApi({ extra: { ...runsApi([run({})]).handlers, "GET /api/runs/r1": () => ({ status: 404, body: { error: "Not found" } }) } });
  renderApp("/runs");
  fireEvent.click((await screen.findAllByText("Check this week's payment run"))[0]!);
  expect(await screen.findByText(/This run was not found/)).toBeTruthy();
});

test("while a run is going, the list is read again", async () => {
  const api = runsApi([run({ status: "running", ended_at: null })]);
  fakeApi({ extra: api.handlers });
  renderApp("/runs");
  await screen.findAllByText("Check this week's payment run");
  const before = api.asked.length;
  await waitFor(() => expect(api.asked.length).toBeGreaterThan(before), { timeout: 7000 });
}, 10_000);

test("nothing in the period, or nothing matching", async () => {
  const empty: RunSummary = { ...SUMMARY, total: 0, running: 0, stuck: 0, waiting: 0, completed: 0, cost: 0, avg_seconds: 0 };
  fakeApi({ extra: runsApi([], empty).handlers });
  renderApp("/runs");
  expect(await screen.findByText("No runs in this period")).toBeTruthy();
  const box = screen.getByText("No runs in this period").closest(".empty") as HTMLElement;
  expect(within(box).getByRole("link", { name: "Agents" }).getAttribute("href")).toBe("/agents");
  fireEvent.click(screen.getByRole("button", { name: /Failed/ }));
  expect(await screen.findByText("Nothing matches")).toBeTruthy();
});

test("completed runs whose outputs need review are counted, marked and can be listed alone", async () => {
  const rows = [run({ id: "r1", review_status: "needs_review" }), run({ id: "r5", review_status: "passed", input: "Another run" })];
  const api = runsApi(rows, { ...SUMMARY, completed: 2, needs_review: 1 });
  fakeApi({ extra: api.handlers });
  renderApp("/runs");
  await screen.findAllByText("Check this week's payment run");
  expect(within(rowOf("Check this week's payment run")).getByText("Completed – needs review")).toBeTruthy();
  expect(within(rowOf("Another run")).getByText("Succeeded")).toBeTruthy();
  fireEvent.click(within(screen.getByRole("group", { name: "Run summary" })).getByRole("button", { name: /Needs review/ }));
  await waitFor(() => expect(api.asked.at(-1)!.get("status")).toBe("needs_review"));
});
