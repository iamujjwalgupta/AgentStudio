// Writes, from the Next.js app's own Sandbox code (src/lib/sandbox-bench.ts and the
// four framework readers it uses), with no network and no database:
//   - backend/app/sandbox/data.json: the tool catalogue the Sandbox offers (with each
//     tool's description and input schema) and the example agents. Data, not logic.
//   - backend/tests/fixtures/sandbox_vectors.json: what the code makes of many inputs —
//     every example under every framework and language, agents exported by Agent
//     Studio itself, and awkward hand-written cases — plus the suggested tool for each
//     imported tool, sample tool results, framework detection, and test-bench steps
//     (the request sent to Gemini and the answer made of its reply).
// Re-run from the repository root when that code changes:
//   node backend/tests/fixtures/make_sandbox_vectors.mjs
import { createRequire } from "node:module";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const root = new URL("../../../", import.meta.url);
const rootPath = root.pathname.replace(/^\/(\w:)/, "$1");
const require = createRequire(new URL("package.json", root));
const esbuild = require("esbuild");
const cache = join(rootPath, "node_modules/.cache/sandbox-vectors");
mkdirSync(cache, { recursive: true });
process.env.AUTH_SECRET ||= "vectors-only-not-a-secret";
delete process.env.GEMINI_API_KEY;

// The database, crypto and metering stood in for: scripted rows, and calls recorded.
const STUBS = {
  "./db": `exports.q = async (sql, p) => globalThis.__db(sql, p); exports.one = async (sql, p) => (await globalThis.__db(sql, p))[0] ?? null;`,
  "./crypto": `exports.decrypt = (s) => "dec:" + s; exports.encrypt = (s) => "enc:" + s;`,
  "./metering": `
    exports.assertWithinLimits = async (...a) => { globalThis.__calls.push(["limits", ...a]); if (globalThis.__limit) { const e = new Error(globalThis.__limit); throw e; } };
    exports.recordUsage = async (...a) => { globalThis.__calls.push(["usage", ...a]); };
    exports.geminiUsage = (body) => ({
      input: (body?.usageMetadata?.promptTokenCount ?? 0) - (body?.usageMetadata?.cachedContentTokenCount ?? 0),
      output: (body?.usageMetadata?.candidatesTokenCount ?? 0) + (body?.usageMetadata?.thoughtsTokenCount ?? 0),
      cacheRead: body?.usageMetadata?.cachedContentTokenCount ?? 0,
    });
    exports.LimitError = class LimitError extends Error {};`,
};
const build = async (entry, out, stubs = {}) => {
  await esbuild.build({
    entryPoints: [join(rootPath, entry)], bundle: true, format: "cjs", platform: "node", outfile: join(cache, out),
    alias: { "@": join(rootPath, "src") }, packages: "external", logLevel: "error",
    plugins: [{
      name: "stubs",
      setup(b) {
        for (const [spec, contents] of Object.entries(stubs)) {
          const filter = new RegExp("^" + spec.replace(/[./]/g, "\\$&") + "$");
          b.onResolve({ filter }, () => ({ path: spec, namespace: "stub" }));
        }
        b.onLoad({ filter: /.*/, namespace: "stub" }, (a) => ({ contents: stubs[a.path], loader: "js" }));
      },
    }],
  });
  return createRequire(join(cache, out))(join(cache, out));
};
const SB = await build("src/lib/sandbox-bench.ts", "sandbox.cjs", STUBS);
const { SELECTABLE_TOOLS } = await build("src/lib/tools.ts", "tools.cjs");
const { emptySpec } = await build("src/lib/types.ts", "types.cjs");
const { generateExportBundle } = await build("src/lib/agent-exporter.ts", "exporter.cjs");

const result = (f) => {
  try {
    return { ok: f() };
  } catch (e) {
    return { error: String(e?.message ?? e) };
  }
};

// ---- the data the Python code reads ---------------------------------------------------
const examples = SB.allExamples();
writeFileSync(
  join(rootPath, "backend/app/sandbox/data.json"),
  JSON.stringify({
    generatedBy: "backend/tests/fixtures/make_sandbox_vectors.mjs — do not edit by hand",
    tools: SELECTABLE_TOOLS.map((t) => ({ id: t.id, label: t.label, description: t.description, risk: t.risk, needs: t.needs ?? null, schema: t.schema ?? null })),
    emptySpec: emptySpec(),
    examples,
  }, null, 1) + "\n",
);

