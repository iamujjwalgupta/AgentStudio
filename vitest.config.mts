import { fileURLToPath } from "node:url";
import { defineConfig } from "vitest/config";

// Unit tests for pure logic in src/lib (no database, no network). Files sit next to
// the code they test as *.test.ts. Run with `npm test`; CI runs them on every push.
// `.mts` so the config loads as an ES module; the package itself stays CommonJS.
export default defineConfig({
  resolve: {
    // The same "@/..." imports the app uses (tsconfig.json "paths").
    alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) },
  },
  test: {
    environment: "node",
    include: ["src/**/*.test.ts"],
    passWithNoTests: true,
  },
});
