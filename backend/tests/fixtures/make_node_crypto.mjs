// Writes node_crypto.json: secrets sealed by the Next.js app's own encrypt()
// (src/lib/crypto.ts), for checking the Python side reads them, and the key the
// test seals them with. Re-run from the repository root:
//   node backend/tests/fixtures/make_node_crypto.mjs
import { createRequire } from "node:module";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const root = new URL("../../../", import.meta.url);
const rootPath = root.pathname.replace(/^\/(\w:)/, "$1");
const require = createRequire(new URL("package.json", root));
const esbuild = require("esbuild");
const outDir = join(rootPath, "node_modules", ".cache", "node-crypto");
mkdirSync(outDir, { recursive: true });
const out = join(outDir, "crypto.cjs");
await esbuild.build({
  entryPoints: [join(rootPath, "src/lib/crypto.ts")], bundle: true, format: "cjs", platform: "node",
  outfile: out, packages: "external", logLevel: "error",
});
const SECRET = "crypto-fixture-secret-0123456789-abcdefghij";
process.env.AUTH_SECRET = SECRET;
const { encrypt } = createRequire(out)(out);
const plains = ["", "smtp-password", "https://hooks.slack.com/services/T000/B000/XXXX", "ünïcödé ✓ 🔑", "x".repeat(5000)];
const target = join(rootPath, "backend/tests/fixtures/node_crypto.json");
writeFileSync(target, JSON.stringify({ secret: SECRET, sealed: plains.map((p) => ({ plain: p, blob: encrypt(p) })) }, null, 1) + "\n");
console.log("wrote", target);
