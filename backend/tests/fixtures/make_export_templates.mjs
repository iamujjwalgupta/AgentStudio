// Writes backend/app/export/templates.json: the code templates and tables the
// Next.js app's src/lib/agent-exporter.ts builds packages from, plus the tool
// definitions, models and provider labels it reads. Evaluated from that file
// itself, so the generated packages carry exactly the same code.
// Re-run from the repository root when the exporter or tools change:
//   node backend/tests/fixtures/make_export_templates.mjs
import { createRequire } from "node:module";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const root = new URL("../../../", import.meta.url);
const rootPath = root.pathname.replace(/^\/(\w:)/, "$1");
const require = createRequire(new URL("package.json", root));
const esbuild = require("esbuild");

// The exporter keeps these module-private; expose them for this build only.
const PRIVATE = [
  "SUPPORT", "ENV", "PLATFORM", "NODE_ACTIONS", "NODE_JIRA", "NODE_REDIS", "NODE_CORE", "NODE_CLI",
  "NODE_SERVER", "LAMBDA_HANDLER", "GCF_HANDLER", "NODE_DOCKERFILE", "PY_ACTIONS", "PY_JIRA", "PY_GITHUB",
  "PY_REDIS", "PY_CORE", "PY_RUN", "PY_SERVER", "PY_DOCKERFILE", "GCP_ENV_FILE",
];
const entry = join(rootPath, "src/lib/agent-exporter.ts").replace(/\\/g, "/");
// Inside node_modules so the bundle's external packages (jszip, pg...) resolve.
const outDir = join(rootPath, "node_modules", ".cache", "export-templates");
mkdirSync(outDir, { recursive: true });
const out = join(outDir, "exporter.cjs");
await esbuild.build({
  stdin: {
    contents: `export * from ${JSON.stringify(entry)};\nexport { MODEL, ENGINE_MODELS } from ${JSON.stringify(join(rootPath, "src/lib/models.ts").replace(/\\/g, "/"))};\nexport { PROVIDERS } from ${JSON.stringify(join(rootPath, "src/lib/providers.ts").replace(/\\/g, "/"))};\nexport { SELECTABLE_TOOLS } from ${JSON.stringify(join(rootPath, "src/lib/tools.ts").replace(/\\/g, "/"))};`,
    resolveDir: rootPath,
    loader: "ts",
  },
  bundle: true, format: "cjs", platform: "node", outfile: out,
  alias: { "@": join(rootPath, "src") }, packages: "external", logLevel: "error",
  plugins: [{
    name: "expose",
    setup(b) {
      b.onLoad({ filter: /agent-exporter\.ts$/ }, (a) => ({
        contents: readFileSync(a.path, "utf8") + `\nexport { ${PRIVATE.join(", ")} };\n`,
        loader: "ts",
      }));
    },
  }],
});
process.env.AUTH_SECRET ||= "template-generation-only-not-a-secret";
const m = createRequire(out)(out);

const data = {
  _generated: "by backend/tests/fixtures/make_export_templates.mjs from src/lib/agent-exporter.ts; do not edit",
  MODEL: m.MODEL,
  GEMINI_MODELS: m.ENGINE_MODELS.gemini,
  PROVIDER_LABELS: Object.fromEntries(Object.entries(m.PROVIDERS).map(([k, v]) => [k, v.label])),
  TOOLS: m.SELECTABLE_TOOLS.map((t) => ({ id: t.id, label: t.label, description: t.description, schema: t.schema })),
  ...Object.fromEntries(PRIVATE.map((k) => [k, m[k]])),
};
const target = join(rootPath, "backend/app/export/templates.json");
writeFileSync(target, JSON.stringify(data, null, 1) + "\n");
console.log("wrote", target, Object.keys(data).length, "entries");
