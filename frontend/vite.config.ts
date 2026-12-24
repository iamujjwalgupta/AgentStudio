import { fileURLToPath } from "node:url";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// The API runs separately (backend/, FastAPI). In development Vite forwards /api to
// it, so the browser sees one origin, exactly as it will in production.
const apiTarget = process.env.API_URL ?? "http://127.0.0.1:8010";

// Tests run as if the reader sits in New York, whatever machine they run on. Their workspace is
// in Kolkata (src/test/renderApp.tsx), so a time shown in the browser's own zone is caught.
if (process.env.VITEST) process.env.TZ = "America/New_York";

export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) },
  },
  server: {
    // Not 5173 (Vite's default) or 3000 (the Next.js app), which are often taken.
    // Override with PORT=... if 5190 is in use too.
    port: Number(process.env.PORT ?? 5190),
    strictPort: true,
    // Only /api/…: a plain "/api" prefix would also send pages such as /api-keys to the API.
    // /assets/… is an app's bundle, asked for from a page loaded via Agent Studio
    // (backend/app/api/app_proxy.py).
    proxy: {
      "^/api/": { target: apiTarget, changeOrigin: false },
      "^/assets/": { target: apiTarget, changeOrigin: false },
    },
  },
  // This app's own bundles go under /static, leaving /assets to the apps above.
  build: { assetsDir: "static" },
  test: {
    environment: "jsdom",
    globals: true,
    include: ["src/**/*.test.{ts,tsx}"],
    setupFiles: ["src/test/setup.ts"],
    // A test may wait up to 5 s for the page (src/test/setup.ts); a whole test gets 15 s.
    testTimeout: 15_000,
  },
});
