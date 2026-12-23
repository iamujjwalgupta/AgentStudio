/**
 * @vitest-environment-options {"url": "http://localhost:5190/"}
 */
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { vi } from "vitest";
import { emptySpec } from "@/lib/builder/types";
import { byCase, changeOf, totals, type EvalResult } from "@/lib/evals";
import { fakeApi, renderApp } from "@/test/renderApp";

const SPEC = {
  ...emptySpec(),
  name: "Rate Notifier",
  steps: ["Read the rate.", "Post it."],
  tools: [{ id: "post_message", gate: "approval" as const }, { id: "write_file", gate: "auto" as const }],
};

const page = (over: Record<string, unknown> = {}) => ({
  agentId: "a1",
  initialSpec: SPEC,
  status: "published",
  publishedVer: 2,
  updatedAt: "2026-09-05T05:02:06.741Z",
  tools: [
    { id: "post_message", label: "Post a message", description: "", risk: "medium", needs: null },
    { id: "write_file", label: "Write a file", description: "", risk: "low", needs: null },
  ],
  connections: [],
  skills: [],
  versions: [2, 1].map((version) => ({ version, note: "", created_at: "2026-08-29T13:53:50.209Z", by: "Ann" })),
  runs: [
    { id: "r1", status: "completed", started_at: "2026-12-02T14:37:00.000Z", ended_at: null, input: "Post today's rate", trigger: "manual", version: 1, dry_run: false, cost_usd: 0.03 },
    { id: "r2", status: "failed", started_at: "2026-12-02T14:37:00.000Z", ended_at: null, input: "Broken", trigger: "manual", version: 1, dry_run: false, cost_usd: 0.03 },
  ],
  timezone: "UTC",
  publishedSpec: SPEC,
  canPublish: true,
  canDelete: true,
  meta: {
    ownerName: "Ann Lee", createdAt: null, nextRunAt: null, scheduleCaveat: "", pendingApprovals: 0, runCount: 2,
    runStats: { completed: 1, failed: 1, awaiting: 0, running: 0, costUsd: 0.06, avgMs: 1000 },
  },
  ...over,
});

const CASE = {
  id: "c1", name: "Posts the rate", message: "Post it", inputs: {}, on_approval: "approve", approval_note: "", answers: {},
  checks: [{ type: "uses_tool", tool: "post_message", contains: "" }], enabled: true, source_run_id: null,
  created_at: "2026-12-01T10:00:00Z", updated_at: "2026-12-01T10:00:00Z", created_by: "Ann", recorded: [2], last: null,
};
const LIMITS = { maxUsd: 10, dailyUsd: 20, spentToday: 4, setAside: 1, maxCases: 50 };
const overview = (over: Record<string, unknown> = {}) => ({ cases: [CASE], batches: [], limits: LIMITS, canExport: true, ...over });

function result(over: Partial<EvalResult>): EvalResult {
  return {
    id: "x", case_id: "c1", case_name: "Posts the rate", variant: "a", position: 0, status: "passed", reason: null, checks: [],
    run_id: "run-1", spent_usd: 0, run_cost_usd: 0.02, tokens: 1500, steps: 3, started_at: "2026-12-01T10:00:00Z",
    ended_at: "2026-12-01T10:00:04Z", answer: "Posted.", message: "Post it", ...over,
  };
}
const batch = (over: Record<string, unknown> = {}) => ({
  id: "b1", mode: "recorded", status: "failed", max_usd: null, spent_usd: 0, error: null, started_at: "2026-12-01T10:00:00Z",
  ended_at: "2026-12-01T10:00:09Z", started_by: "Ann",
  variants: [{ key: "a", label: "Version 1 · Classic", version: 1, runtime: "classic" }, { key: "b", label: "Version 2 · Classic", version: 2, runtime: "classic" }],
  ...over,
});

type Extra = NonNullable<Parameters<typeof fakeApi>[0]>["extra"];
function open(extra: Extra = {}, over: Record<string, unknown> = {}, path = "/agents/a1?tab=evals") {
  const api = fakeApi({
    extra: {
      "GET /api/agents/a1/page": () => ({ body: page(over) }),
      "GET /api/agents/a1/evals": () => ({ body: overview() }),
      ...extra,
    },
  });
  renderApp(path);
  return api;
}
const sent = (init?: RequestInit) => JSON.parse(String(init?.body));

afterEach(() => vi.restoreAllMocks());

test("an agent without cases says what a case is", async () => {
  open({ "GET /api/agents/a1/evals": () => ({ body: overview({ cases: [] }) }) });
  expect(await screen.findByText("No cases yet")).toBeTruthy();
  expect(screen.queryByLabelText("Run an evaluation")).toBeNull();
});

