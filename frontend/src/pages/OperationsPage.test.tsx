import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import type { Attention, Figures, Operations } from "@/api/operations";
import { fakeApi, renderApp } from "@/test/renderApp";
import { percent, roundUp, took } from "@/components/health";

const figures = (over: Partial<Figures> = {}): Figures => ({
  runs: 12, succeeded: 8, review: 1, failed: 2, stopped: 1, open: 0, successRate: 8 / 11, costUsd: 3.5, seconds: 42, secondsP95: 300,
  lastRunAt: new Date(Date.now() - 3_600_000).toISOString(),
  approvals: { asked: 4, approved: 3, rejected: 1, waiting: 0, waitSeconds: 600 }, ...over,
});
const failing: Attention = {
  kind: "failing", title: "An agent keeps failing", target: "a-1", agentId: "a-1", agentName: "Month end", runId: "r-9",
  detail: "3 runs failed in the last day: 75% of those that ended.", since: new Date(Date.now() - 7_200_000).toISOString(), known: null,
};
const waiting: Attention = {
  ...failing, kind: "approval_waiting", title: "Approvals have waited too long", target: "a-2", agentId: "a-2", agentName: "Invoices",
  runId: "r-8", detail: "1 approval waiting for more than 4 hours.", known: { by: "Bo Chen", at: "2026-12-23T09:00:00Z" },
};
const PAGE: Operations = {
  days: 7, since: "2026-12-17T00:00:00.000Z", now: figures(), before: figures({ runs: 10, successRate: 0.9, costUsd: 7 }),
  daily: [
    { day: "2026-12-22", runs: 0, succeeded: 0, review: 0, failed: 0, other: 0, cost: 0 },
    { day: "2026-12-23", runs: 12, succeeded: 8, review: 1, failed: 2, other: 1, cost: 3.5 },
  ],
  tools: [{ tool: "sql_query", label: "Query a database", calls: 40, errors: 4, runs: 9, ms: 140, msP95: 2600 }],
  skills: [{ skill: "bank-rec", opened: 7, runs: 6 }],
  failures: [{ reason: "The bank file was empty.", runs: 2, runId: "r-9", lastAt: "2026-12-23T08:00:00Z" }],
  unknownOutcomes: { open: 1, settled: 2 },
  attention: [failing, waiting],
  agents: [{ ...figures(), id: "a-1", name: "Month end", status: "published", successRateBefore: 0.9 }],
  rules: { notify: true, off: ["cost"], approvalHours: 4, failurePercent: 50, failureRuns: 3, costTimes: 3, costUsd: 5 },
  kinds: [{ id: "failing", label: "An agent keeps failing" }, { id: "cost", label: "An agent is spending much more than usual" }],
  bounds: {
    approvalHours: { least: 1, most: 720 }, failurePercent: { least: 1, most: 100 }, failureRuns: { least: 1, most: 1000 },
    costTimes: { least: 1.5, most: 100 }, costUsd: { least: 0.01, most: 1_000_000 },
  },
  canManage: true, sending: true,
};

function open(over: Partial<Operations> = {}, path = "/operations") {
  const sent: [string, unknown][] = [];
  const asked: string[] = [];
  let page = { ...PAGE, ...over };
  const body = (init?: RequestInit) => JSON.parse(String(init?.body));
  fakeApi({
    extra: {
      "GET /api/operations": (_i, url) => {
        asked.push(url.search);
        return { body: page };
      },
      "PUT /api/operations/alerts": (init) => {
        sent.push(["rules", body(init)]);
        return { body: { rules: body(init) } };
      },
      "POST /api/operations/attention/known": (init) => {
        sent.push(["known", body(init)]);
        page = { ...page, attention: page.attention.map((a) => (a.kind === "failing" ? { ...a, known: { by: "Ann Lee", at: "2026-12-23T10:00:00Z" } } : a)) };
        return { body: { ok: true } };
      },
    },
  });
  renderApp(path);
  return { sent, asked };
}

test("shows how the agents are doing, in words as well as colour", async () => {
  open();
  const glance = await screen.findByRole("group", { name: "At a glance" });
  expect(glance.textContent).toContain("Runs12▲ 20% on the period before");
  expect(glance.textContent).toContain("Success rate73%▼ 17 points on the period before");
  expect(glance.textContent).toContain("Typical working time42 s95 in 100 within 5 min");
  expect(glance.textContent).toContain("Approvals41 rejected · typical wait 10 min");
  const agents = screen.getByRole("region", { name: "Agents" });
  expect(within(agents).getByRole("link", { name: "Month end" }).getAttribute("href")).toBe("/agents/a-1?tab=health");
  expect(agents.textContent).toContain("73% was 90%");
  expect(screen.getByRole("link", { name: "The bank file was empty." }).getAttribute("href")).toBe("/runs/r-9");
  expect(screen.getByRole("region", { name: "Actions" }).textContent).toContain("Query a database404 (10%)0.1 s2.6 s");
  expect(screen.getByRole("region", { name: "Skills opened" }).textContent).toContain("bank-rec6 runs (50%)");
  expect(screen.getByText(/3 actions may or may not have happened; 2 settled/)).toBeTruthy();
});

