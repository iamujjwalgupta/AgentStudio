/**
 * @vitest-environment-options {"url": "http://localhost:5190/"}
 * At the new app's address (5190), where its links and examples must point; jsdom's
 * default address (3000) was the Next.js app's.
 */
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import JSZip from "jszip";
import { fakeApi, renderApp } from "@/test/renderApp";

const EXAMPLES = [
  { id: "order-support", title: "Customer Order & Refund Support", blurb: "ADK agent with order tools.", language: "python", code: "from google.adk import Agent\nagent = Agent(name='x')", framework: "adk", frameworkLabel: "Google ADK", prompts: ["Order ORD-1 arrived damaged."] },
  { id: "tiered-support-swarm", title: "Tiered Customer Support Swarm", blurb: "Swarm agent.", language: "python", code: "from swarm import Agent", framework: "openai", frameworkLabel: "OpenAI Agents / Swarm", prompts: [] },
];
const CATALOG = [
  { id: "sql_query", label: "Query a database", description: "", risk: "low", needs: "postgres" },
  { id: "http_request", label: "Call an API", description: "", risk: "medium", needs: "http" },
  { id: "send_email", label: "Send an email", description: "", risk: "medium", needs: "smtp" },
];
const AGENT = {
  framework: "adk", frameworkLabel: "Google ADK", language: "python", name: "Order helper", model: "gemini-2.5-flash",
  instruction: "Help with orders.", steps: ["Find the order", "Decide on a refund"],
  tools: [
    { name: "lookup_order", description: "Find an order", parameters: { type: "object", properties: { order_id: {} } } },
    { name: "mystery", description: "", parameters: {} },
  ],
  related: { kind: "sub-agents", names: ["billing_agent"] },
  spec: { name: "Order helper", purpose: "Answer order questions.", archetype: "operator", brief: "Help with orders.", inputs: [] },
};

type Sent = { method: string; path: string; body: any };
function sandboxApi(opts: { engines?: unknown[]; parseFails?: string } = {}) {
  const sent: Sent[] = [];
  const log = (method: string, url: URL, init?: RequestInit) =>
    sent.push({ method, path: url.pathname, body: init?.body ? JSON.parse(String(init.body)) : null });
  let round = 0;
  const handlers: Record<string, (init: RequestInit | undefined, url: URL) => { status?: number; body: unknown }> = {
    "GET /api/sandbox/templates": () => ({ body: { examples: EXAMPLES } }),
    "GET /api/sandbox/bench": () => ({ body: { engines: opts.engines ?? [{ id: "gemini", label: "Gemini", model: "gemini-2.5-pro" }] } }),
    "POST /api/sandbox/parse": (init, url) => {
      log("POST", url, init);
      return opts.parseFails
        ? { status: 422, body: { error: opts.parseFails } }
        : { body: { agent: AGENT, suggestions: [{ id: "sql_query", match: "likely" }, { id: null, match: "none" }], catalog: CATALOG, connected: ["postgres"] } };
    },
    "POST /api/sandbox/bench": (init, url) => {
      log("POST", url, init);
      round += 1;
      return round === 1
        ? { body: { engine: "gemini", model: "gemini-2.5-pro", raw: [{ functionCall: { name: "lookup_order" } }], text: "Let me look.", calls: [{ id: "c1", name: "lookup_order", args: { order_id: "ORD-1" }, sample: { order_id: "ORD-1", status: "Delivered" } }] } }
        : { body: { engine: "gemini", model: "gemini-2.5-pro", raw: [], text: "It was delivered, so I would offer a refund.", calls: [] } };
    },
    "POST /api/sandbox/promote": (init, url) => {
      log("POST", url, init);
      return { body: { ok: true, agentId: "a-77", name: "Order helper" } };
    },
  };
  return { sent, handlers };
}

async function readExample() {
  fireEvent.click(await screen.findByRole("button", { name: /Customer Order & Refund Support/ }));
  await screen.findByText("Its tools");
}

