import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import type { Approval } from "@/api/client";
import { ANN, fakeApi, renderApp } from "@/test/renderApp";

const MIN = 60_000;
const iso = (msAgo: number) => new Date(Date.now() - msAgo).toISOString();

const approval = (over: Partial<Approval>): Approval => ({
  id: "ap1",
  run_id: "r1",
  agent_id: "a1",
  agent_name: "Invoice matcher",
  tool: "send_email",
  tool_label: "Send an email",
  tool_risk: "medium",
  payload: { to: ["ap@example.test", "cfo@example.test"], subject: "Duplicate payments held", body: "Three invoices were held." },
  status: "pending",
  comment: null,
  created_at: iso(90 * MIN),
  decided_at: null,
  started_by: "u-2",
  started_by_name: "Bob",
  decided_by_name: null,
  parent_run_id: null,
  parent_agent_name: null,
  run_input: "Check this week's payment run.",
  run_status: "awaiting_approval",
  self_approved: false,
  canDecide: true,
  blocked: null,
  selfWouldApprove: false,
  ...over,
});

/** An approvals API that keeps state: a decision moves the item to the decided list. */
function approvalsApi(pending: Approval[], decided: Approval[] = [], reply?: (id: string) => { status?: number; body: unknown }) {
  const state = { pending: [...pending], decided: [...decided] };
  const sent: { id: string; body: unknown }[] = [];
  const handlers = {
    "GET /api/approvals?status=pending": () => ({ body: { approvals: state.pending, canDecide: true } }),
    "GET /api/approvals?status=decided": () => ({ body: { approvals: state.decided, canDecide: true } }),
    "POST /api/approvals": (init: RequestInit | undefined, url: URL) => {
      const id = url.pathname.split("/").pop()!;
      const body = JSON.parse(String(init?.body));
      sent.push({ id, body });
      const custom = reply?.(id);
      if (custom && (custom.status ?? 200) >= 400) return custom;
      const a = state.pending.find((x) => x.id === id)!;
      state.pending = state.pending.filter((x) => x.id !== id);
      state.decided.unshift({ ...a, status: body.decision, comment: body.comment || null, decided_at: new Date().toISOString(), decided_by_name: "Ann Lee" });
      return custom ?? { body: { ok: true, runId: a.run_id, selfApproved: false, resumeError: null } };
    },
  };
  return { handlers, sent };
}

/** The decide route is /api/approvals/{id}: route any such POST to the handler above. */
function withDecisions(api: ReturnType<typeof approvalsApi>) {
  const { handlers } = api;
  const out: Record<string, (init: RequestInit | undefined, url: URL) => { status?: number; body: unknown }> = {
    "GET /api/approvals?status=pending": handlers["GET /api/approvals?status=pending"],
    "GET /api/approvals?status=decided": handlers["GET /api/approvals?status=decided"],
  };
  for (const id of ["ap1", "ap2", "ap3"]) out[`POST /api/approvals/${id}`] = handlers["POST /api/approvals"];
  return out;
}

