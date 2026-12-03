// Writes backend/tests/fixtures/agent_vectors.json: what the Next.js app's agent page
// logic gives, with no database:
//   - diffSpecs (src/lib/spec-diff.ts) for many pairs of specs;
//   - the publish checks (validate in src/app/api/agents/[id]/publish/route.ts, exported
//     here only for this);
//   - compileBrief (src/lib/ai.ts): the prompt it sends and the spec it makes of a reply,
//     with draftText stood in for.
// Re-run from the repository root when that code changes:
//   node backend/tests/fixtures/make_agent_vectors.mjs
import { createRequire } from "node:module";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const root = new URL("../../../", import.meta.url);
const rootPath = root.pathname.replace(/^\/(\w:)/, "$1");
const require = createRequire(new URL("package.json", root));
const esbuild = require("esbuild");
const cache = join(rootPath, "node_modules/.cache/agent-vectors");
mkdirSync(cache, { recursive: true });
process.env.AUTH_SECRET ||= "vectors-only-not-a-secret";
const entry = join(cache, "entry.ts");
writeFileSync(
  entry,
  [
    'export { diffSpecs } from "@/lib/spec-diff";',
    'export { validate } from "@/app/api/agents/[id]/publish/route";',
    'export { compileBrief } from "@/lib/ai";',
    'export { emptySpec } from "@/lib/types";',
  ].join("\n"),
);
await esbuild.build({
  entryPoints: [entry], bundle: true, format: "cjs", platform: "node", outfile: join(cache, "agent.cjs"),
  alias: { "@": join(rootPath, "src") }, packages: "external", logLevel: "error",
  plugins: [{
    name: "stubs",
    setup(b) {
      b.onLoad({ filter: /publish[\\/]route\.ts$/ }, (a) => ({
        contents: readFileSync(a.path, "utf8") + "\nexport { validate };\n",
        loader: "ts",
      }));
      b.onResolve({ filter: /^next\/server$/ }, () => ({ path: "next-server", namespace: "stub" }));
      b.onResolve({ filter: /^\.\/models$/, }, (a) => (a.importer.endsWith("ai.ts") ? { path: "models", namespace: "stub" } : undefined));
      b.onLoad({ filter: /.*/, namespace: "stub" }, (a) => ({
        contents: a.path === "models"
          ? "exports.draftText = async (orgId, prompt, opts) => { globalThis.__captured = { orgId, prompt, opts }; return { text: globalThis.__reply }; };" +
            "exports.MODEL='m';exports.NO_KEY='k';exports.geminiAccess=async()=>({});"
          : "exports.NextResponse = { json: (b, i) => ({ b, i }) };",
        loader: "js",
      }));
    },
  }],
});
const E = createRequire(join(cache, "agent.cjs"))(join(cache, "agent.cjs"));

const BASE = { ...E.emptySpec(), name: "Payment checker", purpose: "Check runs.", archetype: "analyst", domain: "Finance · AP",
  steps: ["Read the run.", "Find duplicates.", "Report."], tools: [{ id: "sql_query", gate: "auto" }, { id: "send_email", gate: "approval" }],
  sources: [{ connectionId: "c1" }], skills: ["k1"], inputs: [{ label: "Payment run" }], output: { format: "Markdown", instructions: "Short." },
  trigger: { type: "manual" } };