test("examples, reading one, and what was understood", async () => {
  const api = sandboxApi();
  fakeApi({ extra: api.handlers });
  renderApp("/sandbox");
  const code = await screen.findByPlaceholderText(/from google.adk import Agent/);
  fireEvent.change(code, { target: { value: "from langchain.agents import AgentExecutor\ndef f(): pass" } });
  expect(screen.getByText(/Looks like/).textContent).toContain("LangChain");
  fireEvent.click(screen.getByRole("button", { name: /^OpenAI/ }));
  expect(screen.queryByRole("button", { name: /Customer Order & Refund Support/ })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: /^All/ }));

  await readExample();
  expect(api.sent.at(-1)).toEqual({ method: "POST", path: "/api/sandbox/parse", body: { code: EXAMPLES[0]!.code, framework: "auto" } });
  expect((screen.getByDisplayValue("Order helper") as HTMLInputElement).value).toBe("Order helper");
  expect(screen.getByText(/This agent works with 1 sub-agent \(billing_agent\)/)).toBeTruthy();
  const tools = screen.getByText("Its tools").closest("section") as HTMLElement;
  expect((within(tools).getByRole("combobox", { name: "What lookup_order becomes" }) as HTMLSelectElement).value).toBe("sql_query");
  expect(within(tools).getByText(/PostgreSQL connected/)).toBeTruthy();
  expect(within(tools).getByText("No matching action")).toBeTruthy();
  expect(screen.getByRole("button", { name: /Check/ }).textContent).toContain("1 of 2 tools kept");
});

test("code that cannot be read says why", async () => {
  fakeApi({ extra: sandboxApi({ parseFails: "The code could not be read: Unexpected end of JSON input" }).handlers });
  renderApp("/sandbox");
  fireEvent.change(await screen.findByPlaceholderText(/from google.adk import Agent/), { target: { value: "{" } });
  fireEvent.click(screen.getByRole("button", { name: /Read the agent/ }));
  expect(await screen.findByText("The code could not be read: Unexpected end of JSON input")).toBeTruthy();
});

test("a test: the model asks for a tool, the tester gives the result, it carries on", async () => {
  const api = sandboxApi();
  fakeApi({ extra: api.handlers });
  renderApp("/sandbox");
  await readExample();
  fireEvent.click(screen.getByRole("button", { name: /Test it/ }));
  fireEvent.click(await screen.findByRole("button", { name: "Order ORD-1 arrived damaged." }));
  expect(await screen.findByText("Let me look.")).toBeTruthy();
  const first = api.sent.at(-1)!;
  expect(first.body).toEqual({
    engine: "gemini",
    agent: { name: "Order helper", purpose: "Answer order questions.", instruction: "Help with orders.", steps: ["Find the order", "Decide on a refund"] },
    tools: [AGENT.tools[0]],
    transcript: [{ role: "user", text: "Order ORD-1 arrived damaged." }],
  });
  fireEvent.click(screen.getByRole("button", { name: "Send this result" }));
  expect(await screen.findByText("It was delivered, so I would offer a refund.")).toBeTruthy();
  expect(screen.getByText("Sample data")).toBeTruthy();
  expect(api.sent.at(-1)!.body.transcript.slice(1)).toEqual([
    { role: "agent", text: "Let me look.", calls: [{ id: "c1", name: "lookup_order", args: { order_id: "ORD-1" } }], engine: "gemini", raw: [{ functionCall: { name: "lookup_order" } }] },
    { role: "tools", results: [{ id: "c1", name: "lookup_order", output: { order_id: "ORD-1", status: "Delivered" } }] },
  ]);
});

test("no Gemini key: nothing is simulated, and the way to add one", async () => {
  fakeApi({ extra: sandboxApi({ engines: [] }).handlers });
  renderApp("/sandbox");
  await readExample();
  fireEvent.click(screen.getByRole("button", { name: /Test it/ }));
  expect(await screen.findByText("No model to test with")).toBeTruthy();
  expect(screen.getByRole("link", { name: "Add the Gemini key" }).getAttribute("href")).toBe("/connections?add=gemini");
});