// ---- what parsing makes of many inputs ------------------------------------------------
const parses = [];
const parse = (label, code, framework, language) => {
  const r = result(() => {
    const agent = SB.parseAny(code, framework, language);
    return { agent, suggestions: agent.tools.map((t) => SB.suggestTool(t)) };
  });
  parses.push({ label, code, framework: framework ?? null, language: language ?? null, ...r });
};

for (const ex of examples) {
  for (const fw of [undefined, "auto", "adk", "langchain", "openai", "foundry"]) {
    for (const lang of [undefined, "python", "typescript", "json"]) parse(`${ex.id} ${fw ?? "-"} ${lang ?? "-"}`, ex.code, fw, lang);
  }
  parse(`${ex.id} crlf`, ex.code.replace(/\n/g, "\r\n"), "auto");
  parse(`${ex.id} tabs`, ex.code.replace(/ {4}/g, "\t"), "auto");
  parse(`${ex.id} separators`, ex.code.replace(/\n/g, " "), "auto");
}

// Agents exported by Agent Studio, read back in: every code file of every target.
const exportedAgents = {
  everything: {
    name: "Invoice matcher",
    spec: {
      name: "Invoice matcher", archetype: "operator", domain: "P2P", purpose: "Match every invoice to its PO.", brief: "Match invoices.\n1. Read the bank file carefully.\n2. Match each line to a PO.",
      steps: ["Read the bank file", "Match", "Report the breaks"], sources: [], inputs: [{ key: "bank_file", label: "Bank file", type: "file", required: true }],
      tools: [{ id: "sql_query", gate: "auto" }, { id: "send_email", gate: "approval" }, { id: "made_up", gate: "auto" }],
      output: { format: "markdown", instructions: "Lead with the breaks." }, guardrails: { maxSteps: 9 }, trigger: { type: "manual" }, skills: [],
    },
  },
  minimal: { name: "Board notes", spec: { name: "Board notes", steps: [], tools: [], sources: [], output: { format: "text" }, guardrails: { maxSteps: 8 } } },
  odd: { name: "Café \"quoted\" — Ünïcode", spec: { name: "ignored", purpose: "", steps: ["One"], sources: [], tools: [{ id: "post_message", gate: "approval" }], output: { format: "table" }, guardrails: {} } },
};
const exported = [];
const seen = new Set();
for (const [key, a] of Object.entries(exportedAgents)) {
  for (const target of ["gcp", "aws", "azure", "docker", "python"]) {
    for (const runtime of ["container", "serverless"]) {
      const bundle = generateExportBundle({ spec: a.spec, agentName: a.name, version: 2, target, runtime, skills: [], skillsWithheld: false, connections: [] });
      for (const f of bundle.files) {
        if (!/\.(py|ts|mjs|js|json)$/.test(f.path) || f.path === "package.json" || seen.has(f.content)) continue;
        seen.add(f.content);
        for (const fw of ["auto", "adk"]) {
          const r = result(() => {
            const agent = SB.parseAny(f.content, fw);
            return { agent, suggestions: agent.tools.map((t) => SB.suggestTool(t)) };
          });
          exported.push({ agent: key, target, runtime, path: f.path, framework: fw, ...r });
        }
      }
    }
  }
}

