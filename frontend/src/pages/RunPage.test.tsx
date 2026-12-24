/**
 * @vitest-environment-options {"url": "http://localhost:5190/"}
 * At the new app's address (5190), where its links and examples must point; jsdom's
 * default address (3000) was the Next.js app's.
 */
import { act, cleanup, fireEvent, screen, within } from "@testing-library/react";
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

test("a team that waits says for whom, and shows what its members made", async () => {
  const waiting: RunDetail = {
    ...HELD,
    approvals: [],
    childRuns: [
      { ...RUN.childRuns[0], status: "awaiting_approval", ended_at: null, outputs: [] },
      { ...RUN.childRuns[0], id: "c2", agent_name: "Writer", outputs: [{ id: "d1", name: "memo.docx", ext: "docx", sizeBytes: 10, url: "/api/documents/d1", createdAt: "" }] },
    ],
    waitingOn: ["c1"],
  };
  fakeApi({ extra: { "GET /api/runs/r1": () => ({ body: waiting }) } });
  renderApp("/runs/r1");
  const banner = (await screen.findAllByRole("status")).find((x) => x.textContent?.includes("Waiting for"))!;
  expect(banner.textContent).toContain("Waiting for Vendor checker (needs a decision). This run carries on by itself once that one has finished.");
  expect(within(banner).getByRole("link", { name: "Vendor checker" }).getAttribute("href")).toBe("/runs/c1");
  expect(within(screen.getByRole("region", { name: "Files from Writer" })).getByText("memo.docx")).toBeTruthy();
  expect(screen.queryByRole("region", { name: "Files from Vendor checker" })).toBeNull();
});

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

const RESULT = {
  title: "Payment run check",
  summary: "Checked the 7 October payment run: 14 of 145 lines removed and 10 invoices put on payment hold.",
  currency: "INR",
  kpis: [
    { label: "Proposed", value: 45573702.91, format: "currency", note: "145 lines" },
    { label: "Left to pay", value: 40023950.72, format: "currency", note: "131 lines" },
  ],
  charts: [],
  tables: [{ title: "Removed lines", columns: [{ key: "row_no", label: "Row" }, { key: "reason", label: "Reason" }], rows: [{ row_no: 13, reason: "Amount differs" }] }],
  findings: [],
  actions: [{ text: "Release the checked run", owner: "Treasury" }],
  sources: [],
  generatedAt: "2026-10-07T09:01:00.000Z",
  view: "summary",
};
const FILES = [
  { id: "f2", name: "checked.csv", ext: "csv", sizeBytes: 17230, url: "/api/documents/f2", createdAt: "2026-10-07T09:00:50.000Z", copyOf: { file: "run.csv", rowsKept: 131, rowsLeftOut: 14 } },
  { id: "f1", name: "Payment run check.docx", ext: "docx", sizeBytes: 43008, url: "/api/documents/f1", createdAt: "2026-10-07T09:00:55.000Z" },
];

test("file first: the run's files lead, then a summary card from the stored result; detail and the dashboard open without asking again", async () => {
  const approved = { ...RUN.approvals[0]!, status: "approved" as const, comment: null, tool: "sql_execute", tool_label: "Execute SQL write statement", impact: { summary: "Set payment hold on 10 invoices" } as any };
  const { calls } = fakeApi({
    extra: {
      "GET /api/runs/r1": () => ({
        body: { ...RUN, approvals: [approved], outputs: FILES, deliverable: { id: "d1", spec: RESULT, created_at: "2026-10-07T09:01:00.000Z" } },
      }),
    },
  });
  renderApp("/runs/r1");

  const files = await screen.findByRole("list", { name: "Files from this run" });
  const cards = within(files).getAllByRole("listitem");
  // The document first, marked as the main deliverable; the checked copy says what it is.
  expect(within(cards[0]!).getByText("Payment run check.docx")).toBeTruthy();
  expect(within(cards[0]!).getByText("Main deliverable")).toBeTruthy();
  expect(within(cards[0]!).getByRole("link", { name: "Download" }).getAttribute("href")).toBe("/api/documents/f1");
  expect(within(cards[1]!).getByText("Checked copy of run.csv · 131 of 145 lines kept, 14 left out")).toBeTruthy();

  const card = screen.getByRole("region", { name: "Result summary" });
  expect(within(card).getByText(RESULT.summary)).toBeTruthy();
  expect(within(card).getByText("₹4,55,73,702.91")).toBeTruthy();
  expect(within(card).getByText(/Set payment hold on 10 invoices — approved by Avi/)).toBeTruthy();
  expect(within(card).getByText("Release the checked run (Treasury)")).toBeTruthy();
  // No dashboard until asked for.
  expect(document.querySelector(".rv-result")).toBeNull();

  const before = calls.length;
  fireEvent.click(within(card).getByRole("button", { name: "Removed lines (1)" }));
  expect(within(card).getByText("Amount differs")).toBeTruthy();
  fireEvent.click(within(card).getByRole("button", { name: "Show as dashboard" }));
  expect(document.querySelector(".rv-result")).not.toBeNull();
  // Both came from what was stored: nothing more was asked of the server, or the model.
  expect(calls.length).toBe(before);
});

test("a result made as a dashboard is still shown as one", async () => {
  fakeApi({
    extra: {
      "GET /api/runs/r1": () => ({ body: { ...RUN, deliverable: { id: "d1", spec: { ...RESULT, view: "dashboard" }, created_at: "2026-10-07T09:01:00.000Z" } } }),
    },
  });
  renderApp("/runs/r1");
  await screen.findByRole("heading", { name: "Payment checker", level: 1 });
  expect(document.querySelector(".rv-result")).not.toBeNull();
  expect(screen.queryByRole("region", { name: "Result summary" })).toBeNull();
});

