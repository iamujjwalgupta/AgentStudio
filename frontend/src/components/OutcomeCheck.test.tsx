/**
 * @vitest-environment-options {"url": "http://localhost:5190/"}
 *
 * "Did this happen?" in the Approvals inbox and on the run page: listed first, asked as a
 * question with how to check, answered (never approved or rejected), with a confirmation
 * before an action is carried out again and a note for a high-risk one.
 */
import { fireEvent, screen, within } from "@testing-library/react";
import type { Approval, RunDetail } from "@/api/client";
import { fakeApi, renderApp } from "@/test/renderApp";

const MIN = 60_000;
const iso = (msAgo: number) => new Date(Date.now() - msAgo).toISOString();

const CHECK = {
  key: "k1",
  label: "Write a file",
  attemptedAt: "2026-12-10T09:30:00.000Z",
  verifyHint: "Look under the run's files for note.md.",
  attempt: 1,
};

const approval = (over: Partial<Approval>): Approval => ({
  id: "ap1",
  run_id: "r1",
  agent_id: "a1",
  agent_name: "Note writer",
  tool: "send_email",
  tool_label: "Send an email",
  tool_risk: "medium",
  payload: { to: "ap@example.test", subject: "Held", body: "Held." },
  kind: "action",
  status: "pending",
  comment: null,
  created_at: iso(90 * MIN),
  decided_at: null,
  started_by: "u-1",
  started_by_name: "Ann Lee",
  decided_by_name: null,
  parent_run_id: null,
  parent_agent_name: null,
  run_input: "Write the note.",
  run_status: "awaiting_approval",
  self_approved: false,
  canDecide: true,
  blocked: null,
  selfWouldApprove: false,
  ...over,
});

const check = (over: Partial<Approval> = {}): Approval =>
  approval({
    id: "oc1",
    tool: "write_file",
    tool_label: "Write a file",
    tool_risk: "low",
    payload: { filename: "note.md", content: "Nothing to hold." },
    impact: { outcomeCheck: CHECK } as Approval["impact"],
    kind: "outcome_check",
    created_at: iso(2 * MIN),
    run_status: "awaiting_outcome_check",
    ...over,
  });

function inbox(pending: Approval[], decided: Approval[] = []) {
  const sent: { id: string; body: Record<string, unknown> }[] = [];
  const post = (init: RequestInit | undefined, url: URL) => {
    const id = url.pathname.split("/").pop()!;
    const body = JSON.parse(String(init?.body));
    sent.push({ id, body });
    pending = pending.filter((a) => a.id !== id);
    return { body: { ok: true, runId: "r1", outcome: body.outcome, resumeError: null } };
  };
  fakeApi({
    extra: {
      "GET /api/approvals?status=pending": () => ({ body: { approvals: pending, canDecide: true } }),
      "GET /api/approvals?status=decided": () => ({ body: { approvals: decided, canDecide: true } }),
      "POST /api/approvals/oc1": post,
      "POST /api/approvals/oc2": post,
    },
  });
  renderApp("/approvals");
  return sent;
}

test("a check is listed first and asked as a question, with how to check and no Approve or Reject", async () => {
  const sent = inbox([check(), approval({ id: "ap1" })]);
  const list = await screen.findByRole("list", { name: "Waiting for a decision" });
  const [first] = within(list).getAllByRole("listitem");
  expect(first!.textContent).toContain("Did “Write a file” happen?");
  expect(within(first!).getByText("Check")).toBeTruthy();
  expect(screen.getByText(/^Need a check · a run stopped mid-action/)).toBeTruthy();

  const card = screen.getByRole("region", { name: "Selected outcome check" });
  expect(within(card).getByRole("heading", { name: "Did “Write a file” happen?" })).toBeTruthy();
  expect(card.textContent).toContain("stopped before it could record the result");
  expect(within(card).getByText("Look under the run's files for note.md.")).toBeTruthy();
  expect(within(card).getByText("Open the run").getAttribute("href")).toBe("/runs/r1");
  // The action itself, previewed as for an approval (an impact holding only the check is not a change).
  expect(card.textContent).toContain("note.md");
  expect(within(card).queryByRole("button", { name: /Approve/ })).toBeNull();
  expect(within(card).queryByRole("button", { name: /^Reject/ })).toBeNull();

  fireEvent.click(within(card).getByRole("button", { name: /Yes, it happened/ }));
  expect((await screen.findByRole("status")).textContent).toContain(
    "Recorded: “Write a file” happened. Note writer carried on without repeating it.",
  );
  expect(sent).toEqual([{ id: "oc1", body: { outcome: "happened", comment: "" } }]);
});

test("did not happen asks for confirmation, and a high-risk action needs a note first", async () => {
  const sent = inbox([
    check({ tool: "sql_execute", tool_label: "Execute SQL write statement", tool_risk: "high",
      impact: { outcomeCheck: { ...CHECK, label: "Execute SQL write statement", approvedBy: "Ava", attempt: 2 } } as Approval["impact"] }),
  ]); // fmt: skip
  const card = await screen.findByRole("region", { name: "Selected outcome check" });
  expect(within(card).getByText("Asked a second time")).toBeTruthy();
  expect(card.textContent).toContain("It was approved by Ava before it ran.");

  fireEvent.click(within(card).getByRole("button", { name: "No, it did not happen" }));
  const confirm = within(card).getByRole("alertdialog", { name: "Carry it out again?" });
  expect(confirm.textContent).toContain("will be carried out once more");
  expect(within(confirm).getByText("Write how you checked in the note first.")).toBeTruthy();
  const again = within(confirm).getByRole("button", { name: "Carry it out again" }) as HTMLButtonElement;
  expect(again.disabled).toBe(true);

  fireEvent.change(within(card).getByLabelText(/^Note/), { target: { value: "Rows 1 and 2 unchanged in the ledger." } });
  expect(again.disabled).toBe(false);
  fireEvent.click(again);
  expect((await screen.findByRole("status")).textContent).toContain("did not happen. Note writer carried it out once more.");
  expect(sent).toEqual([{ id: "oc1", body: { outcome: "did_not_happen", comment: "Rows 1 and 2 unchanged in the ledger." } }]);
});