const odd = [
  ["empty json object", "{}"],
  ["json array", '[{"name": "x"}]'],
  ["json null", "null"],
  ["json string", '"just text"'],
  ["json number", "42"],
  ["json fenced", '```json\n{"name": "Fenced", "instruction": "Do it.\\n1. First step here please.\\n2. Second step here please.", "tools": ["web_search", {"name": "lookup_order", "description": "Find an order"}]}\n```'],
  ["json trailing commas", '{"name": "Relaxed", "tools": [{"name": "a_tool",},],}'],
  ["json single quotes", "{'name': 'Single', 'instruction': 'It\\'s fine', 'tools': []}"],
  ["json broken", '{"name": "Broken", "tools": [}'],
  ["json broken python inside", '{"name": broken}\ndef lookup(x): pass\nfrom google.adk import Agent'],
  ["json spec bundle", JSON.stringify({ spec: { name: "Bundled", archetype: "author", brief: "Write the memo.", steps: ["Draft", "Send"], tools: [{ id: "send_email", gate: "auto" }, { id: "nope" }], guardrails: { maxSteps: 3 }, output: { format: "doc" } } })],
  ["json spec at top", JSON.stringify({ name: "Top", purpose: "Watch things", tools: [{ id: "sql_query" }, "web_search"], steps: [] })],
  ["json functions", JSON.stringify({ agent_name: "Funcs", model_name: "m1", system_instruction: "Be brief. Answer the question asked by the user.", functions: [{ function: { name: "get_rate", description: "FX rate", parameters: { type: "object", properties: { pair: { type: "string" } } } } }], sub_agents: ["a", { name: "b" }] })],
  ["json number fields", '{"name": 7, "instruction": "x", "tools": []}'],
  ["json instruction number", '{"name": "N", "instruction": 5, "tools": []}'],
  ["json tools null item", '{"name": "N", "tools": [null]}'],
  ["json foundry actions", JSON.stringify({ name: "Actions", framework: "foundry", actions: [{ name: "Reroute", requires_approval: true }, { name: "query_x", gate: "approval" }, "plain"], ontology_objects: ["Ship"] })],
  ["json openai", JSON.stringify({ name: "OA", framework: "openai", model: "gpt-4.1", instructions: "1. Look up the order in the system.\n2. Refund if the order was damaged.", tools: ["refund_order", { name: "lookup", description: "d" }] })],
  ["json langchain", JSON.stringify({ name: "LC", framework: "langgraph", prompt: "Answer from the docs. Cite the page you used for each claim.", tools: [{ id: "web_search" }] })],
  ["python no name", "from google.adk import Agent\n\n@tool\ndef lookup_order(order_id: str) -> dict:\n    \"\"\"Fetch an order.\"\"\"\n\nagent = Agent(tools=[lookup_order])"],
  ["python stock name", "from google.adk import Agent\nagent = Agent(name=\"Google ADK Agent\", instruction='Help.')"],
  ["python identifier name", "from google.adk import Agent\nagent = Agent(name=\"order_support_bot\", instruction='Help customers with orders and returns. Check the order first.')"],
  ["python camel name", "from google.adk import Agent\nagent = Agent(name=\"RerouteShipment\", instruction='x')"],
  ["python tool-named", "from google.adk import Agent\n@tool\ndef lookup(order_id: str):\n    pass\nagent = Agent(name=\"lookup\", tools=[lookup])"],
  ["python sub agents", "from google.adk import Agent\nroot = Agent(name=\"Router\", model='gemini-2.5-pro', instruction=\"\"\"Route requests.\"\"\", sub_agents=[billing_agent, support_agent], tools=[])"],
  ["python params", "from google.adk import Agent\n@tool(name='x')\ndef pay(self, amount: float, ok: bool = True, n: int=, note) -> list[str]:\n    '''Pay a bill.'''\nagent = Agent(name='Payer', tools=[pay, other_tool, ])"],
  ["python embedded spec", "import json\nSPEC = json.loads(" + JSON.stringify(JSON.stringify({ name: "Spec Agent", brief: "From the spec.", steps: ["a", "b"], tools: [{ id: "web_search", gate: "auto" }, { id: "custom_x", gate: "approval" }], archetype: "sentinel" })) + ")\n# Standalone Agent Studio Python Runner for \"Spec Agent\""],
  ["python bad spec", "SPEC = json.loads('{not json}')\nagent = Agent(name='Bad Spec', instruction='x')"],
  ["python system prompt", "SYSTEM_PROMPT = \"\"\"You are careful.\n- Check every invoice twice before paying.\n- Escalate anything over the limit.\"\"\"\nagent = Agent(name='Careful')"],
  ["python single sys prompt", "SYSTEM_PROMPT = 'Short prompt here'\nagent = Agent(name='Short')"],
  ["python sentences", "from google.adk import Agent\nagent = Agent(name='Talker', instruction=\"\"\"You are a helpful agent. Read the ledger and find problems quickly! Then explain each one in plain words? Done.\"\"\")"],
  ["python no instruction", "from google.adk import Agent\nagent = Agent(name='Bare')"],
  ["ts spec", "export const SPEC = {\n  \"name\": \"TS Spec\",\n  \"purpose\": \"Purpose here.\",\n  \"tools\": [{\"id\": \"sql_query\", \"gate\": \"auto\"}]\n};\nexport const TOOLS = [\n  { name: \"sql_query\", description: \"Query\" },\n  { name: \"load_skill\", description: \"Skill\" },\n  { name: \"custom_one\", description: \"Custom\" }\n];\n// Standalone Agent Studio Runner for \"TS Spec\""],
  ["ts adk", "import { Agent, tool } from \"@google/adk\";\nconst t = tool({ name: \"get_weather\", description: \"Weather now\" });\nexport const a = new Agent({ name: \"Weather\", model: \"gemini-2.5-flash\", instruction: \"Report the weather.\", tools: [t], subAgents: [x, y] });"],
  ["ts agent key", "export default { agent: 'Keyed', instruction: `1. Do one thing properly.\n2. Do another thing properly.` }"],
  ["langchain py comment steps", "from langchain.agents import AgentExecutor\n# Workflow Instruction:\n# 1. Load the quarterly numbers from the warehouse.\n# 2. Compare them against the forecast model.\n"],
  ["langchain py financial", "import langchain\n# a financial helper\nmodel_name = 'gpt-4o'\n"],
  ["langchain py support", "import langchain\n# customer and then support\n"],
  ["langchain ts", "import { tool } from \"@langchain/core/tools\";\nexport const a = createReactAgent({ name: 'LC TS', model: 'gpt-4o', prompt: 'Answer briefly.', tools: [] });\nconst x = tool(fn, { name: 'search_docs', description: 'Search docs' });"],
  ["openai swarm", "from swarm import Agent\n\ndef transfer_to_sales():\n    return sales\n\ndef get_price(sku):\n    '''Price of a SKU.'''\n\nagent = Agent(name='Front desk', instructions='''Greet and route.''', functions=[transfer_to_sales, get_price])"],
  ["openai dict", "import openai\nagent = {\"name\": \"Dict Agent\", \"model\": \"gpt-4.1\"}\n"],
  ["openai github", "from agents import Agent\ndef github_comment(pr): pass\ndef sql_report(q): pass\ndef notify(x): pass\nagent = Agent(name='Reviewer', instructions=\"\"\"Review PRs.\"\"\")"],
  ["foundry ts no actions", "import { AipAgent } from \"@foundry/aip-sdk\";\nexport const a = new AipAgent({ name: \"Bare Foundry\", ontologyObjects: ['A', \"B\", ], instruction: 'Watch the fleet.' });"],
  ["foundry python", "from foundry.aip import AipAgent\n@ActionType(name='reroute_truck', requires_approval=True)\ndef reroute_truck(id: str):\n    pass\nagent = AipAgent(name='Trucks', instruction=\"\"\"Move trucks.\n1. Find late trucks on the road.\n2. Reroute them to the nearest depot.\"\"\")"],
  ["unicode", "from google.adk import Agent\nagent = Agent(name=\"Ünïcode Agënt — ✓\", instruction=\"\"\"Prüfe die Rechnung.\n1. Öffne die Rechnung im System 📄.\n2. Vergleiche mit der Bestellung genau.\"\"\")"],
  ["mixed detect", "# uses ontology words but is LangChain\nfrom langchain.agents import AgentExecutor\nprompt = '''Map the ontology.'''"],
  ["openai detect import", "  import openai\nclient = OpenAI()\n"],
  ["plain text", "Just some words that are not code at all."],
  ["whitespace", "   \n\t  "],
];
for (const [label, code] of odd) {
  for (const fw of [undefined, "adk", "langchain", "openai", "foundry"]) parse(`odd: ${label} ${fw ?? "-"}`, code, fw, undefined);
  parse(`odd: ${label} json`, code, "adk", "json");
}