test("cancelling a held run: asked to confirm, then shown cancelled with its approval withdrawn", async () => {
  let current = HELD;
  let cancels = 0;
  const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);
  fakeApi({
    extra: {
      "GET /api/runs/r1": () => ({ body: current }),
      "POST /api/runs/r1/cancel": () => {
        cancels += 1;
        current = {
          ...HELD,
          run: { ...HELD.run, status: "cancelled", ended_at: "2026-10-07T09:02:00.000Z", cancel_requested_at: "2026-10-07T09:02:00.000Z", error: "Cancelled. Anything the run had already carried out was not undone." },
          approvals: [{ ...HELD.approvals[0], status: "rejected", comment: "cancelled", decided_at: "2026-10-07T09:02:00.000Z" }],
        };
        return { body: { status: "cancelled" } };
      },
    },
  });
  renderApp("/runs/r1");
  fireEvent.click(await screen.findByRole("button", { name: /Cancel run/ }));
  expect(confirm.mock.calls[0][0]).toMatch(/not undone/);
  expect(await screen.findByText(/Cancelled. Anything the run had already carried out was not undone. The steps below/)).toBeTruthy();
  expect(screen.getByText("Withdrawn — run cancelled")).toBeTruthy();
  expect(screen.queryByRole("button", { name: /Cancel run/ })).toBeNull();
  expect(cancels).toBe(1);
  confirm.mockRestore();
});

test("cancelling can be called off at the confirmation, and a run being stopped says so", async () => {
  const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
  let cancels = 0;
  const stopping: RunDetail = { ...RUN, run: { ...RUN.run, status: "running", output: null, ended_at: null, started_at: new Date().toISOString(), cancel_requested_at: new Date().toISOString() }, approvals: [] };
  fakeApi({
    extra: {
      "GET /api/runs/r1": () => ({ body: HELD }),
      "GET /api/runs/r2": () => ({ body: { ...stopping, run: { ...stopping.run, id: "r2" } } }),
      "POST /api/runs/r1/cancel": () => {
        cancels += 1;
        return { body: { status: "cancelled" } };
      },
    },
  });
  renderApp("/runs/r1");
  fireEvent.click(await screen.findByRole("button", { name: /Cancel run/ }));
  expect(cancels).toBe(0);
  cleanup();
  renderApp("/runs/r2");
  expect(await screen.findByText(/Cancelling — the run stops before its next step/)).toBeTruthy();
  expect((screen.getByRole("button", { name: /Cancelling…/ }) as HTMLButtonElement).disabled).toBe(true);
  confirm.mockRestore();
});

test("a finished run can become an evaluation case; an evaluation's own run says nothing outside was changed", async () => {
  fakeApi({ extra: { "GET /api/runs/r1": () => ({ body: RUN }) } });
  renderApp("/runs/r1");
  const link = await screen.findByRole("link", { name: "Save as evaluation case" });
  expect(link.getAttribute("href")).toBe("/agents/a1?tab=evals&from=r1");
  cleanup();

  const evaluated = { ...RUN, run: { ...RUN.run, trigger: "evaluation" } };
  fakeApi({ extra: { "GET /api/runs/r1": () => ({ body: evaluated }) } });
  renderApp("/runs/r1");
  expect(await screen.findByText(/nothing outside was changed/)).toBeTruthy();
  expect(screen.getByRole("link", { name: "Back to the evaluations" })).toBeTruthy();
  expect(screen.queryByRole("link", { name: "Save as evaluation case" })).toBeNull();
});

test("a step that brought in text trying to instruct the agent says so", async () => {
  const steps = RUN.steps.map((s) => (s.id === "s2" ? { ...s, flags: ["contains hidden characters"] } : s));
  fakeApi({ extra: { "GET /api/runs/r1": () => ({ body: { ...RUN, steps } }) } });
  renderApp("/runs/r1");
  expect(await screen.findByText("Reads like instructions to the agent: contains hidden characters. It was treated as data.")).toBeTruthy();
});

test("the trace is named for those the server tells it to, and nobody else", async () => {
  let detail: RunDetail = { ...RUN, traceId: "5307a2a113b6e921661752363aa8513e" };
  fakeApi({ extra: { "GET /api/runs/r1": () => ({ body: detail }) } });
  renderApp("/runs/r1");
  expect((await screen.findByText("Trace")).nextElementSibling?.textContent).toBe("5307a2a113b6e921661752363aa8513e");
  cleanup();
  detail = RUN;
  renderApp("/runs/r1");
  await screen.findByText("Tools used");
  expect(screen.queryByText("Trace")).toBeNull();
});

test("a run names the runtime it ran on, and says when Classic stood in for ADK", async () => {
  const on = async (spec: RunDetail["run"]["spec"]) => {
    fakeApi({ extra: { "GET /api/runs/r1": () => ({ body: { ...RUN, run: { ...RUN.run, spec } } }) } });
    renderApp("/runs/r1");
    const said = (await screen.findByText("Runtime")).nextElementSibling?.textContent;
    cleanup();
    return said;
  };
  expect(await on({ runtime: "adk" })).toBe("ADK");
  expect(await on({})).toBe("Classic");
  expect(await on({ runtime: "classic", runtimeFallback: true })).toBe("Classic, because ADK is switched off here");
});
