/**
 * @vitest-environment-options {"url": "http://localhost:5190/"}
 */
import { act, cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { vi } from "vitest";
import { draftName } from "@/components/builder/NewAgentStart";
import { fakeApi, renderApp } from "@/test/renderApp";

function start(over: Record<string, unknown> = {}) {
  return {
    templates: [
      { name: "AP checker", brief: "Check vendor payments for duplicates.", domain: "Finance · AP (Accounts payable)", process: "AP" },
      { name: "AP aging", brief: "Age the payables.", domain: "Finance · AP (Accounts payable)", process: "AP" },
      { name: "Collections", brief: "Chase overdue invoices.", domain: "Finance · OTC (Order to cash)", process: "OTC" },
    ],
    defaultKey: { provider: "anthropic", providerConnectionId: "c-claude" },
    ctx: {
      tools: [{ id: "sql_query", label: "Query a database", description: "Run SQL.", risk: "low", needs: "postgres" }],
      connections: [{ id: "c1", name: "AP Ledger", kind: "postgres", config: {} }],
      skills: [],
      workspaceAgents: [],
      timezone: "UTC",
      canPublish: true,
      taxonomy: [],
      skillUsage: [],
      engines: [{ id: "anthropic", label: "Anthropic Claude", model: "claude-x", connectionId: "c-claude", connectionName: "Claude" }],
    },
    ...over,
  };
}

function writes(calls: string[]) {
  return calls.filter((c) => !c.startsWith("GET "));
}

test("the start page offers live briefs by process, copies one in, and saves nothing", async () => {
  const api = fakeApi({ extra: { "GET /api/agents/start": () => ({ body: start() }) } });
  renderApp("/agents/new");
  expect(await screen.findByRole("heading", { name: "What should this agent do?" })).toBeTruthy();
  expect(screen.getByRole("heading", { name: "Start from a live agent's brief" })).toBeTruthy();
  // "All" shows one per process; a process shows all of its own.
  expect(screen.getByText("AP checker")).toBeTruthy();
  expect(screen.queryByText("AP aging")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "AP" }));
  expect(screen.getByText("AP aging")).toBeTruthy();
  expect(screen.queryByText("Collections")).toBeNull();

  fireEvent.click(screen.getByText("AP aging").closest("button")!);
  expect((screen.getByLabelText("What should this agent do?") as HTMLTextAreaElement).value).toBe("Age the payables.");
  expect(writes(api.calls)).toEqual([]);
});

test("an empty workspace starts from examples", async () => {
  fakeApi({ extra: { "GET /api/agents/start": () => ({ body: start({ templates: [] }) }) } });
  renderApp("/agents/new");
  expect(await screen.findByRole("heading", { name: "Or start from an example" })).toBeTruthy();
  expect(screen.getByText(/pull last week's support tickets/)).toBeTruthy();
});

test("drafting a brief opens the builder on the drafted agent, on the workspace key, still unsaved", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const briefs: string[] = [];
  const api = fakeApi({
    extra: {
      "GET /api/agents/start": () => ({ body: start() }),
      "POST /api/compile": (init) => {
        briefs.push(JSON.parse(String(init?.body)).brief);
        return { body: { spec: { name: "Duplicate finder", purpose: "Finds duplicates.", steps: ["Read.", "Match."], tools: [] } } };
      },
    },
  });
  renderApp("/agents/new");
  fireEvent.change(await screen.findByLabelText("What should this agent do?"), { target: { value: "Find duplicate invoices." } });
  fireEvent.click(screen.getByRole("button", { name: /Draft this agent/ }));
  expect(((await screen.findByLabelText("Agent name")) as HTMLInputElement).value).toBe("Duplicate finder");
  expect(briefs).toEqual(["Find duplicate invoices."]);
  await act(async () => {
    await vi.advanceTimersByTimeAsync(5000);
  });
  // A new agent is only written when it is saved or published.
  expect(writes(api.calls)).toEqual(["POST /api/compile"]);
  vi.useRealTimers();
});

test("a new agent starts on the runtime the server names, Classic when it names none", async () => {
  const startedOn = async (over: Record<string, unknown>) => {
    const saved: any[] = [];
    const { ctx } = start();
    fakeApi({
      extra: {
        "GET /api/agents/start": () => ({ body: start({ ctx: { ...ctx, ...over } }) }),
        "POST /api/agents": (init) => {
          saved.push(JSON.parse(String(init?.body)).spec);
          return { body: { agent: { id: "a-new" } } };
        },
      },
    });
    renderApp("/agents/new");
    fireEvent.change(await screen.findByLabelText("What should this agent do?"), { target: { value: "Match receipts." } });
    fireEvent.click(screen.getAllByRole("link", { name: /Agents/ }).find((a) => a.classList.contains("ab-back"))!);
    fireEvent.click(await screen.findByRole("button", { name: /Save/ }));
    await waitFor(() => expect(saved).toHaveLength(1));
    cleanup();
    return saved[0].runtime;
  };
  expect(await startedOn({ adkEnabled: true, newAgents: "adk" })).toBe("adk");
  expect(await startedOn({ adkEnabled: true, newAgents: "classic" })).toBeUndefined();
  expect(await startedOn({})).toBeUndefined();
});

test("a drafting failure is shown and the brief kept", async () => {
  fakeApi({
    extra: {
      "GET /api/agents/start": () => ({ body: start() }),
      "POST /api/compile": () => ({ status: 500, body: { error: "Drafting needs a workspace AI key." } }),
    },
  });
  renderApp("/agents/new");
  const box = (await screen.findByLabelText("What should this agent do?")) as HTMLTextAreaElement;
  fireEvent.change(box, { target: { value: "Find duplicates." } });
  fireEvent.click(screen.getByRole("button", { name: /Draft this agent/ }));
  expect(await screen.findByText("Drafting needs a workspace AI key.")).toBeTruthy();
  expect(box.value).toBe("Find duplicates.");
});

test("leaving with a typed brief offers to keep it as a named draft", async () => {
  const saved: any[] = [];
  fakeApi({
    extra: {
      "GET /api/agents/start": () => ({ body: start() }),
      "POST /api/agents": (init) => {
        saved.push(JSON.parse(String(init?.body)).spec);
        return { body: { agent: { id: "a-new" } } };
      },
    },
  });
  renderApp("/agents/new");
  fireEvent.change(await screen.findByLabelText("What should this agent do?"), {
    target: { value: "reconcile weekly collections against open invoices and flag the rest. Then email." },
  });
  fireEvent.click(screen.getAllByRole("link", { name: /Agents/ }).find((a) => a.classList.contains("ab-back"))!);
  fireEvent.click(await screen.findByRole("button", { name: /Save/ }));
  await waitFor(() => expect(saved).toHaveLength(1));
  expect(saved[0].name).toBe("Draft: Reconcile weekly collections against open invoices and…");
  expect(saved[0].provider).toBe("anthropic");
  expect(saved[0].providerConnectionId).toBe("c-claude");
});

test("a draft's name comes from the brief's first words", () => {
  expect(draftName("  check   payments  ")).toBe("Draft: Check payments");
  // As in the Next.js app: a trimmed full stop counts as shortening.
  expect(draftName("check payments. Then more")).toBe("Draft: Check payments…");
  expect(draftName("")).toBe("Untitled agent");
});
