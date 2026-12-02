import { fireEvent, screen, within } from "@testing-library/react";
import { ANN, fakeApi, renderApp } from "@/test/renderApp";

test("shows the API and database as up", async () => {
  fakeApi();
  renderApp("/status");
  expect(await screen.findByText("Connected")).toBeTruthy();
  expect(screen.getByText("abc123")).toBeTruthy();
});

test("shows the database as not reachable when health answers 503", async () => {
  fakeApi({ extra: { "GET /api/health": () => ({ status: 503, body: { ok: false, db: false, build: "local" } }) } });
  renderApp("/status");
  expect(await screen.findByText("Not reachable")).toBeTruthy();
});

test("explains how to start the API when health cannot be reached", async () => {
  fakeApi({ extra: { "GET /api/health": () => ({ status: 502, body: null }) } });
  renderApp("/status");
  expect((await screen.findByRole("alert")).textContent).toContain("The API is not reachable");
});

test("shows who is signed in and what they may do", async () => {
  fakeApi();
  renderApp("/status");
  const panel = (await screen.findByRole("heading", { name: "Your access" })).closest("section")!;
  expect(within(panel).getByText("Ann Lee")).toBeTruthy();
  expect(within(panel).getByText("Acme Finance · owner")).toBeTruthy();
  for (const label of ["Manage members", "Publish agents", "Create workspaces", "Decide approvals"]) {
    expect(within(panel).getByText(label)).toBeTruthy();
  }
  expect(within(panel).getByText("Acme Finance, Beta Ltd")).toBeTruthy();
});

test("a builder without extra permissions is told what they can do", async () => {
  fakeApi({ me: { ...ANN, role: "builder", is_owner: false, permissions: [], can_manage_members: false, can_publish: false } });
  renderApp("/status");
  const panel = (await screen.findByRole("heading", { name: "Your access" })).closest("section")!;
  expect(within(panel).getByText("Acme Finance · builder")).toBeTruthy();
  expect(within(panel).getByText("Build and run agents")).toBeTruthy();
});

test("runs the test graph and shows its reply and steps", async () => {
  fakeApi({
    extra: {
      "POST /api/dev/graph-smoke": () => ({
        body: { reply: "Received: hi", steps: ["plan", "respond"], trace_id: null, trace_url: null },
      }),
    },
  });
  renderApp("/status");
  fireEvent.click(await screen.findByRole("button", { name: "Run test graph" }));
  expect(await screen.findByText("Received: hi")).toBeTruthy();
  expect(screen.getByText("plan → respond")).toBeTruthy();
  expect(screen.getByText("Tracing is off (no Langfuse keys)")).toBeTruthy();
});
