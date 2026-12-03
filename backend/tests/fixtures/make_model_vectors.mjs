// Writes backend/tests/fixtures/model_vectors.json: what the Next.js app's own model
// code sends and returns, for scripted provider answers, with no network:
//   - modelStep (src/lib/models.ts): every request (URL, the headers that matter,
//     body) and the result or the error, including retries and Flash stepping up to Pro;
//   - draftSkill (src/lib/ai.ts): the exact prompt and options it drafts with, and the
//     skill it makes of a reply.
// Re-run from the repository root when that code changes:
//   node backend/tests/fixtures/make_model_vectors.mjs
import { createRequire } from "node:module";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const root = new URL("../../../", import.meta.url);
const rootPath = root.pathname.replace(/^\/(\w:)/, "$1");
const require = createRequire(new URL("package.json", root));
const esbuild = require("esbuild");
const cache = join(rootPath, "node_modules/.cache/model-vectors");
mkdirSync(cache, { recursive: true });
const build = async (entry, out, plugins = []) => {
  await esbuild.build({
    entryPoints: [join(rootPath, entry)], bundle: true, format: "cjs", platform: "node", outfile: join(cache, out),
    alias: { "@": join(rootPath, "src") }, packages: "external", logLevel: "error", plugins,
  });
  return createRequire(join(cache, out))(join(cache, out));
};
process.env.AUTH_SECRET ||= "vectors-only-not-a-secret";
const { modelStep } = await build("src/lib/models.ts", "models.cjs");

// No waiting between retries.
globalThis.setTimeout = (fn) => { fn(); return 0; };

const KEEP = ["content-type", "x-goog-api-key", "x-api-key", "anthropic-version", "authorization", "api-key"];
let queue = [];
let seen = [];
globalThis.fetch = async (url, init) => {
  const headers = Object.fromEntries(Object.entries(init.headers || {}).map(([k, v]) => [k.toLowerCase(), v]).filter(([k]) => KEEP.includes(k)));
  seen.push({ url: String(url), method: init.method, headers, body: JSON.parse(init.body) });
  const next = queue.shift();
  if (!next) throw new Error("no scripted answer left");
  return new Response(JSON.stringify(next.json ?? {}), { status: next.status ?? 200 });
};

const gemini = (model = "gemini-2.5-flash") => ({ engine: "gemini", apiKey: "gk", model, source: "connection" });
const anthropic = { engine: "anthropic", apiKey: "ak", model: "claude-sonnet-5-5", source: "connection" };
const openai = { engine: "openai", apiKey: "ok", model: "gpt-4.1", source: "connection", baseUrl: "https://api.openai.com/v1" };
const azure = { engine: "azure_openai", apiKey: "zk", model: "gpt 4o", source: "connection", baseUrl: "https://res.openai.azure.com/openai/deployments/gpt%204o", apiVersion: "2024-10-21" };
const compatible = { engine: "openai_compatible", apiKey: "", model: "llama3.1", source: "connection", baseUrl: "http://10.0.0.5:11434/v1" };