// ---- the rest of the Sandbox's logic -------------------------------------------------
const toolNames = ["web_search", "WEB_SEARCH", "search_the_web", "google_search", "run_sql", "query_general_ledger", "journal_entries", "notify_slack", "teams_alert", "send_mail", "smtp_out",
  "create_jira_ticket", "open_github_issue", "pr_review", "upload_report", "s3_put", "read_pdf", "parse_document", "write_file", "generate_csv", "http_call", "rest api", "webhook_fire", "lookup_order", "", "Ünïcode", "sql"];
const suggestions = toolNames.flatMap((name) => [
  { tool: { name, description: "", parameters: {} } },
  { tool: { name: "thing", description: name, parameters: {} } },
]).map((v) => ({ ...v, out: SB.suggestTool(v.tool) }));

const sampleInputs = [{}, { order_id: "O-1", amount: 0, customer_id: "C-9", service: "db", channel: "#x", filename: "a.csv" }, null, "text", { serviceName: "svc" }, { amount: null }];
const sampleNames = ["process_refund", "Payment_Run", "transfer_funds", "lookup_order", "customer_info", "get_account", "ledger_rows", "run_sql_query", "journal", "inspect_logs", "health_check", "latency", "slack_post", "send_email", "alert_team", "notify",
  "upload_file", "s3_sync", "save_report", "write_doc", "create_ticket", "jira", "github_issue", "mystery_tool"];
