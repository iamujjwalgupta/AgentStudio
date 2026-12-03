// Writes backend/app/domain/connection_types.json: the kinds of connection agents can
// use, their groups and what each asks for, read from the Next.js app's own
// src/lib/connection-types.ts. Re-run from the repository root when they change:
//   node backend/tests/fixtures/make_connection_types.mjs
import { createRequire } from "node:module";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const root = new URL("../../../", import.meta.url);
const rootPath = root.pathname.replace(/^\/(\w:)/, "$1");
const require = createRequire(new URL("package.json", root));
const esbuild = require("esbuild");
// Inside the project, so the bundle's external packages resolve from its node_modules.
const cache = join(rootPath, "node_modules/.cache/connection-types");
mkdirSync(cache, { recursive: true });
const out = join(cache, "connection-types.cjs");
esbuild.buildSync({
  entryPoints: [join(rootPath, "src/lib/connection-types.ts")], bundle: true, format: "cjs", platform: "node", outfile: out,
  alias: { "@": join(rootPath, "src") }, packages: "external", logLevel: "error",
});
const { CONNECTION_GROUPS, CONNECTION_TYPES, SINGLE_KINDS, MODEL_KINDS } = createRequire(out)(out);
const data = { groups: CONNECTION_GROUPS, types: CONNECTION_TYPES, single: [...SINGLE_KINDS], model: [...MODEL_KINDS] };
writeFileSync(join(rootPath, "backend/app/domain/connection_types.json"), JSON.stringify(data, null, 2) + "\n");
console.log(`wrote backend/app/domain/connection_types.json with ${CONNECTION_TYPES.length} kinds`);
