import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import type { IncomingShare, OutgoingShare, SharesList } from "@/api/client";
import { row } from "@/test/agents";
import { EMPTY_LIST, fakeApi, renderApp } from "@/test/renderApp";

const HOUR = 3600_000;
const iso = (msAgo: number) => new Date(Date.now() - msAgo).toISOString();

const incoming = (over: Partial<IncomingShare>): IncomingShare => ({
  id: "i1",
  agent_name: "Invoice matcher",
  spec: { purpose: "Matches invoices to POs.", steps: [1, 2, 3], trigger: { type: "schedule" } },
  note: "",
  status: "pending",
  from_user_name: "Ann Lee",
  from_org_name: "Acme Finance",
  created_at: iso(2 * HOUR),
  decided_at: null,
  accepted_agent_id: null,
  source_version: 2,
  tool_labels: ["Query a database", "Post to Slack"],
  ...over,
});

const outgoing = (over: Partial<OutgoingShare>): OutgoingShare => ({
  id: "o1",
  agent_id: "a9",
  agent_name: "Close checker",
  note: "",
  status: "pending",
  created_at: iso(30 * 60_000),
  decided_at: null,
  source_version: null,
  to_email: "dan@example.test",
  to_name: "Dan Ray",
  to_org_name: "Dan Ltd",
  ...over,
});

/** A shares API that keeps state, as the real one does. */
function sharesApi(initial: Partial<SharesList>, opts: { failWithdraw?: string } = {}) {
  const state: SharesList = { incoming: [], outgoing: [], workspace: "Cat Co", ...initial };
  const calls: string[] = [];
  const handlers = {
    "GET /api/shares": () => ({ body: structuredClone(state) }),
    "POST /api/shares/i1": (init: RequestInit | undefined) => {
      const { action } = JSON.parse(String(init?.body));
      calls.push(`${action} i1`);
      const s = state.incoming.find((x) => x.id === "i1")!;
      s.status = action === "accept" ? "accepted" : "declined";
      s.decided_at = new Date().toISOString();
      if (action === "accept") s.accepted_agent_id = "new-agent";
      return { body: { ok: true, status: s.status, ...(action === "accept" ? { agentId: "new-agent" } : {}) } };
    },
    "DELETE /api/shares/o1": () => {
      calls.push("withdraw o1");
      if (opts.failWithdraw) return { status: 409, body: { detail: opts.failWithdraw } };
      state.outgoing[0]!.status = "revoked";
      state.outgoing[0]!.decided_at = new Date().toISOString();
      return { body: { ok: true } };
    },
    "GET /api/agents/list": () => ({
      body: {
        ...EMPTY_LIST,
        agents: [
          row({ id: "a1", name: "Invoice matcher", published_ver: 3 }),
          row({ id: "a2", name: "Board notes", status: "draft", published_ver: null }),
          row({ id: "a3", name: "Old one", status: "retired" }),
        ],
      },
    }),
    "POST /api/shares": (init: RequestInit | undefined) => {
      const body = JSON.parse(String(init?.body));
      calls.push(`share ${body.agentId} ${body.email}`);
      state.outgoing.unshift(outgoing({ id: "o2", agent_id: body.agentId, agent_name: "Board notes", to_name: "Eve" }));
      return { body: { ok: true, id: "o2", to: { name: "Eve", org: "Eve Org" } } };
    },
  };
  return { handlers, calls };
}

test("an offer waiting for you says who sent what, and accepting adds a draft", async () => {
  const s = sharesApi({
    incoming: [
      incoming({ note: "for month end" }),
      incoming({ id: "i2", agent_name: "Old offer", status: "accepted", accepted_agent_id: "kept", decided_at: iso(48 * HOUR) }),
      incoming({ id: "i3", agent_name: "Pulled offer", status: "revoked", decided_at: iso(24 * HOUR) }),
    ],
  });
  const { calls } = fakeApi({ extra: { ...s.handlers, "GET /api/nav-counts": () => ({ body: { approvals: 0, shares: 1, running: 0 } }) } });
  renderApp("/shares");

  const card = await screen.findByRole("region", { name: "Invoice matcher" });
  expect(card.textContent).toContain("Ann Lee sent you an agent");
  expect(card.textContent).toContain("Acme Finance · 2 h ago");
  expect(within(card).getByText("“for month end”")).toBeTruthy();
  expect(within(card).getByText("Published v2")).toBeTruthy();
  expect(within(card).getByText("Runs on a schedule")).toBeTruthy();
  expect(within(card).getByText("Query a database, Post to Slack")).toBeTruthy();
  expect(card.textContent).toContain("A draft copy is added to Cat Co, owned by you.");
  expect(screen.getByRole("tab", { name: /Received/ }).textContent).toBe("Received 1");

  const earlier = screen.getByRole("table", { name: "Earlier offers" });
  expect(within(earlier).getByText("Withdrawn by sender")).toBeTruthy();
  expect(within(earlier).getByRole("link", { name: "Open agent" }).getAttribute("href")).toBe(
    "http://localhost:3000/agents/kept",
  );

  fireEvent.click(within(card).getByRole("button", { name: /Accept into Cat Co/ }));
  const note = await screen.findByRole("status");
  expect(note.textContent).toContain("“Invoice matcher” is now a draft in Cat Co.");
  expect(within(note).getByRole("link", { name: "Open the agent" }).getAttribute("href")).toBe(
    "http://localhost:3000/agents/new-agent",
  );
  expect(s.calls).toEqual(["accept i1"]);
  // Read again: the card has gone into the history, and the rail's count is refreshed.
  await waitFor(() => expect(screen.queryByRole("region", { name: "Invoice matcher" })).toBeNull());
  expect(calls.filter((c) => c === "GET /api/nav-counts").length).toBeGreaterThan(1);
});