const samples = sampleNames.flatMap((name) => sampleInputs.map((input) => {
  const out = SB.sampleResult(name, input);
  if (out && typeof out.sent_at === "string") out.sent_at = "<now>";
  return { name, input, out };
}));

const detections = [...examples.map((e) => e.code), ...odd.map((o) => o[1])].map((code) => ({ code, out: SB.detectFramework(code) }));

// ---- one step of a test, against a scripted Gemini --------------------------------------
let answer = null;
let sent = [];
globalThis.fetch = async (url, init) => {
  sent.push({ url: String(url), method: init.method, headers: Object.fromEntries(Object.entries(init.headers)), body: JSON.parse(init.body) });
  if (answer.throws) throw new Error(answer.throws);
  return new Response(answer.text ?? JSON.stringify(answer.json ?? {}), { status: answer.status ?? 200 });
};
const AGENT = { name: "Order support", purpose: "Help with orders.", instruction: "Look up the order first.", steps: ["Find the order", "Decide"] };
const TOOLS = [
  { name: "lookup_order", description: "Find an order", parameters: { type: "object", properties: { order_id: { type: "string", description: "The id" }, qty: { type: "integer" }, flags: { type: "array" }, weird: { type: "date" }, none: {} }, required: ["order_id"] } },
  { name: "refund", description: "", parameters: { properties: { amount: { type: "number" } } } },
  { name: "ping", description: "Ping", parameters: {} },
];
const TRANSCRIPT = [
  { role: "user", text: "Order ORD-1 arrived broken." },
  { role: "agent", engine: "gemini", raw: [{ text: "Looking." }, { functionCall: { name: "lookup_order", args: { order_id: "ORD-1" } } }], text: "ignored", calls: [] },
  { role: "tools", results: [{ id: "c1", name: "lookup_order", output: { status: "delivered" } }] },
  { role: "agent", text: "Shall I refund?", calls: [{ id: "c2", name: "refund", args: { amount: 5 } }, { id: "c3", name: "ping" }] },
  { role: "tools", results: [{ id: "c2", name: "refund", output: "done" }, { id: "c3", name: "ping", output: null }] },
  { role: "agent", text: "", calls: [] },
  { role: "user", text: "Thanks" },
];
const G_REPLY = { candidates: [{ content: { parts: [{ text: "thinking", thought: true }, { text: "I will look it up." }, { text: "  " }, { functionCall: { name: "lookup_order", args: { order_id: "ORD-1" } } }, { functionCall: { name: "send_slack_alert" } }] } }], usageMetadata: { promptTokenCount: 100, cachedContentTokenCount: 10, candidatesTokenCount: 20, thoughtsTokenCount: 3 } };
const benches = [
  ["connection key", { rows: [{ config: { model: " gemini-2.5-pro " }, secret_enc: "abc" }] }, { json: G_REPLY }, TOOLS, TRANSCRIPT],
  ["connection no model", { rows: [{ config: {}, secret_enc: "abc" }] }, { json: { candidates: [{ content: { parts: [{ text: "Hi" }] } }] } }, [], [{ role: "user", text: "Hi" }]],
  ["server key", { rows: [], env: "server-key" }, { json: { candidates: [] } }, TOOLS.slice(2), [{ role: "user", text: "Hi" }]],
  ["no key", { rows: [] }, { json: {} }, [], [{ role: "user", text: "Hi" }]],
  ["connection without secret", { rows: [{ config: { model: "m" }, secret_enc: null }], env: "server-key" }, { json: {} }, [], [{ role: "user", text: "Hi" }]],
  ["gemini error", { rows: [{ config: {}, secret_enc: "abc" }] }, { status: 400, json: { error: { message: "API key not valid." } } }, [], [{ role: "user", text: "Hi" }]],
  ["gemini error no body", { rows: [{ config: {}, secret_enc: "abc" }] }, { status: 503, text: "upstream down" }, [], [{ role: "user", text: "Hi" }]],
  ["over the limit", { rows: [{ config: {}, secret_enc: "abc" }], limit: "Monthly limit reached." }, { json: {} }, [], [{ role: "user", text: "Hi" }]],
];
const bench = [];
for (const [name, db, reply, tools, transcript] of benches) {
  globalThis.__db = async () => db.rows;
  globalThis.__calls = [];
  globalThis.__limit = db.limit ?? null;
  if (db.env) process.env.GEMINI_API_KEY = db.env; else delete process.env.GEMINI_API_KEY;
  answer = reply;
  sent = [];
  let out;
  try {
    const s = await SB.benchStep({ orgId: "org-1", userId: "user-1", engine: "gemini", agent: AGENT, tools, transcript });
    s.calls = s.calls.map((c, i) => ({ ...c, id: `<id${i}>`, sample: c.sample && typeof c.sample.sent_at === "string" ? { ...c.sample, sent_at: "<now>" } : c.sample }));
    out = { ok: s };
  } catch (e) {
    out = { error: String(e?.message ?? e) };
  }
  let engines;
  try { engines = await SB.availableEngines("org-1"); } catch (e) { engines = { error: e.message }; }
  bench.push({ name, rows: db.rows, env: db.env ?? null, limit: db.limit ?? null, reply, tools, transcript, requests: sent, calls: globalThis.__calls, engines, ...out });
}
delete process.env.GEMINI_API_KEY;

