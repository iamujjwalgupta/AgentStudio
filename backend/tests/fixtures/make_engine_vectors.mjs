// Writes backend/tests/fixtures/engine_vectors.json: what the Next.js run engine's own
// rules give for many inputs, with no database:
//   - maskPII (src/lib/guardrails.ts), composeRunInput and missingRequired
//     (src/lib/run-input.ts), effectiveGate and raisedByFloor (src/lib/gates.ts);
//   - from src/lib/orchestrator.ts, exported here only for this: announcesWork,
//     stoppedAtStep, unusedActions and safeTrimToolOutput;
//   - buildSystemPrompt (src/lib/ai.ts) with the run engine's options;
//   - modelTools (src/lib/tools.ts).
// Re-run from the repository root when that code changes:
//   node backend/tests/fixtures/make_engine_vectors.mjs
import { createRequire } from "node:module";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const root = new URL("../../../", import.meta.url);
const rootPath = root.pathname.replace(/^\/(\w:)/, "$1");
const require = createRequire(new URL("package.json", root));
const esbuild = require("esbuild");
const cache = join(rootPath, "node_modules/.cache/engine-vectors");
mkdirSync(cache, { recursive: true });
process.env.AUTH_SECRET ||= "vectors-only-not-a-secret";
const entry = join(cache, "entry.ts");
writeFileSync(
  entry,
  [
    'export { maskPII } from "@/lib/guardrails";',
    'export { composeRunInput, missingRequired } from "@/lib/run-input";',
    'export { effectiveGate, raisedByFloor } from "@/lib/gates";',
    'export { announcesWork, stoppedAtStep, unusedActions, safeTrimToolOutput } from "@/lib/orchestrator";',
    'export { buildSystemPrompt } from "@/lib/ai";',
    'export { modelTools } from "@/lib/tools";',
  ].join("\n"),
);
await esbuild.build({
  entryPoints: [entry], bundle: true, format: "cjs", platform: "node", outfile: join(cache, "engine.cjs"),
  alias: { "@": join(rootPath, "src") }, packages: "external", logLevel: "error",
  plugins: [{
    name: "export-private",
    setup(b) {
      b.onLoad({ filter: /orchestrator\.ts$/ }, (a) => ({
        contents: readFileSync(a.path, "utf8") + "\nexport { announcesWork, stoppedAtStep, unusedActions, safeTrimToolOutput };\n",
        loader: "ts",
      }));
    },
  }],
});
const E = createRequire(join(cache, "engine.cjs"))(join(cache, "engine.cjs"));
// A bad custom pattern is reported on the console and skipped; the report is not wanted here.
console.warn = () => {};

// ── masking ──
const TEXTS = [
  "",
  "Nothing sensitive here.",
  "Card 4111111111111111 and 4111 1111 1111 1111 and 5500-0000-0000-0004, also 378282246310005.",
  "Mail ap@corp.example or First.Last+tag@sub.domain.co.uk; not an email: a@b",
  "Bearer abcdefghijklmnopqrstuvwxyz012345 then sk-ant-abcdefghijklmnopqrstuvwxyz and sk-abcdefghijklmnopqrstu",
  "AIza" + "B".repeat(35) + " ghp_" + "c".repeat(36) + " AKIAABCDEFGHIJKLMNOP",
  'api_key = "abcdefghijklmnop1234" and PASSWORD: \'Zz!@#$%^&*Zz12345678\'',
  "-----BEGIN RSA PRIVATE KEY-----\nMIIEow\nabc\n-----END RSA PRIVATE KEY-----",
  "Call +1 555-123-4567 or (555) 123 4567 or 555.123.4567; SSN 123-45-6789 or 123456789.",
  "INV-1001 and inv-22 and Ref ABC/123",
  "Ünïcödé ap@corp.example — 4111 1111 1111 1111 ✓",
];
const OPTIONS = [
  {},
  { enabled: true },
  { enabled: true, redactCreditCards: false },
  { enabled: true, redactEmails: false, redactPhoneNumbers: false },
  { enabled: true, redactCredentials: false },
  { enabled: true, redactCreditCards: false, redactEmails: false, redactCredentials: false, redactPhoneNumbers: false,
    customPatterns: [{ name: "inv", pattern: "INV-\\d+", replacement: "[INV]" }, { name: "ref", pattern: "ref\\s+\\w+/\\d+", replacement: "" },
      { name: "bad", pattern: "(", replacement: "x" }] },
  { enabled: true, customPatterns: [{ name: "Named", pattern: "(?<id>INV)-(\\d+)", replacement: "[N]" }] },
  { dlpEnabled: true },
];
const mask = [];
for (const t of TEXTS) for (const o of OPTIONS) mask.push({ text: t, options: o, result: E.maskPII(t, o) });

// ── run input ──
const SPECS = [
  { inputs: [] },
  { inputs: [{ key: "period", label: "Period", type: "text", required: true }, { key: "file", label: "Payment run file", type: "file", required: true }, { key: "note", label: "Note", type: "text" }] },
  { inputs: [{ label: "Bank statement upload" }, { label: "Cut-off date", required: true }, { key: "", label: "Amount threshold" }] },
  { inputs: ["oops", null, { key: "k", label: "K", required: true }] },
  {},
];
const VALUES = [
  {},
  { period: " Q3 ", file: "run.csv", note: "" },
  { bank_statement_upload: "bank.xlsx", cut_off_date: "2026-09-30", input_3: 5000, k: 0 },
  { period: "   ", file: null, k: "x" },
];
const FREE = ["", "  Please hurry.  ", "Begin."];
const runInput = [];
for (const s of SPECS) for (const v of VALUES) for (const f of FREE) {
  let composed, missing;
  try { composed = E.composeRunInput(s, v, f); } catch (e) { composed = { error: String(e.message) }; }
  try { missing = E.missingRequired(s, v); } catch (e) { missing = { error: String(e.message) }; }
  runInput.push({ spec: s, values: v, freeText: f, composed, missing });
}

