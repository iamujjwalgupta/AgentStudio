import { screen } from "@testing-library/react";
import { fakeApi, renderApp } from "@/test/renderApp";

const counts = (body: { approvals: number; shares: number; running: number }) => ({
  extra: { "GET /api/nav-counts": () => ({ body }) },
});

test("the rail shows what is waiting, and every page opens here", async () => {
  fakeApi(counts({ approvals: 3, shares: 1, running: 2 }));
  renderApp("/status");
  const approvals = (await screen.findByText("Approvals")).closest("a")!;
  expect(approvals.getAttribute("href")).toBe("/approvals");
  expect(await screen.findByText("3")).toBeTruthy();
  expect(approvals.getAttribute("title")).toBe("Approvals — 3 waiting for a decision");

  const shares = screen.getByText("Shares").closest("a")!;
  expect(shares.getAttribute("href")).toBe("/shares");
  expect(shares.querySelector(".nav-badge")?.textContent).toBe("1");
  expect(shares.getAttribute("title")).toBe("Shares — 1 shared with you");

  const runs = screen.getByText("Runs").closest("a")!;
  expect(runs.getAttribute("href")).toBe("/runs");
  expect(runs.getAttribute("title")).toBe("Runs — 2 running now");
  expect(runs.querySelector(".rl-live")?.getAttribute("aria-label")).toBe("2 running");

  // Members, for those who manage members, beside Shares as in the Next.js app.
  const workspace = screen.getByRole("group", { name: "Workspace" });
  expect([...workspace.querySelectorAll("a")].map((a) => a.getAttribute("href"))).toEqual(["/members", "/api-keys", "/security", "/runtime", "/timezone", "/notifications", "/identity", "/shares"]);
});

test("nothing waiting means no badges", async () => {
  fakeApi(counts({ approvals: 0, shares: 0, running: 0 }));
  renderApp("/status");
  const approvals = (await screen.findByText("Approvals")).closest("a")!;
  await screen.findByText("Connected");
  expect(approvals.querySelector(".nav-badge")).toBeNull();
  expect(screen.getByText("Runs").closest("a")!.querySelector(".rl-live")).toBeNull();
});

test("the badges stay out of the way if the counts cannot be loaded", async () => {
  fakeApi({ extra: { "GET /api/nav-counts": () => ({ status: 503, body: null }) } });
  renderApp("/status");
  expect(await screen.findByText("Approvals")).toBeTruthy();
  expect(await screen.findByText("Connected")).toBeTruthy();
  expect(document.querySelector(".nav-badge")).toBeNull();
});