test("declining asks first", async () => {
  const s = sharesApi({ incoming: [incoming({})] });
  fakeApi({ extra: s.handlers });
  renderApp("/shares");
  const card = await screen.findByRole("region", { name: "Invoice matcher" });
  fireEvent.click(within(card).getByRole("button", { name: "Decline" }));
  const dialog = screen.getByRole("dialog", { name: "Decline “Invoice matcher”?" });
  expect(dialog.textContent).toContain("Ann Lee is told you declined. Nothing is added to your workspace.");
  fireEvent.keyDown(window, { key: "Escape" });
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(s.calls).toEqual([]);

  fireEvent.click(within(card).getByRole("button", { name: "Decline" }));
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Decline" }));
  expect((await screen.findByRole("status")).textContent).toContain("Declined “Invoice matcher”.");
  expect(s.calls).toEqual(["decline i1"]);
  expect(await screen.findByText("Declined")).toBeTruthy();
});

test("with nothing received it opens on what was sent, and an offer can be withdrawn", async () => {
  const s = sharesApi({ outgoing: [outgoing({ note: "have a look" })] });
  fakeApi({ extra: s.handlers });
  renderApp("/shares");
  const sent = await screen.findByRole("table", { name: "Sent" });
  expect(screen.getByRole("tab", { name: /Sent/ }).getAttribute("aria-selected")).toBe("true");
  expect(within(sent).getByText("Draft · “have a look”")).toBeTruthy();
  expect(within(sent).getByText("dan@example.test · Dan Ltd")).toBeTruthy();
  expect(within(sent).getByText("Close checker").getAttribute("href")).toBe("http://localhost:3000/agents/a9");

  fireEvent.click(within(sent).getByRole("button", { name: "Withdraw" }));
  const dialog = screen.getByRole("dialog", { name: "Withdraw “Close checker”?" });
  expect(dialog.textContent).toContain("Dan Ray can no longer accept it.");
  fireEvent.click(within(dialog).getByRole("button", { name: "Withdraw" }));
  expect((await screen.findByRole("status")).textContent).toContain("Withdrew “Close checker”.");
  expect(await within(screen.getByRole("table", { name: "Sent" })).findByText("Withdrawn")).toBeTruthy();
  expect(within(screen.getByRole("table", { name: "Sent" })).queryByRole("button", { name: "Withdraw" })).toBeNull();
});

test("a refusal is shown in the dialog", async () => {
  const s = sharesApi({ outgoing: [outgoing({})] }, { failWithdraw: "This share was already accepted and cannot be withdrawn." });
  fakeApi({ extra: s.handlers });
  renderApp("/shares");
  fireEvent.click(within(await screen.findByRole("table", { name: "Sent" })).getByRole("button", { name: "Withdraw" }));
  const dialog = screen.getByRole("dialog");
  fireEvent.click(within(dialog).getByRole("button", { name: "Withdraw" }));
  expect(await within(dialog).findByText("This share was already accepted and cannot be withdrawn.")).toBeTruthy();
});

test("sharing from the page: choose an agent and a person", async () => {
  const s = sharesApi({});
  fakeApi({ extra: s.handlers });
  renderApp("/shares");
  expect(await screen.findByText("Nothing has been shared with you")).toBeTruthy();
  fireEvent.click(screen.getAllByRole("button", { name: /Share an agent/ })[0]!);
  const dialog = screen.getByRole("dialog", { name: "Send an agent to another workspace" });
  const picker = within(dialog).getByRole("combobox") as HTMLSelectElement;
  await waitFor(() => expect(picker.disabled).toBe(false));
  // Retired agents are not offered.
  expect([...picker.options].map((o) => o.textContent)).toEqual([
    "Choose an agent…",
    "Invoice matcher — v3",
    "Board notes — draft",
  ]);
  fireEvent.change(picker, { target: { value: "a1" } });
  expect(within(dialog).getByText("The published version (v3) is sent, not the draft.")).toBeTruthy();
  fireEvent.change(picker, { target: { value: "a2" } });
  expect(within(dialog).getByText("It has never been published, so the current draft is sent.")).toBeTruthy();
  const send = within(dialog).getByRole("button", { name: "Send" }) as HTMLButtonElement;
  expect(send.disabled).toBe(true);
  fireEvent.change(within(dialog).getByPlaceholderText("colleague@company.com"), { target: { value: "eve@example.test" } });
  fireEvent.click(send);

  expect((await screen.findByRole("status")).textContent).toContain(
    "Sent “Board notes” to Eve at Eve Org. It waits there until they accept it.",
  );
  expect(s.calls).toEqual(["share a2 eve@example.test"]);
  // It moves to what was sent, read again.
  expect(await within(await screen.findByRole("table", { name: "Sent" })).findByText("Board notes")).toBeTruthy();
});
