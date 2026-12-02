import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { vi } from "vitest";
import { StatusPage } from "./StatusPage";

function respond(routes: Record<string, { status?: number; body: unknown }>) {
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const path = String(input);
    const hit = routes[path];
    if (!hit) return new Response(JSON.stringify({ detail: "Not Found" }), { status: 404 });
    return new Response(JSON.stringify(hit.body), { status: hit.status ?? 200 });
  });
}

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <StatusPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

test("shows the API and database as up", async () => {
  respond({ "/api/health": { body: { ok: true, db: true, build: "abc123" } } });
  renderPage();
  expect(await screen.findByText("Connected")).toBeTruthy();
  expect(screen.getByText("abc123")).toBeTruthy();
});

test("shows the database as not reachable when health answers 503", async () => {
  respond({ "/api/health": { status: 503, body: { ok: false, db: false, build: "local" } } });
  renderPage();
  expect(await screen.findByText("Not reachable")).toBeTruthy();
});

test("explains how to start the API when it cannot be reached", async () => {
  respond({});
  renderPage();
  expect((await screen.findByRole("alert")).textContent).toContain("The API is not reachable");
});

test("runs the test graph and shows its reply and steps", async () => {
  respond({
    "/api/health": { body: { ok: true, db: true, build: "local" } },
    "/api/dev/graph-smoke": { body: { reply: "Received: hi", steps: ["plan", "respond"], trace_id: null, trace_url: null } },
  });
  renderPage();
  fireEvent.click(screen.getByRole("button", { name: "Run test graph" }));
  expect(await screen.findByText("Received: hi")).toBeTruthy();
  expect(screen.getByText("plan → respond")).toBeTruthy();
  expect(screen.getByText("Tracing is off (no Langfuse keys)")).toBeTruthy();
});
