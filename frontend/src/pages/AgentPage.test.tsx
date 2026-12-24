/**
 * @vitest-environment-options {"url": "http://localhost:5190/"}
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { StrictMode } from "react";
import { MemoryRouter, useRoutes } from "react-router-dom";
import { vi } from "vitest";
import { routes } from "@/app/router";
import { emptySpec } from "@/lib/builder/types";
import { fakeApi, renderApp } from "@/test/renderApp";

const SPEC = {
  ...emptySpec(),
  name: "Billing Leakage Detector",
  purpose: "Finds work delivered but never invoiced.",
  domain: "Finance · OTC (Order to cash)",
  steps: ["Read the delivery record.", "Match it to invoices."],
  tools: [{ id: "read_document", gate: "auto" as const }],
};

function page(over: Record<string, unknown> = {}) {
  return {
    agentId: "a1",
    initialSpec: SPEC,
    status: "published",
    publishedVer: 1,
    updatedAt: "2026-09-05T05:02:06.741Z",
    tools: [{ id: "read_document", label: "Read an uploaded document", description: "Read a file.", risk: "low", needs: null }],
    connections: [],
    skills: [],
    versions: [{ version: 1, note: "First published version.", created_at: "2026-08-29T13:53:50.209Z", by: "Ann" }],
    runs: [
      { id: "r1", status: "completed", started_at: "2026-12-02T14:37:00.000Z", ended_at: "2026-12-02T14:37:23.000Z", input: "Begin.", trigger: "schedule", version: 1, dry_run: false, cost_usd: 0.03 },
    ],
    timezone: "UTC",
    publishedSpec: SPEC,
    canPublish: true,
    canDelete: true,
    workspaceAgents: [],
    meta: {
      ownerName: "Ann Lee",
      createdAt: "2026-08-29T13:53:50.209Z",
      nextRunAt: null,
      scheduleCaveat: "",
      pendingApprovals: 0,
      runCount: 1,
      runStats: { completed: 1, failed: 0, awaiting: 0, running: 0, costUsd: 0.03, avgMs: 23000 },
    },
    taxonomy: [],
    engines: [{ id: "gemini", label: "Google Gemini", model: "gemini-2.5-flash" }],
    skillUsage: [],
    ...over,
  };
}

function writes(calls: string[]) {
  return calls.filter((c) => !c.startsWith("GET "));
}

test("opening an agent shows it and writes nothing, even when effects run twice", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const api = fakeApi({ extra: { "GET /api/agents/a1/page": () => ({ body: page() }) } });
  // As in development: StrictMode runs each effect twice on the way in.
  render(
    <StrictMode>
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter initialEntries={["/agents/a1?tab=build&step=review"]}>
          <Routes />
        </MemoryRouter>
      </QueryClientProvider>
    </StrictMode>,
  );
  expect(((await screen.findByLabelText("Agent name")) as HTMLInputElement).value).toBe("Billing Leakage Detector");
  await act(async () => {
    await vi.advanceTimersByTimeAsync(5000);
  });
  expect(writes(api.calls)).toEqual([]);
  vi.useRealTimers();
});

function Routes() {
  return useRoutes(routes);
}

test("an edit is saved after a pause", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const saved: unknown[] = [];
  const api = fakeApi({
    extra: {
      "GET /api/agents/a1/page": () => ({ body: page() }),
      "PATCH /api/agents/a1": (init) => {
        saved.push(JSON.parse(String(init?.body)).spec);
        return { body: { agent: { id: "a1" } } };
      },
    },
  });
  renderApp("/agents/a1?tab=build&step=brief");
  const name = (await screen.findByLabelText("Agent name")) as HTMLInputElement;
  fireEvent.change(name, { target: { value: "Billing Leakage Finder" } });
  await act(async () => {
    await vi.advanceTimersByTimeAsync(2000);
  });
  expect(writes(api.calls)).toEqual(["PATCH /api/agents/a1"]);
  expect((saved[0] as { name: string }).name).toBe("Billing Leakage Finder");
  vi.useRealTimers();
});

test("going to ADK and back to Classic leaves nothing to publish", async () => {
  fakeApi({
    extra: {
      "GET /api/agents/a1/page": () => ({ body: page({ adkEnabled: true }) }),
      "PATCH /api/agents/a1": () => ({ body: { agent: { id: "a1" } } }),
    },
  });
  renderApp("/agents/a1?tab=build&step=brief");
  await screen.findByLabelText("Agent name");
  expect(screen.queryByText("Unpublished changes")).toBeNull();
  fireEvent.click(screen.getByRole("radio", { name: "ADK" }));
  expect(await screen.findByText("Unpublished changes")).toBeTruthy();
  fireEvent.click(screen.getByRole("radio", { name: "Classic" }));
  expect(screen.queryByText("Unpublished changes")).toBeNull();
});

test("an agent that is not there", async () => {
  fakeApi({ extra: { "GET /api/agents/zz/page": () => ({ status: 404, body: { error: "Not found" } }) } });
  renderApp("/agents/zz");
  expect(await screen.findByText("Agent not found")).toBeTruthy();
});

test("Health shows this agent's own figures, and is not offered before it has run", async () => {
  const none = { asked: 0, approved: 0, rejected: 0, waiting: 0, waitSeconds: null };
  const figures = { runs: 4, succeeded: 3, review: 0, failed: 1, stopped: 0, open: 0, successRate: 0.75, costUsd: 0.2, seconds: 20, secondsP95: 30, lastRunAt: null, approvals: none };
  const asked: string[] = [];
  const health = {
    "GET /api/agents/a1/health": (_i: RequestInit | undefined, url: URL) => {
      asked.push(url.search);
      return { body: { days: 30, since: "2026-11-24T00:00:00Z", now: figures, before: { ...figures, runs: 0, successRate: null }, daily: [], tools: [], skills: [], failures: [], unknownOutcomes: { open: 0, settled: 0 }, attention: [] } };
    },
  };
  fakeApi({ extra: { "GET /api/agents/a1/page": () => ({ body: page() }), ...health } });
  renderApp("/agents/a1?tab=health");
  expect((await screen.findByRole("group", { name: "At a glance" })).textContent).toContain("Success rate75%");
  expect(screen.getByRole("button", { name: "Health" }).getAttribute("aria-current")).toBe("true");
  expect(asked).toEqual(["?days=30"]);
  cleanup();
  fakeApi({ extra: { "GET /api/agents/a1/page": () => ({ body: page({ runs: [], meta: { ...page().meta, runCount: 0 } }) }) } });
  renderApp("/agents/a1");
  await screen.findByRole("button", { name: /Build/ });
  expect(screen.queryByRole("button", { name: "Health" })).toBeNull();
});
