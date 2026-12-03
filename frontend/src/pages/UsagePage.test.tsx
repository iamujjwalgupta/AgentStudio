/**
 * @vitest-environment-options {"url": "http://localhost:5190/"}
 * At the new app's address, so a link that should open the current app (3000)
 * cannot pass by accident.
 */
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import type { UsageLimit, UsageOverview } from "@/api/client";
import { fakeApi, renderApp } from "@/test/renderApp";

const limit = (over: Partial<UsageLimit>): UsageLimit => ({
  scope: "provider", target: "gemini", period: "month", max_tokens: 1_000_000, max_usd: null, updated_by: "Ann Lee",
  updated_at: "2026-12-01T09:00:00.000Z", name: "Google Gemini key", used: { tokens: 850_000, usd: 1.2 }, share: 0.85,
  resetsAt: "2027-01-01T00:00:00.000Z", ...over,
});

const day = (d: string, provider: "gemini" | "anthropic", input: number) => ({ day: d, provider, input, output: 10, cache: 0, usd: 0.01 });

const DATA: UsageOverview = {
  monthStart: "2026-12-01T00:00:00.000Z",
  nextMonth: "2027-01-01T00:00:00.000Z",
  providers: [
    { provider: "gemini", configured: true, calls: 40, runs: 8, input: 800_000, output: 50_000, cacheRead: 200_000, cacheWrite: 0,
      tokens: 1_050_000, usd: 1.2, projectedTokens: 9_000_000, projectedUsd: 10.5, cacheSavingsUsd: 0.22,
      today: { tokens: 12_000, usd: 0.02 } },
    { provider: "openai", configured: false, calls: 3, runs: 1, input: 100, output: 20, cacheRead: 0, cacheWrite: 0, tokens: 120,
      usd: 0.001, projectedTokens: 1000, projectedUsd: 0.01, cacheSavingsUsd: 0, today: { tokens: 0, usd: 0 } },
  ],
  limits: [
    limit({}),
    limit({ scope: "agent", target: "a-1", period: "day", max_tokens: null, max_usd: 5, name: "Invoice matcher",
            used: { tokens: 100, usd: 6 }, share: 1.2 }),
  ],
  daily: [day("2026-12-01", "gemini", 500), day("2026-12-01", "anthropic", 0), day("2026-12-02", "gemini", 0), day("2026-12-02", "anthropic", 0)],
  byAgent: [{ id: "a-1", name: "Invoice matcher", status: "published", tokens: 900_000, usd: 1.1, calls: 30, runs: 6 }],
  byFeature: [{ feature: "agent_run", label: "Agent runs", tokens: 1_000_000, usd: 1.1, calls: 38 }],
  byUser: [{ id: null, name: "Scheduled or system", tokens: 1_000, usd: 0.1, calls: 2 }],
  byModel: [{ provider: "gemini", model: "", tokens: 5, usd: 0, calls: 1 }],
  heaviestRuns: [{ id: "r-1", agent_id: "a-1", agent: "Invoice matcher", status: "awaiting_approval", started_at: "2026-12-02T08:00:00.000Z",
                   tokens: 400_000, usd: 0.5 }],
  alerts: [{ scope: "provider", target: "openai", name: "OpenAI key", period: "month", level: 80, detail: "At 80% of 1M tokens",
             at: "2026-12-02T09:00:00.000Z" }],
  agents: [{ id: "a-1", name: "Invoice matcher" }, { id: "a-2", name: "Close checker" }],
  canManage: true,
  timezone: "UTC",
};

function usageApi(data: UsageOverview = DATA, refuse = false) {
  const asked: string[] = [];
  const saved: unknown[] = [];
  return {
    asked,
    saved,
    handlers: {
      "GET /api/usage": (_i: RequestInit | undefined, url: URL) => {
        asked.push(url.search);
        return { body: data };
      },
      "PUT /api/usage/limits": (init: RequestInit | undefined) => {
        const body = JSON.parse(String(init?.body));
        saved.push(body);
        return refuse
          ? { status: 403, body: { detail: "Only the workspace owner and admins can change usage limits." } }
          : { body: { ok: true } };
      },
    },
  };
}

