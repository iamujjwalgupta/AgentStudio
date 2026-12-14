/**
 * @vitest-environment-options {"url": "http://localhost:5190/"}
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { StrictMode } from "react";
import { MemoryRouter, useRoutes } from "react-router-dom";
import { vi } from "vitest";
import { routes } from "@/app/router";
import { fakeApi, renderApp } from "@/test/renderApp";

const PAGE = {
  agent: { id: "a1", name: "Payment checker", purpose: "Checks payment runs.", published: true, retired: false },
  inputs: [
    { key: "payment_run", label: "Payment run", hint: "", type: "file", required: true, accept: ["csv"] },
    { key: "period", label: "Period", hint: "", type: "text", required: false },
  ],
};

const TURN = {
  runId: "r1",
  message: "Find duplicates",
  files: ["march.csv"],
  values: { payment_run: "march.csv", period: "Q1" },
  status: "awaiting_approval",
  stuck: false,
  dryRun: false,
  output: "Two **duplicates** found.",
  error: null,
  startedAt: "2026-12-02T14:37:00.000Z",
  endedAt: null,
  steps: [{ kind: "tool", tool: "read_document", title: "Read march.csv", status: "done", ms: 1200 }],
  deliverable: null,
  approvals: [
    {
      id: "ap1", tool: "send_email", label: "Send an email", risk: "medium", status: "pending", comment: null,
      payload: { to: "ap@example.test", subject: "Duplicates", body: "See attached." }, blocked: null, selfWouldApprove: false,
    },
  ],
};

const CHATS = [{ id: "c1", title: "Find duplicates", updated_at: "2026-12-02T14:37:00.000Z", last_status: "awaiting_approval", turns: 1 }];

function writes(calls: string[]) {
  return calls.filter((c) => !c.startsWith("GET "));
}

function Routes() {
  return useRoutes(routes);
}

test("opening a conversation shows its turns and the held action, and writes nothing", async () => {
  const api = fakeApi({
    extra: {
      "GET /api/agents/a1/chat": () => ({ body: PAGE }),
      "GET /api/chats": () => ({ body: { chats: CHATS } }),
      "GET /api/chats/c1": () => ({ body: { chat: { id: "c1" }, turns: [TURN] } }),
    },
  });
  render(
    <StrictMode>
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter initialEntries={["/agents/a1/chat?c=c1"]}>
          <Routes />
        </MemoryRouter>
      </QueryClientProvider>
    </StrictMode>,
  );
  expect(await screen.findByRole("heading", { name: "Payment checker" })).toBeTruthy();
  expect(await screen.findByText("Find duplicates", { selector: ".ch-bubble p" })).toBeTruthy();
  expect(screen.getByText("march.csv", { selector: ".ch-file" })).toBeTruthy();
  expect(screen.getByText("duplicates", { selector: "strong" })).toBeTruthy();
  const held = screen.getByText("Needs a decision").closest("section")!;
  expect(within(held).getByText("Send an email")).toBeTruthy();
  // The period given before is carried into the details, and the file it used is shown.
  expect(screen.getByText("march.csv", { selector: ".ch-slot b" })).toBeTruthy();
  expect(screen.getByRole("link", { name: "Open builder" }).getAttribute("href")).toBe("/agents/a1");
  expect(screen.getByRole("link", { name: /Run details/ }).getAttribute("href")).toBe("/runs/r1");
  expect(api.calls).toContain("GET /api/chats?agentId=a1");
  expect(writes(api.calls)).toEqual([]);
});

test("approving from the conversation records the decision and reads the turn again", async () => {
  const decided: unknown[] = [];
  let turn: any = TURN;
  fakeApi({
    extra: {
      "GET /api/agents/a1/chat": () => ({ body: PAGE }),
      "GET /api/chats": () => ({ body: { chats: CHATS } }),
      "GET /api/chats/c1": () => ({ body: { chat: { id: "c1" }, turns: [turn] } }),
      "POST /api/approvals/ap1": (init) => {
        decided.push(JSON.parse(String(init?.body)));
        turn = { ...TURN, status: "completed", endedAt: "2026-12-02T14:38:00.000Z", approvals: [{ ...TURN.approvals[0], status: "approved" }] };
        return { body: { ok: true } };
      },
    },
  });
  renderApp("/agents/a1/chat?c=c1");
  fireEvent.change(await screen.findByPlaceholderText(/Note — optional/), { target: { value: "  Fine  " } });
  fireEvent.click(screen.getByRole("button", { name: /Approve/ }));
  expect(await screen.findByText(/Send an email — approved/)).toBeTruthy();
  expect(decided).toEqual([{ decision: "approved", comment: "Fine" }]);
});

test("a new conversation uploads the file, starts the chat and opens it", async () => {
  const started: any[] = [];
  const api = fakeApi({
    extra: {
      "GET /api/agents/a1/chat": () => ({ body: PAGE }),
      "GET /api/chats": () => ({ body: { chats: [] } }),
      "POST /api/documents": () => ({ body: { document: { name: "april.csv" } } }),
      "POST /api/chats": (init) => {
        started.push(JSON.parse(String(init?.body)));
        return { status: 202, body: { chatId: "c9", runId: "r9" } };
      },
      "GET /api/chats/c9": () => ({ body: { chat: { id: "c9" }, turns: [{ ...TURN, runId: "r9", status: "running", approvals: [], output: null, message: "Check April" }] } }),
    },
  });
  renderApp("/agents/a1/chat");
  expect(await screen.findByText(/None yet/)).toBeTruthy();
  const box = screen.getByPlaceholderText(/Tell Payment checker what you need, and attach the file/);
  fireEvent.change(box, { target: { value: "Check April" } });
  // The file is required: nothing is sent without it.
  fireEvent.keyDown(box, { key: "Enter" });
  expect(await screen.findByText("Payment checker needs Payment run to start.")).toBeTruthy();
  const slot = screen.getByText(/Payment run · required/).closest("label")!;
  const wrong = new File(["x"], "april.pdf", { type: "application/pdf" });
  fireEvent.change(slot.querySelector("input")!, { target: { files: [wrong] } });
  expect(screen.getByText("Payment run takes .csv, .tsv files; april.pdf is not one of them.")).toBeTruthy();
  fireEvent.change(slot.querySelector("input")!, { target: { files: [new File(["a,b"], "april.csv", { type: "text/csv" })] } });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  expect(await screen.findByText("Check April", { selector: ".ch-bubble p" })).toBeTruthy();
  expect(started).toEqual([{ agentId: "a1", message: "Check April", values: { payment_run: "april.csv" }, dryRun: false }]);
  expect(writes(api.calls)).toEqual(["POST /api/documents", "POST /api/chats"]);
  await waitFor(() => expect(api.calls).toContain("GET /api/chats/c9"));
});

test("a refused follow-up says why", async () => {
  fakeApi({
    extra: {
      "GET /api/agents/a1/chat": () => ({ body: PAGE }),
      "GET /api/chats": () => ({ body: { chats: CHATS } }),
      "GET /api/chats/c1": () => ({ body: { chat: { id: "c1" }, turns: [{ ...TURN, status: "completed", approvals: [] }] } }),
      "POST /api/chats/c1": () => ({ status: 402, body: { error: "This month's limit is reached." } }),
    },
  });
  renderApp("/agents/a1/chat?c=c1");
  const box = await screen.findByPlaceholderText(/Ask a follow-up/);
  fireEvent.change(box, { target: { value: "And by vendor?" } });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  expect(await screen.findByText("This month's limit is reached.")).toBeTruthy();
  expect((box as HTMLTextAreaElement).value).toBe("And by vendor?");
});

test("deleting a conversation asks first", async () => {
  const api = fakeApi({
    extra: {
      "GET /api/agents/a1/chat": () => ({ body: PAGE }),
      "GET /api/chats": () => ({ body: { chats: CHATS } }),
      "DELETE /api/chats/c1": () => ({ body: { ok: true } }),
    },
  });
  const ask = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValueOnce(true);
  renderApp("/agents/a1/chat");
  fireEvent.click(await screen.findByRole("button", { name: "Delete Find duplicates" }));
  expect(writes(api.calls)).toEqual([]);
  fireEvent.click(screen.getByRole("button", { name: "Delete Find duplicates" }));
  await waitFor(() => expect(writes(api.calls)).toEqual(["DELETE /api/chats/c1"]));
  expect(ask.mock.calls[0]![0]).toBe("Delete “Find duplicates”? The runs stay in the run history.");
});

test("an agent that is not there", async () => {
  fakeApi({ extra: { "GET /api/agents/zz/chat": () => ({ status: 404, body: { error: "Not found" } }) } });
  renderApp("/agents/zz/chat");
  expect(await screen.findByText("Agent not found")).toBeTruthy();
});

test("a finished turn whose outputs disagree with what the agent did is marked for review", async () => {
  const reviewed = {
    ...TURN,
    status: "completed",
    endedAt: "2026-12-02T14:38:00.000Z",
    approvals: [],
    review: {
      status: "needs_review",
      issues: [{ check: "copies", message: "The result says 15 lines were removed, but checked.csv leaves out 0." }],
    },
  };
  fakeApi({
    extra: {
      "GET /api/agents/a1/chat": () => ({ body: PAGE }),
      "GET /api/chats": () => ({ body: { chats: CHATS } }),
      "GET /api/chats/c1": () => ({ body: { chat: { id: "c1" }, turns: [reviewed] } }),
    },
  });
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={["/agents/a1/chat?c=c1"]}>
        <Routes />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  expect(await screen.findByText(/Done – needs review/)).toBeTruthy();
  const banner = screen.getByRole("alert");
  expect(banner.textContent).toContain("The result says 15 lines were removed, but checked.csv leaves out 0.");
});

test("a finished turn shows its files first and a short summary; the dashboard waits to be asked for", async () => {
  const turn = {
    ...TURN,
    status: "completed",
    endedAt: "2026-12-02T14:38:00.000Z",
    output: "Done: 14 lines removed and 10 invoices held.",
    approvals: [{ ...TURN.approvals[0]!, status: "approved", decidedByName: "Ann Lee", impact: { summary: "Set payment hold on 10 invoices" } }],
    outputs: [{ id: "f1", name: "Payment run check.docx", ext: "docx", sizeBytes: 43008, url: "/api/documents/f1", createdAt: "2026-12-02T14:37:50.000Z" }],
    deliverable: {
      id: "d1",
      spec: {
        title: "Payment run check", summary: "14 of 145 lines removed; 10 invoices held.", currency: "INR",
        kpis: [{ label: "Left to pay", value: 40023950.72, format: "currency" }], charts: [], findings: [], actions: [], sources: [],
        tables: [{ title: "Removed lines", columns: [{ key: "row_no", label: "Row" }], rows: [{ row_no: 13 }] }],
        generatedAt: "2026-12-02T14:38:00.000Z", view: "summary",
      },
    },
  };
  fakeApi({
    extra: {
      "GET /api/agents/a1/chat": () => ({ body: PAGE }),
      "GET /api/chats": () => ({ body: { chats: CHATS } }),
      "GET /api/chats/c1": () => ({ body: { chat: { id: "c1" }, turns: [turn] } }),
    },
  });
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={["/agents/a1/chat?c=c1"]}>
        <Routes />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  const files = await screen.findByRole("list", { name: "Files from this run" });
  expect(files.textContent).toContain("Payment run check.docx");
  expect(files.textContent).toContain("Main deliverable");
  const card = screen.getByRole("region", { name: "Result summary" });
  expect(card.textContent).toContain("14 of 145 lines removed; 10 invoices held.");
  expect(card.textContent).toContain("Set payment hold on 10 invoices — approved by Ann Lee");
  // The agent's own words and the dashboard are there on request, not in the way.
  expect(screen.queryByText("Done: 14 lines removed and 10 invoices held.")).toBeNull();
  expect(document.querySelector(".ch-result")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Full answer" }));
  expect(screen.getByText("Done: 14 lines removed and 10 invoices held.")).toBeTruthy();
});

test("a turn waiting for someone to confirm whether an action happened holds the conversation", async () => {
  const checking = { ...TURN, status: "awaiting_outcome_check", approvals: [] };
  fakeApi({
    extra: {
      "GET /api/agents/a1/chat": () => ({ body: PAGE }),
      "GET /api/chats": () => ({ body: { chats: [{ ...CHATS[0], last_status: "awaiting_outcome_check" }] } }),
      "GET /api/chats/c1": () => ({ body: { chat: { id: "c1" }, turns: [checking] } }),
    },
  });
  renderApp("/agents/a1/chat?c=c1");
  const box = (await screen.findByPlaceholderText(/Answer the check in Approvals/)) as HTMLTextAreaElement;
  fireEvent.change(box, { target: { value: "and now?" } });
  const send = screen.getByRole("button", { name: /Send/ }) as HTMLButtonElement;
  expect(send.disabled).toBe(true);
});

test("a turn waiting for a decision can be cancelled from the conversation", async () => {
  let turn: any = TURN;
  const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);
  const api = fakeApi({
    extra: {
      "GET /api/agents/a1/chat": () => ({ body: PAGE }),
      "GET /api/chats": () => ({ body: { chats: CHATS } }),
      "GET /api/chats/c1": () => ({ body: { chat: { id: "c1" }, turns: [turn] } }),
      "POST /api/runs/r1/cancel": () => {
        turn = { ...TURN, status: "cancelled", endedAt: "2026-12-02T14:38:00.000Z", approvals: [{ ...TURN.approvals[0], status: "rejected", comment: "cancelled" }] };
        return { body: { status: "cancelled" } };
      },
    },
  });
  renderApp("/agents/a1/chat?c=c1");
  fireEvent.click(await screen.findByRole("button", { name: /^Cancel$/ }));
  expect(confirm).toHaveBeenCalled();
  expect(await screen.findByText("Cancelled", { selector: ".ch-state" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: /^Cancel$/ })).toBeNull();
  expect(writes(api.calls)).toEqual(["POST /api/runs/r1/cancel"]);
  confirm.mockRestore();
});

test("a working turn asked to cancel says it is stopping until its next step", async () => {
  const working = { ...TURN, status: "running", output: null, approvals: [] };
  const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);
  fakeApi({
    extra: {
      "GET /api/agents/a1/chat": () => ({ body: PAGE }),
      "GET /api/chats": () => ({ body: { chats: [{ ...CHATS[0], last_status: "running" }] } }),
      "GET /api/chats/c1": () => ({ body: { chat: { id: "c1" }, turns: [working] } }),
      "POST /api/runs/r1/cancel": () => ({ body: { status: "running" } }),
    },
  });
  renderApp("/agents/a1/chat?c=c1");
  fireEvent.click(await screen.findByRole("button", { name: /^Cancel$/ }));
  const stopping = (await screen.findByRole("button", { name: /Stopping/ })) as HTMLButtonElement;
  expect(stopping.disabled).toBe(true);
  confirm.mockRestore();
});

test("cancelling asks first, and a finished turn has nothing to cancel", async () => {
  const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
  const done = { ...TURN, runId: "r0", status: "completed", endedAt: "2026-12-02T14:36:00.000Z", approvals: [] };
  const api = fakeApi({
    extra: {
      "GET /api/agents/a1/chat": () => ({ body: PAGE }),
      "GET /api/chats": () => ({ body: { chats: CHATS } }),
      "GET /api/chats/c1": () => ({ body: { chat: { id: "c1" }, turns: [done, TURN] } }),
    },
  });
  renderApp("/agents/a1/chat?c=c1");
  const buttons = await screen.findAllByRole("button", { name: /^Cancel$/ });
  expect(buttons).toHaveLength(1); // only the turn still waiting
  fireEvent.click(buttons[0]);
  expect(confirm).toHaveBeenCalled();
  expect(writes(api.calls)).toEqual([]);
  confirm.mockRestore();
});
