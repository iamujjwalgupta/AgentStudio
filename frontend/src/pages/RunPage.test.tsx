/**
 * @vitest-environment-options {"url": "http://localhost:5190/"}
 * At the new app's address (5190), where its links and examples must point; jsdom's
 * default address (3000) was the Next.js app's.
 */
import { act, fireEvent, screen, within } from "@testing-library/react";
import { vi } from "vitest";
import type { RunDetail } from "@/api/client";
import { fakeApi, renderApp } from "@/test/renderApp";

const RUN: RunDetail = {
  run: {
    id: "r1",
    agent_id: "a1",
    agent_name: "Payment checker",
    status: "completed",
    stuck: false,
    trigger: "manual",
    dry_run: false,
    parent_run_id: null,
    chat_id: null,
    input: "Check this week's payment run",
    inputs: { period: "Q3" },
    output: "## Result\n\nTwo duplicates.",
    error: null,
    version: 2,
    model: "gemini-2.5-flash",
    started_at: "2026-10-07T09:00:00.000Z",
    ended_at: "2026-10-07T09:01:05.000Z",
    started_by_name: "Ann Lee",
    input_tokens: 1200,
    output_tokens: 300,
    cache_read_tokens: 0,
    cache_write_tokens: 0,
    cost_usd: "0.004200",
  },
  steps: [
    { id: "s1", idx: 0, kind: "model", tool: null, title: "Reasoning", input: null, output: { text: "Looking at the ledger." }, status: "ok", duration_ms: 1200 },
    { id: "s2", idx: 1, kind: "tool", tool: "sql_query", title: "Query a database", input: { sql: "select 1" }, output: { rows: [] }, status: "ok", duration_ms: 300 },
    { id: "s3", idx: 2, kind: "tool", tool: "load_skill", title: "Open a skill", input: { name: "x" }, output: { error: "No skill called x" }, status: "error", duration_ms: 0 },
    { id: "s4", idx: 3, kind: "model", tool: null, title: "Deliverable", input: null, output: { text: "## Result\n\nTwo duplicates." }, status: "ok", duration_ms: 900 },
  ],
  approvals: [
    { id: "ap0", tool: "post_message", tool_label: "Post to Slack", tool_risk: "medium", payload: { text: "hi" }, status: "rejected", comment: "Not on Slack", decided_at: "2026-10-07T09:00:30.000Z", decided_by_name: "Avi", canDecide: true, blocked: null, selfWouldApprove: false },
  ],
  parentRun: null,
  childRuns: [{ id: "c1", agent_id: "a2", agent_name: "Vendor checker", status: "completed", started_at: "2026-10-07T09:00:10.000Z", ended_at: "2026-10-07T09:00:20.000Z", input: "Is Acme blocked?" }],
  deliverable: null,
};

const HELD: RunDetail = {
  ...RUN,
  run: { ...RUN.run, status: "awaiting_approval", output: null, ended_at: null },
  steps: RUN.steps.slice(0, 2),
  approvals: [
    { id: "ap1", tool: "send_email", tool_label: "Send an email", tool_risk: "medium", payload: { to: "ap@acme.test", subject: "Hold INV-2", body: "Please hold." }, status: "pending", comment: null, decided_at: null, decided_by_name: null, canDecide: true, blocked: null, selfWouldApprove: false },
  ],
  childRuns: [],
};