// JSON.parse itself, whose messages reach the person whose paste did not parse.
// BS is one backslash, so each JSON escape below is exactly what JSON.parse receives.
const BS = String.fromCharCode(92);
const TAB = String.fromCharCode(9), NL = String.fromCharCode(10), CR = String.fromCharCode(13), LS = String.fromCharCode(0x2028);
const jsonInputs = ["", " ", "{", "[", "{}", "[]", "[1,]", "[1 2]", '{"a" 1}', '{"a":1 "b":2}', '{"a":1,}', "{'a':1}", "{a:1}",
  "01", "[01]", "-", "-x", "1.", "1.e5", "1e", "1e+", "2.5E-3", '"abc', '"a' + BS + 'x"', '"' + BS + 'u12G4"', '"tab' + TAB + 'here"', '"a' + NL + 'b"',
  "nul", "nulls", "tru", "truex", "falsy", "undefined", "NaN", "Infinity", "-Infinity", "{} x", "[] []",
  '{"a":[1,{"b":null}],"c":"' + BS + 'u00e9' + BS + 'ud83d' + BS + 'ude00"}', "1.0", "-0", "1e400", "123456789012345678901234", "0.1", '"é' + LS + '"', NL + TAB + ' {"x": true}' + CR + NL,
  '{"name": "Broken", "tools": [}', '{"name": "Broken", "tools": [}   more text here', '{"long": "0123456789abcdef", oops}',
  "line1" + NL + "line2", '{' + NL + '  "a": 1,' + NL + '  "b": x' + NL + '}', '["ünï", ü]', '"😀" x', '{"😀😀😀😀😀😀": bad, "zzzzzzzzzzzz": 1}'];
const json = jsonInputs.map((input) => {
  try {
    return { input, ok: JSON.parse(input) };
  } catch (e) {
    return { input, error: e.message };
  }
});

const target = join(rootPath, "backend/tests/fixtures/sandbox_vectors.json");
writeFileSync(target, JSON.stringify({ json, parses, exported, exportedAgents, suggestions, samples, detections, bench }, null, 0) + "\n");
console.log(`wrote ${target}: ${parses.length} parses, ${exported.length} exported files, ${suggestions.length} suggestions, ${samples.length} samples, ${detections.length} detections, ${bench.length} bench steps`);