test("adding it as a draft opens the draft in the builder", async () => {
  const api = sandboxApi();
  const { calls } = fakeApi({ extra: api.handlers });
  renderApp("/sandbox");
  await readExample();
  // The tool with no match becomes "Send an email": a medium-risk action, so it needs approval.
  fireEvent.change(screen.getByRole("combobox", { name: "What mystery becomes" }), { target: { value: "send_email" } });
  expect(screen.getByText(/Needs a Email \(SMTP\) connection/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Add to Agent Studio" }));
  const dialog = screen.getByRole("dialog");
  expect(dialog.textContent).toContain("Actions it gets (2)");
  expect(dialog.textContent).toContain("add a connection for Email (SMTP)");
  fireEvent.click(within(dialog).getByRole("button", { name: "Create draft and open it" }));
  await waitFor(() => expect(calls).toContain("GET /api/agents/a-77/page"));
  expect(api.sent.at(-1)).toEqual({
    method: "POST",
    path: "/api/sandbox/promote",
    body: {
      name: "Order helper",
      spec: { ...AGENT.spec, name: "Order helper", archetype: "operator", purpose: "Answer order questions.", brief: "Help with orders.",
        steps: ["Find the order", "Decide on a refund"], tools: [{ id: "sql_query", gate: "auto" }, { id: "send_email", gate: "approval" }] },
      sourceCode: EXAMPLES[0]!.code,
      framework: "adk",
    },
  });
});

test("what the server changed is said before the draft opens", async () => {
  const change = "Send an email now waits for approval: it is a medium-risk action.";
  const { calls } = fakeApi({
    extra: {
      ...sandboxApi().handlers,
      "POST /api/sandbox/promote": () => ({ body: { ok: true, agentId: "a-77", name: "Order helper", changes: [change] } }),
    },
  });
  renderApp("/sandbox");
  await readExample();
  fireEvent.click(screen.getByRole("button", { name: "Add to Agent Studio" }));
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Create draft and open it" }));
  expect(await screen.findByText(change)).toBeTruthy();
  expect(calls).not.toContain("GET /api/agents/a-77/page");
  fireEvent.click(screen.getByRole("button", { name: "Open the draft" }));
  await waitFor(() => expect(calls).toContain("GET /api/agents/a-77/page"));
});

test("an exported package: the agent's file is read out of the zip", async () => {
  const api = sandboxApi();
  fakeApi({ extra: api.handlers });
  renderApp("/sandbox");
  await screen.findByPlaceholderText(/from google.adk import Agent/);
  const zip = new JSZip();
  zip.file("my-agent/README.md", "# Read me");
  zip.file("my-agent/handler.ts", "export const handler = 1;");
  zip.file("my-agent/agent.json", '{"name": "Packed"}');
  const blob = await zip.generateAsync({ type: "arraybuffer" });
  const input = document.querySelector('input[type="file"]') as HTMLInputElement;
  fireEvent.change(input, { target: { files: [new File([blob], "export.zip", { type: "application/zip" })] } });
  await waitFor(() => expect(api.sent.at(-1)?.body).toEqual({ code: '{"name": "Packed"}', framework: "auto" }));
});

test("old framework links, and the rail", async () => {
  fakeApi({ extra: sandboxApi().handlers });
  renderApp("/sandbox/openai");
  await screen.findByRole("button", { name: /Tiered Customer Support Swarm/ });
  expect(screen.queryByRole("button", { name: /Customer Order & Refund Support/ })).toBeNull();
  const studio = screen.getByRole("group", { name: "Studio" });
  expect(within(studio).getAllByRole("link").map((a) => a.getAttribute("href"))).toEqual(["/agents", "/skills", "/connections", "/sandbox"]);
});
