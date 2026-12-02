// Writes export_vectors.json: what the Next.js app's own generateExportBundle
// (src/lib/agent-exporter.ts) produces for a set of awkward agents on every
// target and runtime. Each file is recorded by its SHA-256 (the .env.example
// access token, random per download, is replaced by <token> first), so the
// fixture stays small while any difference in any file shows.
// Re-run from the repository root when the exporter changes:
//   node backend/tests/fixtures/make_export_vectors.mjs
import { createHash } from "node:crypto";
import { createRequire } from "node:module";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const root = new URL("../../../", import.meta.url);
const rootPath = root.pathname.replace(/^\/(\w:)/, "$1");
const require = createRequire(new URL("package.json", root));
const esbuild = require("esbuild");
const outDir = join(rootPath, "node_modules", ".cache", "export-vectors");
mkdirSync(outDir, { recursive: true });
const out = join(outDir, "exporter.cjs");
await esbuild.build({
  entryPoints: [join(rootPath, "src/lib/agent-exporter.ts")], bundle: true, format: "cjs", platform: "node",
  outfile: out, alias: { "@": join(rootPath, "src") }, packages: "external", logLevel: "error",
});
process.env.AUTH_SECRET ||= "vector-generation-only-not-a-secret";
const { generateExportBundle } = createRequire(out)(out);

const guard = (over = {}) => ({ maxSteps: 12, requireCitations: true, stayInScope: true, escalateOnAmbiguity: true, ...over });
const ALL_TOOLS = [
  "web_search", "fetch_url", "sql_query", "sql_execute", "http_request", "send_email", "post_message",
  "post_teams_message", "s3_upload_file", "jira_create_issue", "jira_search_issues", "github_create_issue",
  "github_read_file", "write_file", "kv_get", "kv_set", "read_document", "invoke_agent",
];
const SKILLS = [
  { id: "s1", name: "matching-rules", label: "Matching rules", description: "How we match invoices", instructions: "Match on PO, then amount ±1%." },
  { id: "s2", name: "tone", label: "Tone of voice", description: "", instructions: "Plain words.\n\n- No jargon" },
];
const CONNS = [{ id: "c1", name: "Ledger DB", kind: "postgres" }, { id: "c2", name: "Slack", kind: "slack" }];

const AGENTS = {
  everything: {
    name: "Invoice matcher",
    spec: {
      name: "Invoice matcher", domain: "Automobile · P2P (Vendor Payment Excise)", purpose: "Match every invoice to its PO.",
      provider: "gemini", model: "gemini-2.5-pro",
      steps: ["Read the bank file", "Match", "Report the breaks"],
      sources: [{ connectionId: "c1", scope: "ap schema" }, { connectionId: "gone" }],
      inputs: [
        { key: "bank_file", label: "Bank file", hint: "CSV from the bank", type: "file", required: true },
        { label: "Cut-off date", hint: "" }, { label: "Tolerance", hint: "percent" }, { label: "Who to tell" },
        { label: "Region", options: ["EU", "US"], accept: [".csv"] },
      ],
      tools: ALL_TOOLS.map((id, n) => ({ id, gate: n % 3 === 0 ? "approval" : "auto" })),
      output: { format: "markdown", instructions: "Lead with the breaks." },
      guardrails: guard({ maxSteps: "15", extra: "Never pay anything.", dlpEnabled: true, rateLimitRpm: 30 }),
      trigger: { type: "schedule", schedule: "every working day at 07:30" },
      swarm: { enabled: true },
      skills: ["s1", "s2"],
    },
    skills: SKILLS, version: 3,
  },
  minimal: {
    name: "Board notes",
    spec: { name: "Board notes", steps: [], tools: [], sources: [], output: { format: "text" }, guardrails: { maxSteps: 8 } },
    skills: [], version: null,
  },
  odd: {
    name: "Café */ \"\"\" — Ünïcode\nline",
    spec: {
      name: "ignored", provider: "anthropic", model: "claude-sonnet-5-5", purpose: "",
      steps: ["One", 2, null], sources: [],
      inputs: [{ label: "" }, { key: "k", label: "Number of days", required: false }],
      tools: [{ id: "made_up" }, { id: "read_document", gate: "approval" }, { id: "invoke_agent" }, { id: "post_message", gate: "approval" }],
      output: { format: "table", instructions: "" },
      guardrails: { maxSteps: 7.5, rateLimitRpm: 0, requireCitations: false },
      trigger: { type: "manual" },
    },
    skills: [SKILLS[1]], version: 1,
  },
  nameless: {
    name: "",
    spec: {
      name: "", provider: "openai", model: "gpt-4.1", steps: ["Only step"], sources: [{ connectionId: "c2" }],
      tools: [{ id: "s3_upload_file", gate: "approval" }, { id: "kv_set" }, { id: "send_email" }],
      output: { format: "markdown" }, guardrails: { maxSteps: 0 },
    },
    skills: [], version: 12,
  },
};

const sha = (s) => createHash("sha256").update(s, "utf8").digest("hex");
const cases = [];
for (const [key, a] of Object.entries(AGENTS)) {
  for (const target of ["gcp", "aws", "azure", "docker", "python"]) {
    for (const runtime of ["container", "serverless"]) {
      for (const withheld of key === "everything" ? [false, true] : [false]) {
        const bundle = generateExportBundle({
          spec: a.spec, agentName: a.name, version: a.version, target, runtime,
          skills: a.skills, skillsWithheld: withheld, connections: CONNS,
        });
        const files = bundle.files.map((f) => ({
          path: f.path, language: f.language, description: f.description,
          sha256: sha(f.path === ".env.example" ? f.content.replace(/^AGENT_API_TOKEN=.*$/m, "AGENT_API_TOKEN=<token>") : f.content),
        }));
        cases.push({ agent: key, target, runtime, withheld, bundle: { ...bundle, files } });
      }
    }
  }
}
const target = join(rootPath, "backend/tests/fixtures/export_vectors.json");
writeFileSync(target, JSON.stringify({ connections: CONNS, agents: AGENTS, cases }, null, 1) + "\n");
console.log("wrote", target, cases.length, "cases");