test("the inbox shows what each held action would do, and approving lets it happen", async () => {
  const api = approvalsApi([
    approval({ parent_run_id: "r0", parent_agent_name: "Close coordinator", run_input: "y".repeat(700) }),
    approval({ id: "ap2", run_id: "r2", tool: "sql_execute", tool_label: "Change data in a database", tool_risk: "high",
      payload: { sql: "update invoices set held = true", connection: "Ledger DB" }, created_at: iso(5 * MIN),
      canDecide: false, blocked: "You started this run, so someone else must decide what it does." }),
  ]);
  const { calls } = fakeApi({ extra: withDecisions(api) });
  renderApp("/approvals");

  const list = await screen.findByRole("list", { name: "Waiting for a decision" });
  expect(within(list).getAllByRole("listitem")).toHaveLength(2);
  expect(within(list).getByText("view only").getAttribute("title")).toBe("You started this run, so someone else must decide what it does.");
  expect(screen.getByText(/· 1 you can decide/)).toBeTruthy();

  const detail = screen.getByRole("region", { name: "Selected approval" });
  expect(within(detail).getByRole("heading", { name: "Send an email" })).toBeTruthy();
  expect(within(detail).getByText("Medium risk")).toBeTruthy();
  expect(within(detail).getByText("Invoice matcher").getAttribute("href")).toBe("http://localhost:3000/agents/a1");
  expect(within(detail).getByText("Open the run").getAttribute("href")).toBe("http://localhost:3000/runs/r1");
  expect(within(detail).getByText("Close coordinator").getAttribute("href")).toBe("http://localhost:3000/runs/r0");
  expect(detail.textContent).toContain("started by Bob");
  expect(within(detail).getByText(`${"y".repeat(600)}…`)).toBeTruthy();
  // The email as an email.
  expect(within(detail).getByText("ap@example.test, cfo@example.test")).toBeTruthy();
  expect(within(detail).getByText("Duplicate payments held")).toBeTruthy();
  expect(within(detail).getByText("Three invoices were held.")).toBeTruthy();
  fireEvent.click(within(detail).getByRole("button", { name: "Show the exact data" }));
  expect(detail.querySelector("pre")!.textContent).toContain('"subject": "Duplicate payments held"');

  fireEvent.change(within(detail).getByLabelText(/^Note/), { target: { value: "Checked against the ledger" } });
  fireEvent.click(within(detail).getByRole("button", { name: /Approve and continue/ }));
  expect((await screen.findByRole("status")).textContent).toContain("Approved. Invoice matcher carried out “Send an email” and carried on.");
  expect(api.sent).toEqual([{ id: "ap1", body: { decision: "approved", comment: "Checked against the ledger" } }]);
  // Read again: the next one is selected, and it cannot be decided by this person.
  const next = await screen.findByRole("heading", { name: "Change data in a database" });
  const nextDetail = next.closest("section")!;
  expect(nextDetail.textContent).toContain("This statement changes data in the database (Ledger DB).");
  expect(within(nextDetail).getByText(/someone else must decide/)).toBeTruthy();
  expect(within(nextDetail).queryByRole("button", { name: /Approve/ })).toBeNull();
  expect(calls.filter((c) => c === "GET /api/nav-counts").length).toBeGreaterThan(1);
});

test("rejecting tells the agent why; a run that cannot carry on is reported", async () => {
  const api = approvalsApi([approval({})], [], () => ({ body: { ok: true, runId: "r1", selfApproved: false, resumeError: "No Gemini key is available." } }));
  fakeApi({ extra: withDecisions(api) });
  renderApp("/approvals");
  const detail = await screen.findByRole("region", { name: "Selected approval" });
  fireEvent.change(within(detail).getByLabelText(/^Note/), { target: { value: "Use the finance list" } });
  fireEvent.click(within(detail).getByRole("button", { name: "Reject" }));
  expect((await screen.findByRole("status")).textContent).toContain("Recorded, but the run could not carry on: No Gemini key is available.");
  expect(api.sent[0]!.body).toEqual({ decision: "rejected", comment: "Use the finance list" });
});

test("reject and teach needs a note, then points to where the skill is made", async () => {
  const api = approvalsApi([approval({})]);
  fakeApi({ extra: withDecisions(api) });
  renderApp("/approvals");
  const detail = await screen.findByRole("region", { name: "Selected approval" });
  fireEvent.click(within(detail).getByRole("button", { name: /Reject and teach/ }));
  expect(screen.getByRole("alert").textContent).toBe("Write what the agent got wrong in the note first — that is what the skill is made from.");
  expect(api.sent).toEqual([]);

  fireEvent.change(within(detail).getByLabelText(/^Note/), { target: { value: "Never email the whole company" } });
  fireEvent.click(within(detail).getByRole("button", { name: /Reject and teach/ }));
  const note = await screen.findByRole("status");
  expect(note.textContent).toContain("Rejected. Invoice matcher was told why");
  expect(note.textContent).toContain("choose “Turn into a skill”");
  expect(within(note).getByRole("link", { name: "Open Approvals there" }).getAttribute("href")).toBe("http://localhost:3000/approvals");
  expect(api.sent).toEqual([{ id: "ap1", body: { decision: "rejected", comment: "Never email the whole company" } }]);
});