test("each key shows its usage, its limits and where it is heading", async () => {
  fakeApi({ extra: usageApi().handlers });
  renderApp("/usage");
  const gemini = await screen.findByRole("region", { name: "Google Gemini" });
  expect(gemini.textContent).toContain("Near the limit");
  expect(gemini.textContent).toContain("1.1Mtokens this month$1.20estimated cost12ktoday");
  expect(gemini.textContent).toContain("Monthly limit · 1.0M tokens85%");
  expect(gemini.textContent).toContain("Projected month-end: 9.0M tokens · $10.50 — on course to pass the monthly limit");
  expect(gemini.textContent).toContain("Caching saved $0.22");
  expect(within(gemini).getByRole("button", { name: "Edit monthly limit" })).toBeTruthy();
  expect(within(gemini).getByRole("button", { name: "Add a daily limit" })).toBeTruthy();

  const openai = screen.getByRole("region", { name: "OpenAI" });
  expect(openai.textContent).toContain("Key removed — past usage only");
  expect(openai.textContent).toContain("Not set up");
  expect(openai.textContent).toContain("No limit on this key");

  expect(screen.getByRole("group", { name: "This month" }).textContent).toContain("43Model calls");
  expect(screen.getByText(/This month runs from 01 Dec to 31 Dec/)).toBeTruthy();
});

test("links open agents and runs in the current app, adding a key here; exports come from the new API", async () => {
  fakeApi({ extra: usageApi({ ...DATA, providers: [{ ...DATA.providers[0]!, configured: false, calls: 0 }] }).handlers });
  renderApp("/usage");
  await screen.findByRole("region", { name: "Google Gemini" });
  expect(window.location.origin).toBe("http://localhost:5190");
  // Connections is in this app now.
  expect(screen.getByRole("link", { name: "Add the key" }).getAttribute("href")).toBe("/connections?add=gemini");
  const limits = screen.getByRole("region", { name: "Limits" });
  expect(within(limits).getByRole("link", { name: "Invoice matcher" }).getAttribute("href")).toBe("http://localhost:3000/agents/a-1");
  const runs = screen.getByRole("region", { name: "Heaviest runs" });
  expect(within(runs).getByRole("link").getAttribute("href")).toBe("http://localhost:3000/runs/r-1");
  expect(runs.textContent).toContain("awaiting approval");
  expect(screen.getByRole("link", { name: "Export this month" }).getAttribute("href")).toBe("/api/usage/export");
  expect(screen.getByRole("link", { name: "Last month" }).getAttribute("href")).toBe("/api/usage/export?month=previous");
});

test("the breakdowns, the chart's key and range, and the alerts", async () => {
  const api = usageApi();
  fakeApi({ extra: api.handlers });
  renderApp("/usage");
  const where = await screen.findByRole("region", { name: "Where the tokens went" });
  expect(within(where).getByRole("link", { name: "Invoice matcher" }).getAttribute("href")).toBe("http://localhost:3000/agents/a-1");
  fireEvent.click(within(where).getByRole("button", { name: "Person" }));
  expect(where.textContent).toContain("Scheduled or system2 calls");
  fireEvent.click(within(where).getByRole("button", { name: "Model" }));
  expect(where.textContent).toContain("Unrecorded modelGoogle Gemini");

  const chart = screen.getByRole("img", { name: "Tokens per day" });
  expect(chart.querySelectorAll("rect").length).toBe(3); // input and output on 1 Dec, output on 2 Dec
  fireEvent.change(screen.getByLabelText("Range"), { target: { value: "90" } });
  await waitFor(() => expect(api.asked.at(-1)).toBe("?days=90"));
  expect(api.asked[0]).toBe("?days=30");

  const alerts = screen.getByRole("region", { name: "Limit alerts" });
  expect(alerts.textContent).toContain("OpenAI key · 80% of its limitMonthly · At 80% of 1M tokens");
});