const edit = (f) => { const s = JSON.parse(JSON.stringify(BASE)); f(s); return s; };
const PAIRS = [
  ["identical", BASE, BASE],
  ["renamed and reworded", BASE, edit((s) => { s.name = "AP checker"; s.purpose = ""; s.domain = "Finance"; })],
  ["a step inserted", BASE, edit((s) => s.steps.splice(1, 0, "Load the vendors."))],
  ["steps reordered and trimmed", BASE, edit((s) => { s.steps = ["  Find duplicates. ", "Read the run."]; })],
  ["gates", BASE, edit((s) => { s.tools = [{ id: "sql_query", gate: "approval" }, { id: "send_email", gate: "auto" }, { id: "http_request", gate: "approval" }, { id: "fetch_url", gate: "auto" }]; })],
  ["tools removed", BASE, edit((s) => { s.tools = []; })],
  ["sources and skills", BASE, edit((s) => { s.sources = [{ connectionId: "c2" }, { connectionId: "c2" }]; s.skills = ["k2", "gone"]; })],
  ["scheduled", BASE, edit((s) => { s.trigger = { type: "schedule", schedule: "every Monday 8am" }; })],
  ["schedule changed", edit((s) => { s.trigger = { type: "schedule", schedule: "daily" }; }), edit((s) => { s.trigger = { type: "schedule", schedule: "weekly", input: "x" }; })],
  ["back to manual", edit((s) => { s.trigger = { type: "schedule", schedule: "daily" }; }), BASE],
  ["inputs and deliverable", BASE, edit((s) => { s.inputs = [{ label: "Vendors" }, { label: "Payment run" }]; s.output = { format: "CSV file" }; })],
  ["guardrails", BASE, edit((s) => { s.guardrails = { ...s.guardrails, requireCitations: false, stayInScope: false, escalateOnAmbiguity: true, maxSteps: 30, extra: "Be kind." }; })],
  ["fewer steps allowed", BASE, edit((s) => { s.guardrails.maxSteps = 4; })],
  ["missing parts", {}, { name: "X", steps: ["a"], guardrails: { maxSteps: 3 } }],
  ["numbers and odd values", edit((s) => { s.archetype = 0; s.guardrails.maxSteps = "12"; }), edit((s) => { s.archetype = null; s.guardrails.maxSteps = 12; })],
];
const riskOf = (id) => ({ send_email: "medium", http_request: "medium", sql_execute: "high" })[id] ?? "low";
const skillName = (id) => ({ k1: "Duplicate check", k2: "Vendor rules" })[id] ?? "a skill since deleted";
const diffs = PAIRS.map(([name, a, b]) => ({ name, a, b, diff: E.diffSpecs(a, b, riskOf, skillName) }));

const KINDS = { c1: "postgres", c2: "http", c3: "smtp" };
const SPECS = [
  ["ready", BASE],
  ["nameless", edit((s) => { s.name = "  "; })],
  ["blank step", edit((s) => { s.steps = ["Read.", "  "]; })],
  ["no tools", edit((s) => { s.tools = []; s.steps = []; })],
  ["medium tool on auto", edit((s) => { s.tools = [{ id: "send_email", gate: "auto" }, { id: "nope", gate: "auto" }]; })],
  ["needs a connection", edit((s) => { s.sources = []; })],
  ["wrong kind", edit((s) => { s.sources = [{ connectionId: "c2" }]; })],
  ["schedule without when", edit((s) => { s.trigger = { type: "schedule" }; })],
];
const checks = [];
for (const [name, spec] of SPECS) {
  checks.push({ name, spec, withKinds: true, fails: E.validate(spec, new Map(Object.entries(KINDS))) });
  checks.push({ name, spec, withKinds: false, fails: E.validate(spec) });
}

const CONNS = [{ id: "c1", name: "AP Ledger", kind: "postgres", config: {} }, { id: "c3", name: "Mail", kind: "smtp", config: {} }];
const REPLIES = [
  ["full", JSON.stringify({ name: "Dup finder", archetype: "operator", domain: "AP", purpose: "Finds duplicates.", sources: [{ connectionId: "c1", scope: "ap" }, { connectionId: "zz" }],
    steps: ["a", "", "b", "c", "d", "e", "f", "g", "h", "i"], tools: [{ id: "sql_query", gate: "approval" }, { id: "send_email", gate: "auto" }, { id: "fetch_url" }, { id: "present_result" }, { id: "nope" }],
    inputs: [{ label: "1" }, { label: "2" }, { label: "3" }, { label: "4" }, { label: "5" }, { label: "6" }], output: { format: "CSV file" }, trigger: { type: "schedule", schedule: "every Monday" } })],
  ["fenced with chatter", "Sure!\n```json\n{\"name\":\"\",\"archetype\":\"wizard\",\"trigger\":{\"type\":\"schedule\"}}\n```"],
  ["not json", "Sorry, I cannot."],
  ["odd types", JSON.stringify({ name: 7, steps: "one", tools: [], inputs: {}, output: null })],
];
const compiles = [];
for (const [name, reply] of REPLIES) {
  globalThis.__reply = reply;
  globalThis.__captured = null;
  let result;
  try {
    result = { spec: await E.compileBrief("org-1", "Find duplicate invoices every Monday.", CONNS, "user-1") };
  } catch (e) {
    result = { error: String(e.message) };
  }
  compiles.push({ name, reply, prompt: globalThis.__captured?.prompt ?? null, opts: globalThis.__captured?.opts ?? null, result });
}

writeFileSync(join(rootPath, "backend/tests/fixtures/agent_vectors.json"), JSON.stringify({ diffs, checks, kinds: KINDS, compiles }, null, 1) + "\n");
console.log(`wrote backend/tests/fixtures/agent_vectors.json: ${diffs.length} diffs, ${checks.length} publish checks, ${compiles.length} compiles`);
process.exit(0);