test("a refusal from the server is shown, and nothing moves", async () => {
  const api = approvalsApi([approval({})], [], () => ({ status: 409, body: { error: "That approval has already been decided." } }));
  fakeApi({ extra: withDecisions(api) });
  renderApp("/approvals");
  const detail = await screen.findByRole("region", { name: "Selected approval" });
  fireEvent.click(within(detail).getByRole("button", { name: /Approve and continue/ }));
  expect((await screen.findByRole("alert")).textContent).toBe("That approval has already been decided.");
  expect(screen.getByRole("heading", { name: "Send an email" })).toBeTruthy();
});

test("deciding your own run when nobody else can is flagged as a self-approval", async () => {
  fakeApi({ extra: withDecisions(approvalsApi([approval({ selfWouldApprove: true, started_by: ANN.id })])) });
  renderApp("/approvals");
  const detail = await screen.findByRole("region", { name: "Selected approval" });
  expect(detail.textContent).toContain("so this is recorded as a self-approval");
});

test("decided: search and filter the history", async () => {
  const decided = [
    approval({ id: "d1", status: "approved", decided_by_name: "Ava", decided_at: iso(10 * MIN), comment: "Fine" }),
    approval({ id: "d2", status: "rejected", decided_by_name: "Ann Lee", decided_at: iso(20 * MIN), comment: "Wrong list",
      tool: "post_message", tool_label: "Post to Slack", self_approved: true }),
  ];
  fakeApi({ extra: withDecisions(approvalsApi([], decided)) });
  renderApp("/approvals");
  expect(await screen.findByText("Nothing is waiting")).toBeTruthy();
  fireEvent.click(screen.getByRole("tab", { name: /Decided/ }));
  const table = screen.getByRole("table", { name: "Decisions" });
  expect(within(table).getAllByRole("row")).toHaveLength(3);
  expect(within(table).getByText("self-approved")).toBeTruthy();
  expect(within(table).getAllByRole("link", { name: "Run" })[0]!.getAttribute("href")).toBe("http://localhost:3000/runs/r1");
  // Only a rejection can be turned into a skill (in the current app).
  expect(within(table).getAllByRole("link", { name: "Turn into a skill" })).toHaveLength(1);

  fireEvent.change(screen.getByLabelText("Outcome"), { target: { value: "approved" } });
  expect(within(screen.getByRole("table", { name: "Decisions" })).getAllByRole("row")).toHaveLength(2);
  fireEvent.change(screen.getByLabelText("Outcome"), { target: { value: "" } });
  fireEvent.change(screen.getByLabelText("Search decisions"), { target: { value: "wrong list" } });
  expect(within(screen.getByRole("table", { name: "Decisions" })).getByText("Post to Slack")).toBeTruthy();
  fireEvent.change(screen.getByLabelText("Search decisions"), { target: { value: "zzz" } });
  expect(screen.getByText("Nothing matches")).toBeTruthy();
});

test("skill download requests are linked for those who decide them", async () => {
  fakeApi({ extra: withDecisions(approvalsApi([])) });
  renderApp("/approvals");
  expect((await screen.findByText(/Skill downloads/)).closest("a")!.getAttribute("href")).toBe("http://localhost:3000/approvals");
});

test("…and not for others", async () => {
  const approver = { ...ANN, role: "approver", is_owner: false, can_publish: false, permissions: ["decide_approvals" as const] };
  fakeApi({ me: approver, extra: withDecisions(approvalsApi([])) });
  renderApp("/approvals");
  await screen.findByText("Nothing is waiting");
  await waitFor(() => expect(screen.queryByText(/Skill downloads/)).toBeNull());
});