test("back from the confirmation sends nothing; stop the run instead ends it", async () => {
  const sent = inbox([check()]);
  const card = await screen.findByRole("region", { name: "Selected outcome check" });
  fireEvent.click(within(card).getByRole("button", { name: "No, it did not happen" }));
  fireEvent.click(within(card).getByRole("button", { name: "Back" }));
  expect(within(card).queryByRole("alertdialog")).toBeNull();
  expect(sent).toEqual([]);

  fireEvent.click(within(card).getByRole("button", { name: /Stop the run instead/ }));
  expect((await screen.findByRole("status")).textContent).toContain("The run was stopped. Nothing was repeated.");
  expect(sent).toEqual([{ id: "oc1", body: { outcome: "stop", comment: "" } }]);
});

test("someone who may not decide sees the check but cannot answer it", async () => {
  inbox([check({ canDecide: false, blocked: "Only the workspace owner and people with the approver role can decide a held action." })]);
  const card = await screen.findByRole("region", { name: "Selected outcome check" });
  expect(within(card).getByText(/Only the workspace owner/)).toBeTruthy();
  expect(within(card).queryByRole("button", { name: /it happened/ })).toBeNull();
});

test("answered checks read as their answer in the decided list, and are not offered as corrections", async () => {
  const done = (id: string, answer: string, status: Approval["status"]) =>
    check({ id, status, decided_at: iso(MIN), decided_by_name: "Ann Lee",
      impact: { outcomeCheck: { ...CHECK, answer } } as Approval["impact"] }); // fmt: skip
  inbox([], [done("oc1", "happened", "approved"), done("oc2", "did_not_happen", "rejected"), done("oc3", "stop", "rejected")]);
  fireEvent.click(await screen.findByRole("tab", { name: /Decided/ }));
  const table = await screen.findByRole("table", { name: "Decisions" });
  expect(within(table).getByText("Happened")).toBeTruthy();
  expect(within(table).getByText("Did not happen — run again")).toBeTruthy();
  expect(within(table).getByText("Run stopped")).toBeTruthy();
  expect(within(table).getAllByText("Did “Write a file” happen?")).toHaveLength(3);
  expect(within(table).queryByRole("button", { name: "Turn into a skill" })).toBeNull();
});

// --- the run page ---------------------------------------------------------------------------

const WAITING: RunDetail = {
  run: {
    id: "r1",
    agent_id: "a1",
    agent_name: "Note writer",
    status: "awaiting_outcome_check",
    stuck: false,
    trigger: "manual",
    dry_run: false,
    parent_run_id: null,
    chat_id: null,
    input: "Write the note.",
    inputs: {},
    output: null,
    error: null,
    version: 1,
    model: "gemini-2.5-flash",
    started_at: "2026-12-10T09:29:00.000Z",
    ended_at: null,
    started_by_name: "Ann Lee",
    input_tokens: 10,
    output_tokens: 5,
    cache_read_tokens: 0,
    cache_write_tokens: 0,
    cost_usd: "0.000100",
  },
  steps: [
    { id: "s1", idx: 0, kind: "approval", tool: "write_file", title: "Write a file — interrupted; did it happen?", input: null, output: null, status: "pending", duration_ms: 0 },
  ],
  approvals: [
    { id: "oc1", kind: "outcome_check", tool: "write_file", tool_label: "Write a file", tool_risk: "low", payload: { filename: "note.md", content: "x" },
      impact: { outcomeCheck: CHECK } as Approval["impact"], status: "pending", comment: null, decided_at: null, decided_by_name: null,
      canDecide: true, blocked: null, selfWouldApprove: false },
  ],
  parentRun: null,
  childRuns: [],
  deliverable: null,
}; // fmt: skip

test("a run waiting for a check says so and is answered on its page", async () => {
  let current = WAITING;
  const answers: unknown[] = [];
  fakeApi({
    extra: {
      "GET /api/runs/r1": () => ({ body: current }),
      "POST /api/approvals/oc1": (init) => {
        answers.push(JSON.parse(String(init?.body)));
        current = {
          ...WAITING,
          run: { ...WAITING.run, status: "completed", output: "Wrote the note.", ended_at: "2026-12-10T09:40:00.000Z" },
          approvals: [{ ...WAITING.approvals[0]!, status: "approved", decided_by_name: "Ann Lee",
            impact: { outcomeCheck: { ...CHECK, answer: "happened" } } as Approval["impact"] }],
        }; // fmt: skip
        return { body: { ok: true, runId: "r1", outcome: "happened", resumeError: null } };
      },
    },
  });
  renderApp("/runs/r1");
  const card = (await screen.findByRole("heading", { name: "Did “Write a file” happen?" })).closest("section") as HTMLElement;
  expect(screen.getAllByText("Waiting for a check").length).toBeGreaterThan(0);
  expect(within(card).queryByRole("button", { name: /Approve/ })).toBeNull();
  fireEvent.click(within(card).getByRole("button", { name: /Yes, it happened/ }));
  expect(await screen.findByText(/happened\. Note writer carried on without repeating it\./)).toBeTruthy();
  expect(answers).toEqual([{ outcome: "happened", comment: "" }]);
  // Read again: the decisions list shows the answer.
  expect(await screen.findByText("Happened")).toBeTruthy();
});