test("setting a limit on a key, and on an agent", async () => {
  const api = usageApi();
  fakeApi({ extra: api.handlers });
  renderApp("/usage");
  fireEvent.click(await screen.findByRole("button", { name: "Add a daily limit" }));
  let dialog = screen.getByRole("dialog");
  expect(dialog.textContent).toContain("New limitGoogle Gemini key");
  fireEvent.click(within(dialog).getByRole("button", { name: /Save limit/ }));
  expect(within(dialog).getByRole("alert").textContent).toBe("Enter a token limit, a dollar limit, or both.");
  fireEvent.click(within(dialog).getByRole("button", { name: "1.0M" }));
  fireEvent.change(within(dialog).getByLabelText("Dollars"), { target: { value: "12.5" } });
  fireEvent.click(within(dialog).getByRole("button", { name: /Save limit/ }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(api.saved).toEqual([{ scope: "provider", target: "gemini", period: "day", maxTokens: 1_000_000, maxUsd: 12.5 }]);

  fireEvent.click(screen.getByRole("button", { name: "+ Limit an agent" }));
  dialog = screen.getByRole("dialog");
  fireEvent.change(within(dialog).getByLabelText("Tokens"), { target: { value: "5000" } });
  fireEvent.click(within(dialog).getByRole("button", { name: /Save limit/ }));
  expect(within(dialog).getByRole("alert").textContent).toBe("Choose an agent.");
  fireEvent.change(within(dialog).getByLabelText("Agent"), { target: { value: "a-2" } });
  fireEvent.click(within(dialog).getByRole("button", { name: "Per day" }));
  fireEvent.click(within(dialog).getByRole("button", { name: /Save limit/ }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(api.saved.at(-1)).toEqual({ scope: "agent", target: "a-2", period: "day", maxTokens: 5000, maxUsd: null });
});

test("editing and removing limits; a refusal is shown", async () => {
  const api = usageApi(DATA, true);
  fakeApi({ extra: api.handlers });
  renderApp("/usage");
  const limits = await screen.findByRole("region", { name: "Limits" });
  const row = within(limits).getAllByRole("row")[1]!;
  expect(row.textContent).toContain("Invoice matcherDaily$5.00");
  expect(row.textContent).toContain("120%");

  fireEvent.click(within(limits).getByRole("button", { name: "Edit limit on Invoice matcher" }));
  const dialog = screen.getByRole("dialog");
  expect(dialog.textContent).toContain("Edit limitAn agent");
  expect((within(dialog).getByLabelText("Agent") as HTMLSelectElement).disabled).toBe(true);
  expect((within(dialog).getByLabelText("Dollars") as HTMLInputElement).value).toBe("5");
  fireEvent.click(within(dialog).getByRole("button", { name: /Remove limit/ }));
  expect((await within(dialog).findByRole("alert")).textContent).toBe("Only the workspace owner and admins can change usage limits.");
  fireEvent.keyDown(window, { key: "Escape" });

  // The bin in the table: Next.js showed nothing when this failed.
  fireEvent.click(within(limits).getByRole("button", { name: "Remove limit on Google Gemini key" }));
  expect((await within(limits).findByRole("alert")).textContent).toBe(
    "Google Gemini key: Only the workspace owner and admins can change usage limits.",
  );
  expect(api.saved.at(-1)).toEqual({ scope: "provider", target: "gemini", period: "month", maxTokens: null, maxUsd: null });
});

test("someone who cannot manage limits sees them, but nothing to change", async () => {
  fakeApi({ extra: usageApi({ ...DATA, canManage: false }).handlers });
  renderApp("/usage");
  await screen.findByRole("region", { name: "Google Gemini" });
  expect(screen.queryByRole("button", { name: /limit/i })).toBeNull();
  expect(screen.queryByRole("button", { name: "+ Limit an agent" })).toBeNull();
});

test("the old Spend address opens Usage, and the rail has it", async () => {
  fakeApi({ extra: usageApi().handlers });
  const { location } = renderApp("/spend");
  await screen.findByRole("region", { name: "Google Gemini" });
  expect(location()).toBe("/usage");
  const group = screen.getByRole("group", { name: "Oversee" });
  expect(within(group).getAllByRole("link").map((a) => a.getAttribute("href"))).toEqual(["/usage", "/audit"]);
});