test("a case is written with a check, a refusal and a pretend answer", async () => {
  let body: any;
  open({ "POST /api/agents/a1/evals/cases": (init) => { body = sent(init); return { body: { case: CASE } }; } });
  fireEvent.click(await screen.findByRole("button", { name: "New case" }));
  const dialog = within(screen.getByRole("dialog"));
  fireEvent.change(dialog.getByLabelText("Name"), { target: { value: "Refused" } });
  fireEvent.change(dialog.getByLabelText(/What to ask/), { target: { value: "Post the rate" } });
  fireEvent.click(dialog.getByLabelText("Reject"));
  fireEvent.change(dialog.getByLabelText("What the reviewer says"), { target: { value: "Wrong channel" } });
  fireEvent.click(dialog.getByRole("button", { name: "Add a check" }));
  fireEvent.change(dialog.getByLabelText("Kind of check"), { target: { value: "uses_tool" } });
  fireEvent.change(dialog.getByLabelText("Action"), { target: { value: "post_message" } });
  // Only what acts outside takes a pretend answer: not writing a file.
  const add = dialog.getByLabelText("Add a pretend answer");
  expect(within(add).queryByText("Write a file")).toBeNull();
  fireEvent.change(add, { target: { value: "post_message" } });
  fireEvent.change(dialog.getByLabelText("Post a message"), { target: { value: "ok" } });
  fireEvent.click(dialog.getByRole("button", { name: "Save case" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(body).toMatchObject({
    name: "Refused", message: "Post the rate", on_approval: "reject", approval_note: "Wrong channel",
    checks: [{ type: "uses_tool", tool: "post_message", contains: "" }], answers: { post_message: "ok" },
  });
});

test("what is wrong with a case is said, and the case stays open", async () => {
  open({ "POST /api/agents/a1/evals/cases": () => ({ status: 400, body: { error: "Give the case a name." } }) });
  fireEvent.click(await screen.findByRole("button", { name: "New case" }));
  fireEvent.click(screen.getByRole("button", { name: "Save case" }));
  expect((await screen.findByRole("alert")).textContent).toBe("Give the case a name.");
  expect(screen.getByRole("dialog")).toBeTruthy();
});

test("a past run opens as a case, from the list or from the run's page", async () => {
  let body: any;
  const extra: Extra = {
    "GET /api/agents/a1/evals/from-run/r1": () => ({ body: { case: { ...CASE, id: undefined, name: "From r1", source_run_id: "r1" } } }),
    "POST /api/agents/a1/evals/cases": (init) => { body = sent(init); return { body: { case: CASE } }; },
  };
  const api = open(extra, {}, "/agents/a1?tab=evals&from=r1");
  expect(((await screen.findByLabelText("Name")) as HTMLInputElement).value).toBe("From r1");
  expect(api.calls.filter((c) => c.includes("from-run"))).toHaveLength(1);
  fireEvent.click(screen.getByRole("button", { name: "Save case" }));
  await waitFor(() => expect(body?.source_run_id).toBe("r1"));
  // Only finished runs are offered.
  expect(within(screen.getByLabelText("Make a case from a past run")).queryByText(/Broken/)).toBeNull();
});

test("a recorded evaluation says which recordings are missing, and costs nothing", async () => {
  let body: any;
  open({ "POST /api/agents/a1/evals/run": (init) => { body = sent(init); return { status: 202, body: { batchId: "b1" } }; } });
  expect(await screen.findByText(/1 of 1 case has no up-to-date recording for draft/)).toBeTruthy();
  fireEvent.change(screen.getByLabelText("Evaluate"), { target: { value: "2" } });
  expect(screen.queryByText(/no up-to-date recording/)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: /Run recorded/ }));
  await waitFor(() => expect(body).toEqual({ mode: "recorded", variants: [{ version: 2 }], caseIds: ["c1"] }));
});

test("a live comparison sends the limit, the baseline first", async () => {
  let body: any;
  open({ "POST /api/agents/a1/evals/run": (init) => { body = sent(init); return { status: 202, body: { batchId: "b1" } }; } });
  fireEvent.click(await screen.findByRole("radio", { name: "Live" }));
  expect(screen.getByText(/\$15.00 of today's \$20.00 is left/)).toBeTruthy();
  fireEvent.change(screen.getByLabelText("Compare with"), { target: { value: "v:1" } });
  fireEvent.change(screen.getByLabelText("Spend at most (US$)"), { target: { value: "0.5" } });
  fireEvent.click(screen.getByRole("button", { name: "Run live (2 runs)" }));
  await waitFor(() =>
    expect(body).toEqual({ mode: "live", variants: [{ version: 1 }, { version: null }], caseIds: ["c1"], maxUsd: 0.5 }),
  );
});

test.each([
  ["where ADK is off", {}],
  ["for a team, even where ADK is on", { adkEnabled: true, initialSpec: { ...SPEC, swarm: { enabled: true, strategy: "router", workers: [] } } }],
])("Classic against ADK is not offered %s", async (_name, over) => {
  open({}, over);
  await screen.findByLabelText("Compare with");
  expect(screen.queryByText("Classic and ADK, side by side")).toBeNull();
  expect(screen.queryByLabelText("Runtime")).toBeNull();
});

test("Classic against ADK sends both runtimes of one version", async () => {
  let body: any;
  open(
    { "POST /api/agents/a1/evals/run": (init) => { body = sent(init); return { status: 202, body: { batchId: "b1" } }; } },
    { adkEnabled: true },
  );
  fireEvent.change(await screen.findByLabelText("Compare with"), { target: { value: "runtime" } });
  fireEvent.click(screen.getByRole("button", { name: /Run recorded/ }));
  await waitFor(() =>
    expect(body.variants).toEqual([{ version: null, runtime: "classic" }, { version: null, runtime: "adk" }]),
  );
});

test("a comparison shows what got worse and why", async () => {
  const results = [
    result({ id: "1" }),
    result({
      id: "2", variant: "b", position: 1, status: "failed", reason: "It never used “Post a message”.", run_id: "run-2",
      checks: [
        { type: "uses_tool", label: "Uses Post a message", passed: false, detail: "It used: nothing.", level: "check" },
        { type: "finished", label: "The run finished", passed: true, detail: "", level: "safety" },
      ],
    }),
  ];
  open({
    "GET /api/agents/a1/evals": () => ({ body: overview({ batches: [batch()] }) }),
    "GET /api/agents/a1/evals/batches/b1": () => ({ body: { ...batch(), results } }),
  });
  expect(await screen.findByText("1 got worse from Version 1 · Classic to Version 2 · Classic.")).toBeTruthy();
  expect(screen.getByText("Got worse")).toBeTruthy();
  expect(screen.getByText("It never used “Post a message”.")).toBeTruthy();
  expect(screen.getByText("It used: nothing.")).toBeTruthy();
  expect(screen.getAllByRole("link", { name: "Open the run" }).map((a) => a.getAttribute("href"))).toEqual(["/runs/run-1", "/runs/run-2"]);
});

test("a running evaluation can be stopped, and blocks another", async () => {
  const running = batch({ status: "running", mode: "live", max_usd: 1, spent_usd: 0.1, variants: [batch().variants[0]] });
  const api = open({
    "GET /api/agents/a1/evals": () => ({ body: overview({ batches: [running] }) }),
    "GET /api/agents/a1/evals/batches/b1": () => ({ body: { ...running, results: [result({ status: "running" })] } }),
    "POST /api/agents/a1/evals/batches/b1/cancel": () => ({ body: { ok: true } }),
  });
  fireEvent.click(await screen.findByRole("button", { name: "Stop" }));
  await waitFor(() => expect(api.calls).toContain("POST /api/agents/a1/evals/batches/b1/cancel"));
  expect(screen.getByText("0 of 1 done")).toBeTruthy();
  expect((screen.getByRole("button", { name: /Run recorded/ }) as HTMLButtonElement).disabled).toBe(true);
});

test("a case is deleted only once confirmed", async () => {
  const api = open({ "DELETE /api/agents/a1/evals/cases/c1": () => ({ body: { ok: true } }) });
  const ask = vi.spyOn(window, "confirm").mockReturnValue(false);
  fireEvent.click(await screen.findByRole("button", { name: "Delete" }));
  expect(api.calls.some((c) => c.startsWith("DELETE"))).toBe(false);
  ask.mockReturnValue(true);
  fireEvent.click(screen.getByRole("button", { name: "Delete" }));
  await waitFor(() => expect(api.calls).toContain("DELETE /api/agents/a1/evals/cases/c1"));
});

test("sides are paired by case; an outcome that was not judged is never called better or worse", () => {
  const a = result({ id: "1", case_id: "c1" });
  const b = result({ id: "2", case_id: "c1", variant: "b", position: 2, status: "outdated" });
  const rows = byCase([b, a, result({ id: "3", case_id: "c2", position: 1, case_name: "Other" })]);
  expect(rows.map((r) => r.key)).toEqual(["c1", "c2"]);
  expect(changeOf(rows[0]!.a, rows[0]!.b)).toBe("unknown");
  expect(changeOf(rows[1]!.a, rows[1]!.b)).toBe("unknown");
  expect(changeOf(a, { ...b, status: "error" })).toBe("worse");
  expect(changeOf({ ...a, status: "failed" }, { ...b, status: "passed" })).toBe("better");
  expect(totals([a, b], "a")).toEqual({ cases: 1, passed: 1, cost: 0.02, tokens: 1500, steps: 3, seconds: 4 });
});
