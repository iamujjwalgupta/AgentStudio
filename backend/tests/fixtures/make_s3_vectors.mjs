// Writes backend/tests/fixtures/s3_vectors.json: requests signed by the Next.js app's
// own signS3Request (src/lib/aws-s3.ts) at a fixed moment, so the Python signer can be
// checked byte for byte. Re-run from the repository root:
//   node backend/tests/fixtures/make_s3_vectors.mjs
import { createRequire } from "node:module";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const root = new URL("../../../", import.meta.url);
const rootPath = root.pathname.replace(/^\/(\w:)/, "$1");
const require = createRequire(new URL("package.json", root));
const esbuild = require("esbuild");
const cache = join(rootPath, "node_modules/.cache/s3-vectors");
mkdirSync(cache, { recursive: true });
const out = join(cache, "aws-s3.cjs");
esbuild.buildSync({
  entryPoints: [join(rootPath, "src/lib/aws-s3.ts")], bundle: true, format: "cjs", platform: "node", outfile: out,
  packages: "external", logLevel: "error",
});
const { signS3Request } = createRequire(out)(out);
const AT = "2026-11-20T09:08:07.654Z";
const RealDate = Date;
globalThis.Date = class extends RealDate {
  constructor(...a) { super(...(a.length ? a : [AT])); }
  static now() { return new RealDate(AT).getTime(); }
};
const secret = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY";
const cases = [
  { method: "GET", path: "/", queryParams: { "max-keys": "1" }, payload: "", config: { bucket: "finance-reports", region: "us-east-1", accessKeyId: "AKIAIOSFODNN7EXAMPLE" } },
  { method: "GET", path: "/", queryParams: { "max-keys": "1" }, payload: "", config: { bucket: " reports ", region: " eu-west-2 ", accessKeyId: " AKIA2 " } },
  { method: "GET", path: "/", queryParams: { "max-keys": "1" }, payload: "", config: { bucket: "b", region: "auto", accessKeyId: "K", endpoint: "https://acc.r2.cloudflarestorage.com/" } },
  { method: "GET", path: "/", queryParams: { "max-keys": "1", prefix: "a b/c" }, payload: "", config: { bucket: "b", accessKeyId: "K", endpoint: "minio.example:9000" } },
  { method: "PUT", path: "reports/q3 summary.csv", payload: "a,b\n1,2\n", contentType: "text/csv", config: { bucket: "b", region: "ap-south-1", accessKeyId: "K" } },
];
const vectors = cases.map((c) => ({ input: { ...c, secretAccessKey: secret }, at: AT, ...signS3Request({ ...c, secretAccessKey: secret }) }));
writeFileSync(join(rootPath, "backend/tests/fixtures/s3_vectors.json"), JSON.stringify(vectors, null, 2) + "\n");
console.log(`wrote backend/tests/fixtures/s3_vectors.json with ${vectors.length} signed requests`);