test("a finished run: what it was asked, what it did, its answer and the summary", async () => {
  fakeApi({ extra: { "GET /api/runs/r1": () => ({ body: RUN }) } });
  renderApp("/runs/r1");
  expect(await screen.findByRole("heading", { name: "Payment checker", level: 1 })).toBeTruthy();
  expect(screen.getAllByText("Succeeded").length).toBeGreaterThan(0);
  expect(screen.getByText(/started by Ann Lee/)).toBeTruthy();
  expect(screen.getByText("Check this week's payment run")).toBeTruthy();
  expect(screen.getByText("Q3")).toBeTruthy();
  // The steps, with the final answer not repeated in them.
  expect(screen.getByText("Reasoning")).toBeTruthy();
  expect(screen.getByText("Looking at the ledger.")).toBeTruthy();
  expect(screen.getByText("No skill called x")).toBeTruthy();
  expect(screen.getByText("The finished answer — see Deliverable below.")).toBeTruthy();
  expect(screen.getByRole("heading", { name: "Result" })).toBeTruthy();
  // The summary and what was decided.
  expect(screen.getByText("v2")).toBeTruthy();
  expect(screen.getByText("Query a database, Open a skill")).toBeTruthy();
  expect(screen.getByText("$0.0042")).toBeTruthy();
  expect(screen.getByText("“Not on Slack”")).toBeTruthy();
  // Runs, the run form and the agent's own page are all here.
  expect(screen.getByRole("link", { name: /Vendor checker/ }).getAttribute("href")).toBe("/runs/c1");
  expect(screen.getByRole("link", { name: /Run again/ }).getAttribute("href")).toBe("/agents/a1/run");
  expect(screen.getByRole("link", { name: "Open agent" }).getAttribute("href")).toBe("/agents/a1");
  // Details of a step on request.
  fireEvent.click(screen.getAllByText("Show details")[0]!);
  expect(screen.getByText("Got back")).toBeTruthy();
});

test("approving a held action: the run carries on and the page shows it", async () => {
  let current = HELD;
  const decisions: unknown[] = [];
  fakeApi({
    extra: {
      "GET /api/runs/r1": () => ({ body: current }),
      "POST /api/approvals/ap1": (init) => {
        decisions.push(JSON.parse(String(init?.body)));
        current = RUN;
        return { body: { ok: true, runId: "r1", selfApproved: false, resumeError: null } };
      },
    },
  });
  renderApp("/runs/r1");
  const card = (await screen.findByRole("heading", { name: "Send an email" })).closest("section") as HTMLElement;
  expect(within(card).getByText("Medium risk")).toBeTruthy();
  expect(within(card).getByText("ap@acme.test")).toBeTruthy();
  fireEvent.change(within(card).getByLabelText(/Note/), { target: { value: "Checked" } });
  fireEvent.click(within(card).getByRole("button", { name: /Approve and continue/ }));
  expect(await screen.findByText("Approved. The run is carrying on.")).toBeTruthy();
  expect(decisions).toEqual([{ decision: "approved", comment: "Checked" }]);
  expect(await screen.findByText("Two duplicates.")).toBeTruthy();
  expect(screen.queryByRole("heading", { name: "Send an email" })).toBeNull();
});

test("reject and teach asks for the note, then turns it into a skill", async () => {
  const sent: Record<string, unknown>[] = [];
  fakeApi({
    extra: {
      "GET /api/runs/r1": () => ({ body: HELD }),
      "POST /api/approvals/ap1": () => ({ body: { ok: true, runId: "r1", selfApproved: false, resumeError: null } }),
      "POST /api/skills/synthesize": (init) => {
        sent.push(JSON.parse(String(init?.body)));
        return { body: { draft: { label: "Vendor Check", name: "vendor-check", description: "d", instructions: "## Rule" }, agentId: "a1" } };
      },
      "POST /api/skills/save-and-attach": (init) => {
        sent.push(JSON.parse(String(init?.body)));
        return { body: { skill: { id: "s1", label: "Vendor Check" }, attached: false, agentName: null } };
      },
    },
  });
  renderApp("/runs/r1");
  const card = (await screen.findByRole("heading", { name: "Send an email" })).closest("section") as HTMLElement;
  fireEvent.click(within(card).getByRole("button", { name: /Reject and teach/ }));
  expect(await screen.findByText(/Write what the agent got wrong in the note first/)).toBeTruthy();
  fireEvent.change(within(card).getByLabelText(/Note/), { target: { value: "Wrong vendor" } });
  fireEvent.click(within(card).getByRole("button", { name: /Reject and teach/ }));
  expect(await screen.findByDisplayValue("Vendor Check")).toBeTruthy();
  // Drafted from the note, the rejected action and what the run was asked.
  expect(sent[0]).toMatchObject({ approvalId: "ap1", comment: "Wrong vendor", agentId: "a1" });
  fireEvent.click(screen.getByRole("checkbox"));
  fireEvent.click(screen.getByRole("button", { name: "Save to Library" }));
  expect(await screen.findByText("Skill “Vendor Check” created.")).toBeTruthy();
  expect(sent[1]).toMatchObject({ label: "Vendor Check", attachImmediately: false });
});