// ── gates ──
const gates = [];
for (const tool of [undefined, { risk: "low" }, { risk: "low", implicit: true }, { risk: "medium" }, { risk: "high" }])
  for (const specGate of [undefined, "auto", "approval"])
    for (const runtime of [false, true])
      gates.push({ tool: tool ?? null, specGate: specGate ?? null, runtime, gate: E.effectiveGate(tool, specGate, runtime), floor: E.raisedByFloor(tool, specGate) });

// ── the engine's judgements ──
const REPLIES = [
  "", "   ", "Now I will compare the invoices:", "I will now proceed to check the vendors. ".repeat(80),
  "I understand. Now, I'll now look at it", "Here is the result. All clean.", "Let me check the totals next.",
  "Results below…", "The summary is complete. Next, I need to verify the GST", "x".repeat(2600) + " I will do it.",
  "Summary\n\nTwo duplicates.\n\nNext I will email AP.", "I am going to hold INV-2 now!", "Total: ",
  "y".repeat(2540) + " Then I will do it.", "I have completed Step 4 of the procedure.", "I have completed step 9.", "Step 2 is complete. More to do.",
  "Done with procedure step 1", "finished step 0", "Step 3 done", "We completed step 12 of 3", "😀".repeat(300) + " Let me now go",
  "A".repeat(500) + " I'll", "Résumé: I'm going to", "Fine. I need to",
];
const judgements = REPLIES.map((t) => ({ text: t, announces: E.announcesWork(t), stoppedAt: [0, 3, 5, 10].map((n) => E.stoppedAtStep(t, n)) }));

const UNUSED = [
  [{ tools: [] }, []],
  [{ tools: [{ id: "send_email" }, { id: "write_file" }, { id: "sql_query" }, { id: "nope" }, { id: "sql_execute" }] }, [
    { role: "assistant", content: [{ type: "tool_use", name: "send_email" }] },
    { role: "assistant", content: "text" },
    { role: "user", content: [{ type: "tool_use", name: "write_file" }] },
  ]],
  [{ tools: [{ id: "post_message" }, { id: "kv_set" }] }, [{ role: "assistant", content: [{ type: "tool_use", name: "present_result" }, { type: "tool_use", name: "kv_set" }] }]],
];
const unused = UNUSED.map(([spec, messages]) => ({ spec, messages, result: E.unusedActions(spec, messages) }));

const OUTPUTS = [
  null, undefined, "", "short", "y".repeat(20001), "😀".repeat(10001), [], Array.from({ length: 51 }, (_, i) => ({ i })),
  Array.from({ length: 50 }, (_, i) => i), { a: 1, b: [1, 2, { c: "d" }], e: null, f: 1.5, g: true },
  { big: "z".repeat(25000) }, Array.from({ length: 40 }, () => "w".repeat(600)), 0, 12.5, false,
];
const trims = OUTPUTS.map((o) => ({ out: o === undefined ? { undefined: true } : o, result: E.safeTrimToolOutput(o) }));

// ── the system prompt, as the engine builds it ──
const PSPEC = {
  name: "Payment checker", purpose: "Check the run.", domain: "Finance", steps: ["Read.", "Check."],
  sources: [{ connectionId: "c1", scope: "ap schema" }, { connectionId: "c2" }], tools: [{ id: "send_email", gate: "approval" }, { id: "sql_query", gate: "auto" }],
  inputs: [{ key: "file", label: "Payment run file", type: "file", required: true }],
  output: { format: "markdown", instructions: "A table." }, guardrails: { maxSteps: 8, requireCitations: true, stayInScope: true, escalateOnAmbiguity: true, extra: "Be kind." },
};
const SKILLS = [{ id: "s1", name: "dup", label: "Dup", description: "Duplicates.", instructions: "x" }];
const prompts = [];
for (const presentResult of [false, true]) for (const followUp of [false, true]) {
  prompts.push({ spec: PSPEC, names: { c1: "AP Ledger" }, skills: SKILLS, presentResult, followUp, prompt: E.buildSystemPrompt(PSPEC, { c1: "AP Ledger" }, SKILLS, { presentResult, followUp }) });
}

// ── the tools offered ──
const TOOLSETS = [
  [[], []], [[{ id: "send_email" }, { id: "load_skill" }, { id: "send_email" }, { id: "nope" }], ["present_result"]],
  [[{ id: "sql_query" }], ["present_result", "load_skill", "read_document", "query_files", "sql_query"]],
];
const offered = TOOLSETS.map(([granted, also]) => ({ granted, also, tools: E.modelTools(granted, also) }));

writeFileSync(
  join(rootPath, "backend/tests/fixtures/engine_vectors.json"),
  JSON.stringify({ mask, runInput, gates, judgements, unused, trims, prompts, offered }, null, 1) + "\n",
);
console.log(`wrote backend/tests/fixtures/engine_vectors.json: ${mask.length} maskings, ${runInput.length} run inputs, ${gates.length} gates, ${judgements.length} replies, ${trims.length} outputs, ${prompts.length} prompts`);