test("the chart says each day aloud, and is a table on request", async () => {
  open();
  const chart = await screen.findByRole("region", { name: "Runs each day" });
  expect(within(chart).getByRole("img", { name: "Wed 23 Dec: 8 succeeded, 1 needs review, 2 failed, 1 stopped or still open" }).getAttribute("tabindex")).toBe("0");
  expect(within(chart).getByRole("img", { name: "Tue 22 Dec: no runs" })).toBeTruthy();
  fireEvent.click(within(chart).getByRole("button", { name: "Show as a table" }));
  expect(within(chart).getByRole("row", { name: "Wed 23 Dec 8 1 2 1 $3.50" })).toBeTruthy();
});

test("the period is in the address", async () => {
  const { asked } = open();
  fireEvent.click(await screen.findByRole("button", { name: "30 days" }));
  await waitFor(() => expect(asked).toContain("?days=30"));
  expect(asked[0]).toBe("?days=7");
});

test("saying you know about something puts it aside", async () => {
  const { sent } = open();
  const list = await screen.findByRole("region", { name: "Needs attention" });
  expect(within(list).getByRole("link", { name: "Open the run" }).getAttribute("href")).toBe("/runs/r-9");
  expect(within(list).getByText("1 already known about")).toBeTruthy();
  expect(within(list).getAllByRole("button", { name: /I know about this/ })).toHaveLength(1);
  fireEvent.click(within(list).getByRole("button", { name: "I know about this: An agent keeps failing, Month end" }));
  expect(await within(list).findByText("2 already known about")).toBeTruthy();
  expect(within(list).getByText("Nothing new.")).toBeTruthy();
  expect(sent).toEqual([["known", { kind: "failing", target: "a-1" }]]);
});

test("alert settings are checked and saved", async () => {
  const { sent } = open();
  fireEvent.click(await screen.findByRole("button", { name: "Alert settings" }));
  const box = screen.getByRole("dialog");
  expect((within(box).getByRole("checkbox", { name: "An agent is spending much more than usual" }) as HTMLInputElement).checked).toBe(false);
  fireEvent.click(within(box).getByRole("checkbox", { name: "An agent keeps failing" }));
  const hours = within(box).getByLabelText(/Hours an approval may wait/);
  fireEvent.change(hours, { target: { value: "0" } });
  fireEvent.click(within(box).getByRole("button", { name: "Save" }));
  expect(within(box).getByRole("alert").textContent).toContain("enter a number from 1 to 720");
  expect(sent).toEqual([]);
  fireEvent.change(hours, { target: { value: "8" } });
  fireEvent.click(within(box).getByRole("button", { name: "Save" }));
  expect(await screen.findByText("Alert settings saved.")).toBeTruthy();
  expect(sent).toEqual([["rules", { notify: true, off: ["cost", "failing"], approvalHours: 8, failurePercent: 50, failureRuns: 3, costTimes: 3, costUsd: 5 }]]);
});

test("a builder sees it all but changes nothing, and is told when alerts are not sent", async () => {
  open({ canManage: false, sending: false });
  const list = await screen.findByRole("region", { name: "Needs attention" });
  expect(list.textContent).toContain("this installation does not send alerts");
  expect(screen.queryByRole("button", { name: "Alert settings" })).toBeNull();
  expect(within(list).queryByRole("button", { name: /I know about this/ })).toBeNull();
});

test("a workspace where nothing has run yet", async () => {
  const none = figures({ runs: 0, succeeded: 0, review: 0, failed: 0, stopped: 0, successRate: null, costUsd: 0, seconds: null, secondsP95: null,
    approvals: { asked: 0, approved: 0, rejected: 0, waiting: 0, waitSeconds: null } });
  open({ now: none, before: none, daily: [PAGE.daily[0]], tools: [], skills: [], failures: [], unknownOutcomes: { open: 0, settled: 0 }, attention: [], agents: [] });
  expect(await screen.findByText("Nothing needs attention.")).toBeTruthy();
  expect(screen.getByRole("group", { name: "At a glance" }).textContent).toContain("Success rate—No earlier runs to compare");
  for (const said of ["No runs in this period.", "No agent ran in this period.", "No run failed in this period.", "No actions in this period."])
    expect(screen.getByText(said)).toBeTruthy();
});

test("figures in words", () => {
  expect([null, 0, 0.45, 59.6, 90, 5400, 200_000].map(took)).toEqual(["—", "under 0.1 s", "0.5 s", "60 s", "1.5 min", "1.5 h", "2.3 days"]);
  expect([null, 0, 0.5, 0.996, 1].map(percent)).toEqual(["—", "0%", "50%", "over 99%", "100%"]);
  expect([0, 4, 5, 13, 41, 999].map(roundUp)).toEqual([4, 4, 5, 20, 50, 1000]);
});