const G_OK = { json: { candidates: [{ content: { parts: [{ text: "planning", thought: true }, { text: "Hello " }, { text: "there" }] } }], usageMetadata: { promptTokenCount: 120, cachedContentTokenCount: 20, candidatesTokenCount: 30, thoughtsTokenCount: 5 } } };
const G_EMPTY = { json: { candidates: [{ content: { parts: [] }, finishReason: "STOP" }] } };
const A_OK = { json: { content: [{ type: "text", text: "Hi" }, { type: "thinking", thinking: "x" }], usage: { input_tokens: 11, output_tokens: 7, cache_read_input_tokens: 3, cache_creation_input_tokens: 2 } } };
const O_OK = { json: { choices: [{ message: { content: "Hi" } }], usage: { prompt_tokens: 50, completion_tokens: 9, prompt_tokens_details: { cached_tokens: 10 } } } };
const steps = [
  ["gemini ok", gemini(), [G_OK]],
  ["gemini busy then ok", gemini(), [{ status: 503, json: { error: { message: "overloaded" } } }, G_OK]],
  ["gemini empty then ok", gemini(), [G_EMPTY, G_OK]],
  ["gemini flash steps up to pro", gemini(), [G_EMPTY, G_EMPTY, G_EMPTY, G_OK]],
  ["gemini pro empty three times", gemini("gemini-2.5-pro"), [G_EMPTY, G_EMPTY, G_EMPTY]],
  ["gemini key rejected", gemini(), [{ status: 400, json: { error: { message: "API key not valid. Please pass a valid API key." } } }]],
  ["gemini quota five times", gemini(), Array(5).fill({ status: 429, json: { error: { message: "quota" } } })],
  ["gemini out of room", gemini(), [{ json: { candidates: [{ content: { parts: [] }, finishReason: "MAX_TOKENS" }] } }]],
  ["gemini blocked", gemini(), [{ json: { promptFeedback: { blockReason: "SAFETY" } } }]],
  ["gemini odd status", gemini(), [{ status: 409, json: { error: { message: "conflict" } } }]],
  ["anthropic ok", anthropic, [A_OK]],
  ["anthropic empty then ok", anthropic, [{ json: { content: [] } }, A_OK]],
  ["anthropic overloaded five times", anthropic, Array(5).fill({ status: 529, json: { error: { message: "Overloaded" } } })],
  ["anthropic out of credit", anthropic, [{ status: 400, json: { error: { message: "Your credit balance is too low to access the API." } } }]],
  ["anthropic unknown model", anthropic, [{ status: 404, json: { error: { message: "model: claude-x" } } }]],
  ["openai ok", openai, [O_OK]],
  ["openai rejected", openai, [{ status: 401, json: { error: { message: "Incorrect API key provided" } } }]],
  ["openai empty three times", openai, [{ json: { choices: [{ message: { content: "" }, finish_reason: "length" }] } }, { json: { choices: [{ message: {} }] } }, { json: { choices: [] } }]],
  ["azure ok", azure, [O_OK]],
  ["compatible ok", compatible, [O_OK]],
  ["compatible forbidden", compatible, [{ status: 403, json: { message: "region not allowed" } }]],
];
const stepVectors = [];
for (const [name, access, answers] of steps) {
  queue = answers.map((a) => ({ ...a }));
  seen = [];
  let result;
  try {
    const out = await modelStep(access, { system: "Follow the instructions exactly.", messages: [{ role: "user", content: "Write it." }], tools: [], maxTokens: 4000 });
    result = { content: out.content, usage: out.usage, model: out.model ?? null, gemini: out.gemini ?? null };
  } catch (e) {
    result = { error: String(e?.message || e) };
  }
  stepVectors.push({ name, access, answers, requests: seen, result });
}

// draftSkill, with draftText stood in for: the prompt it sends, and what it makes of a reply.
let captured = null;
let reply = "";
const { draftSkill } = await build("src/lib/ai.ts", "ai.cjs", [{
  name: "draft-text",
  setup(b) {
    b.onResolve({ filter: /^\.\/models$/ }, () => ({ path: "draft-text", namespace: "stub" }));
    b.onLoad({ filter: /.*/, namespace: "stub" }, () => ({
      contents: "exports.draftText = async (orgId, prompt, opts) => { globalThis.__captured = { orgId, prompt, opts }; return { text: globalThis.__reply, engine: 'gemini', model: 'm' }; };",
      loader: "js",
    }));
  },
}]);
const drafts = [
  ["plain", "Check for duplicate invoices before paying.", '{"label":"Duplicate Invoice Check","description":"When paying.","instructions":"1. Look."}'],
  ["fenced with chatter", "Month-end close.", 'Sure!\n```json\n{"label":"Close","description":"d","instructions":"# Steps\\n1. a"}\n```\nDone.'],
  ["fields missing", "x", "{}"],
  ["long label", "y", JSON.stringify({ label: "L".repeat(95) + "😀", description: "d".repeat(410), instructions: "i" })],
  ["not a skill", "z", "Sorry, I can't help with that."],
  ["numbers", "n", '{"label": 42, "description": 0, "instructions": true}'],
];
const draftVectors = [];
for (const [name, brief, text] of drafts) {
  globalThis.__reply = text;
  globalThis.__captured = null;
  let result;
  try {
    result = { draft: await draftSkill("org-1", brief, "user-1") };
  } catch (e) {
    result = { error: String(e?.message || e) };
  }
  const c = globalThis.__captured;
  draftVectors.push({ name, brief, reply: text, prompt: c?.prompt ?? null, opts: c?.opts ?? null, result });
}

writeFileSync(join(rootPath, "backend/tests/fixtures/model_vectors.json"), JSON.stringify({ steps: stepVectors, drafts: draftVectors }, null, 1) + "\n");
console.log(`wrote backend/tests/fixtures/model_vectors.json: ${stepVectors.length} model steps, ${draftVectors.length} drafts`);