test("a run that is still going: new steps arrive from its feed", async () => {
  const sources: { listeners: Record<string, (e: MessageEvent) => void>; closed: boolean }[] = [];
  class FakeSource {
    listeners: Record<string, (e: MessageEvent) => void> = {};
    closed = false;
    onerror: (() => void) | null = null;
    constructor(readonly url: string) {
      sources.push(this);
    }
    addEventListener(name: string, fn: (e: MessageEvent) => void) {
      this.listeners[name] = fn;
    }
    close() {
      this.closed = true;
    }
  }
  vi.stubGlobal("EventSource", FakeSource);
  const going = { ...HELD, run: { ...HELD.run, status: "running" }, approvals: [] };
  fakeApi({ extra: { "GET /api/runs/r1": () => ({ body: going }) } });
  renderApp("/runs/r1");
  expect(await screen.findByText(/Working — this page updates/)).toBeTruthy();
  const feed = sources.at(-1)!;
  act(() =>
    feed.listeners.step!(
      new MessageEvent("step", {
        data: JSON.stringify({ id: "s9", idx: 5, kind: "tool", tool: "fetch_url", title: "Fetch a web page", input: { url: "https://e.test" }, output: {}, status: "ok", duration_ms: 400 }),
      }),
    ),
  );
  expect(await screen.findByText("Fetch a web page")).toBeTruthy();
  expect(screen.getByText("3 steps")).toBeTruthy();
  vi.unstubAllGlobals();
});

test("a run that is not there", async () => {
  fakeApi({ extra: { "GET /api/runs/gone": () => ({ status: 404, body: { error: "Not found" } }) } });
  renderApp("/runs/gone");
  expect(await screen.findByText(/This run was not found/)).toBeTruthy();
});

test("a completed run whose outputs disagree with what it did says so first", async () => {
  const issues = [
    { check: "copies", message: "The result says 15 lines were removed, but checked.csv leaves out 0." },
    { check: "figures", message: "The answer states figures no query or document in this run returned: ₹5,83,73,832.41." },
  ];
  fakeApi({
    extra: { "GET /api/runs/r1": () => ({ body: { ...RUN, run: { ...RUN.run, review: { status: "needs_review", issues } } } }) },
  });
  renderApp("/runs/r1");
  const panel = await screen.findByRole("alert", { name: "Needs review" });
  expect(within(panel).getByText(/Completed – needs review\./)).toBeTruthy();
  expect(within(panel).getByText(issues[0]!.message)).toBeTruthy();
  expect(within(panel).getByText(issues[1]!.message)).toBeTruthy();
  expect(screen.getAllByText("Completed – needs review").length).toBeGreaterThan(0);
  expect(screen.queryByText("Succeeded")).toBeNull();
});

test("a completed run that passed its review reads as succeeded", async () => {
  fakeApi({
    extra: { "GET /api/runs/r1": () => ({ body: { ...RUN, run: { ...RUN.run, review: { status: "passed", issues: [] } } } }) },
  });
  renderApp("/runs/r1");
  expect(await screen.findByRole("heading", { name: "Payment checker", level: 1 })).toBeTruthy();
  expect(screen.getAllByText("Succeeded").length).toBeGreaterThan(0);
  expect(screen.queryByRole("alert", { name: "Needs review" })).toBeNull();
});
