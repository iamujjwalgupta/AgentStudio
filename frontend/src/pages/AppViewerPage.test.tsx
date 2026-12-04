/**
 * @vitest-environment-options {"url": "http://localhost:5190/"}
 * At the new app's address (5190), where its links and examples must point; jsdom's
 * default address (3000) was the Next.js app's.
 */
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import type { EmbeddedApp } from "@/api/client";
import { createBridgeMessage } from "@/lib/agentBridge";
import { fakeApi, renderApp } from "@/test/renderApp";

const APP: EmbeddedApp = {
  id: "a1", org_id: "o-1", name: "Recon App", description: "", url: "https://recon.example/start", category: "dashboard",
  icon: "chart", display_mode: "canvas", permissions: "proxy", position: 0, is_builtin: false,
  created_at: "2026-11-01T00:00:00Z", updated_at: "2026-11-02T00:00:00Z",
};
const AGENTS = [{ id: "g1", name: "Invoice matcher" }, { id: "g2", name: "Variance explainer" }];

function viewerApi(app: EmbeddedApp = APP) {
  const sent: { method: string; path: string; body: any }[] = [];
  const handlers: Record<string, (init: RequestInit | undefined, url: URL) => { status?: number; body: unknown }> = {
    [`GET /api/apps/${app.id}/canvas`]: () => ({ body: { app, apps: [app], agents: AGENTS } }),
    "GET /api/apps/gone/canvas": () => ({ status: 404, body: { error: "Application not found." } }),
    [`PUT /api/apps/${app.id}`]: (init, url) => {
      sent.push({ method: "PUT", path: url.pathname, body: JSON.parse(String(init?.body)) });
      return { body: { app: { ...app, ...JSON.parse(String(init?.body)) } } };
    },
    "POST /api/runs": (init, url) => {
      sent.push({ method: "POST", path: url.pathname, body: JSON.parse(String(init?.body)) });
      return { body: { runId: "r9" } };
    },
    "GET /api/runs/r9": () => ({ body: { run: { id: "r9", status: "completed", output: "March is off by the late accruals." } } }),
  };
  return { sent, handlers };
}

const frame = () => document.querySelector("iframe.cv-iframe") as HTMLIFrameElement;
const opened = () => waitFor(() => expect(frame()).toBeTruthy());
const send = (data: unknown, source: MessageEventSource | null) =>
  act(() => {
    window.dispatchEvent(new MessageEvent("message", { data, source }));
  });

test("an app loads the way its setting says, and a different way can be tried and saved", async () => {
  const api = viewerApi();
  fakeApi({ extra: api.handlers });
  renderApp("/apps/a1");
  await opened();
  expect(frame().getAttribute("src")).toBe("/api/apps/a1/proxy");
  expect(frame().hasAttribute("sandbox")).toBe(false);
  expect(screen.getByTitle("Back to Apps").getAttribute("href")).toBe("/apps");

  fireEvent.click(screen.getByRole("button", { name: /Via Agent Studio/ }));
  fireEvent.click(screen.getByRole("menuitemradio", { name: /Sandboxed/ }));
  expect(frame().getAttribute("src")).toBe("https://recon.example/start");
  expect(frame().getAttribute("sandbox")).toContain("allow-scripts");
  expect(screen.getByText("this visit")).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: /Sandboxed/ }));
  fireEvent.click(screen.getByRole("button", { name: "Save as setting" }));
  await waitFor(() => expect(screen.queryByText("this visit")).toBeNull());
  expect(api.sent).toEqual([{ method: "PUT", path: "/api/apps/a1", body: { permissions: expect.stringContaining("allow-scripts") } }]);
});

test("the bridge: what the app shares, and approvals it asks for — from its own frame only", async () => {
  fakeApi({ extra: viewerApi().handlers });
  renderApp("/apps/a1");
  await opened();
  const fromApp = frame().contentWindow!;
  const toApp = vi.spyOn(fromApp, "postMessage");

  // Another window (here: no source at all) is not listened to.
  send(createBridgeMessage("REQUEST_APPROVAL", { approvalId: "x1", action: "WIRE", summary: "Wire money", payload: {} }), null);
  send(createBridgeMessage("SEND_CONTEXT", { screen: "Invoices", selected: "INV-1" }), fromApp);
  send(createBridgeMessage("REQUEST_APPROVAL", { approvalId: "p1", action: "RELEASE_PAYMENT", summary: "Release $12,400", payload: { vendor: "Acme" } }), fromApp);

  const drawer = screen.getByRole("complementary", { name: "Ask an agent" });
  expect(drawer.textContent).toContain("Recon App is asking for an approval");
  expect(drawer.textContent).not.toContain("Wire money");
  fireEvent.click(within(drawer).getByRole("button", { name: /Approve/ }));
  expect(toApp).toHaveBeenCalledWith(expect.objectContaining({ action: "APPROVAL_RESPONSE", payload: { approvalId: "p1", decision: "approved" } }), "*");

  fireEvent.click(within(drawer).getByRole("tab", { name: /Shared by the app/ }));
  expect(drawer.textContent).toContain('"selected": "INV-1"');
  fireEvent.click(within(drawer).getByRole("tab", { name: /Log/ }));
  expect(within(drawer).getAllByText(/SEND_CONTEXT|REQUEST_APPROVAL|APPROVAL_RESPONSE/)).toHaveLength(3);
});

test("asking an agent starts a run and shows its answer", async () => {
  const api = viewerApi();
  fakeApi({ extra: api.handlers });
  renderApp("/apps/a1");
  fireEvent.click(await screen.findByRole("button", { name: /Ask an agent/ }));
  const drawer = screen.getByRole("complementary", { name: "Ask an agent" });
  fireEvent.change(within(drawer).getByRole("combobox", { name: "Agent" }), { target: { value: "g2" } });
  fireEvent.change(within(drawer).getByPlaceholderText("Ask Variance explainer…"), { target: { value: "Why is March off?" } });
  fireEvent.click(within(drawer).getByRole("button", { name: "Send" }));
  expect(await within(drawer).findByText("March is off by the late accruals.")).toBeTruthy();
  expect(within(drawer).getByRole("link", { name: /Open the run/ }).getAttribute("href")).toBe("/runs/r9");
  expect(api.sent.at(-1)).toMatchObject({ method: "POST", path: "/api/runs", body: { agentId: "g2" } });
  expect(api.sent.at(-1)!.body.input).toContain("Why is March off?\n\n---\nAsked from the app “Recon App” (https://recon.example/start).");
});

test("an app that was removed", async () => {
  fakeApi({ extra: viewerApi().handlers });
  renderApp("/apps/gone");
  expect(await screen.findByText("App not found")).toBeTruthy();
  expect(screen.getByRole("link", { name: "Back to Apps" }).getAttribute("href")).toBe("/apps");
});
