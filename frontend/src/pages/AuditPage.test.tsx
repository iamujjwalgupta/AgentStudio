/**
 * @vitest-environment-options {"url": "http://localhost:5190/"}
 * At the new app's address, so a link that should open the current app (3000)
 * cannot pass by accident.
 */
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import type { AuditEvent, AuditPage as Page, AuditSummary } from "@/api/client";
import { fakeApi, renderApp } from "@/test/renderApp";

const ev = (over: Partial<AuditEvent>): AuditEvent => ({
  id: "1",
  at: "2026-11-20T10:00:00.000Z",
  actor_id: "u-1",
  actor_name: "Ann Lee",
  action: "Published agent",
  entity: "agent",
  entity_id: "a-1",
  detail: {},
  target: "Invoice matcher",
  href: "/agents/a-1",
  destructive: false,
  security: false,
  ...over,
});

const EVENTS: AuditEvent[] = [
  ev({ id: "9", at: "2026-11-20T15:30:00.000Z", action: "Published agent", detail: { version: 3 } }),
  // Three autosaves of one draft, back to back: one row.
  ev({ id: "8", at: "2026-11-20T15:10:00.000Z", action: "Saved draft" }),
  ev({ id: "7", at: "2026-11-20T15:05:00.000Z", action: "Saved draft" }),
  ev({ id: "6", at: "2026-11-20T14:55:00.000Z", action: "Saved draft" }),
  ev({ id: "5", at: "2026-11-20T12:00:00.000Z", action: "Changed a member's role", entity: "user", entity_id: "u-2",
       target: "bob@x.io", href: "/members", security: true, detail: { member: "bob@x.io", role: "approver" } }),
  ev({ id: "4", at: "2026-11-19T09:00:00.000Z", action: "Deleted agent", entity_id: "a-gone", target: "Old bot", href: null,
       destructive: true }),
  ev({ id: "3", at: "2026-11-19T08:00:00.000Z", action: "Refused a sign-in", entity: "user", entity_id: null, target: "x@y.zz",
       href: null, security: true, actor_id: null, actor_name: "system" }),
];
const SUMMARY: AuditSummary = {
  total: 7, people: 1, publishes: 1, destructive: 1, security: 2, failedChecks: 1,
  categories: { agents: 5, runs: 0, skills: 0, connections: 0, access: 2, workspace: 0, apps: 0 },
  actors: [{ key: "u-1", name: "Ann Lee", count: 6, system: false }, { key: "name:system", name: "system", count: 1, system: true }],
};
const OLDER = [ev({ id: "2", at: "2026-11-10T08:00:00.000Z", action: "Created agent" })];

function auditApi(events = EVENTS, summary = SUMMARY) {
  const asked: URLSearchParams[] = [];
  return {
    asked,
    handlers: {
      "GET /api/audit": (_init: RequestInit | undefined, url: URL) => {
        const sp = url.searchParams;
        asked.push(sp);
        if (sp.get("entityId")) {
          // Everything about that agent, as the API answers: the open rows included.
          const about = [...EVENTS, ...OLDER].filter((e) => e.entity_id === sp.get("entityId"));
          const history: Page = { events: about, nextCursor: null, summary: null, timezone: "UTC" };
          return { body: history };
        }
        if (sp.get("cursor")) return { body: { events: OLDER, nextCursor: null, summary: null, timezone: "UTC" } satisfies Page };
        return { body: { events, nextCursor: events.length ? "2026-11-19T08:00:00.000000Z|3" : null, summary, timezone: "UTC" } satisfies Page };
      },
    },
  };
}

const rowOf = (title: string) => screen.getAllByText(title, { selector: ".au-line b" })[0]!.closest(".au-row") as HTMLElement;

test("events are grouped by day, autosaves fold into one row, and each says who, what and about what", async () => {
  fakeApi({ extra: auditApi().handlers });
  renderApp("/audit");
  await screen.findByText("Published agent");

  const days = screen.getAllByRole("region").filter((r) => r.classList.contains("au-day"));
  expect(days.map((d) => d.querySelector(".au-day-head")!.textContent)).toEqual([
    "Friday, 20 November 20265 events",
    "Thursday, 19 November 20262 events",
  ]);
  const saves = rowOf("Saved draft");
  expect(saves.querySelector(".au-time")!.textContent).toBe("14:55–15:10");
  expect(saves.textContent).toContain("×3");

  const published = rowOf("Published agent");
  expect(published.textContent).toContain("Ann Lee·Agent·version 3");
  // An agent opens in the current app; members are here.
  expect(within(published).getByText("Invoice matcher").getAttribute("href")).toBe("http://localhost:3000/agents/a-1");
  expect(within(rowOf("Changed a member's role")).getByText("bob@x.io").getAttribute("href")).toBe("/members");
  expect(rowOf("Changed a member's role").textContent).toContain("Access");

  const deleted = rowOf("Deleted agent");
  expect(deleted.classList.contains("destructive")).toBe(true);
  expect(within(deleted).getByText("Old bot").getAttribute("title")).toBe("No longer in the workspace");
  const refused = rowOf("Refused a sign-in");
  expect(refused.textContent).toContain("Failed check");
  expect(refused.querySelector(".au-avatar")!.textContent).toBe("⚙");

  const stats = screen.getByRole("group", { name: "The period at a glance" });
  expect(stats.textContent).toContain("7Events, last 30 days");
  expect(stats.textContent).toContain("Access & security · 1 failed");
  expect(screen.getByText(/Showing 7 events · times in UTC/)).toBeTruthy();
});

test("filters go into the address and to the API; the CSV follows them", async () => {
  const api = auditApi();
  fakeApi({ extra: api.handlers });
  const { location } = renderApp("/audit?category=access&days=7");
  await screen.findByText("Published agent");
  expect([api.asked[0]!.get("category"), api.asked[0]!.get("days"), api.asked[0]!.get("summary")]).toEqual(["access", "7", "1"]);
  expect(location()).toBe("/audit");

  fireEvent.click(screen.getByRole("button", { name: /Deletions & removals/ }));
  await waitFor(() => expect(api.asked.at(-1)!.get("flag")).toBe("destructive"));
  fireEvent.change(screen.getByLabelText("Person"), { target: { value: "name:system" } });
  await waitFor(() => expect(api.asked.at(-1)!.get("actor")).toBe("name:system"));
  fireEvent.change(screen.getByLabelText("Search the audit trail"), { target: { value: "  matcher " } });
  await waitFor(() => expect(api.asked.at(-1)!.get("q")).toBe("matcher"));
  expect(screen.getByRole("link", { name: /Export filtered CSV/ }).getAttribute("href")).toBe(
    "/api/audit?q=matcher&category=access&actor=name%3Asystem&flag=destructive&days=7&format=csv",
  );

  fireEvent.click(screen.getAllByRole("button", { name: "Clear filters" })[0]!);
  await waitFor(() => expect(api.asked.at(-1)!.get("flag")).toBe(null));
  expect(api.asked.at(-1)!.toString()).toBe("days=7&summary=1");
  expect((screen.getByLabelText("Search the audit trail") as HTMLInputElement).value).toBe("");
  expect(screen.getByRole("link", { name: /Export CSV/ }).getAttribute("href")).toBe("/api/audit?days=7&format=csv");
});

test("older events load after the last one shown", async () => {
  const api = auditApi();
  fakeApi({ extra: api.handlers });
  renderApp("/audit");
  fireEvent.click(await screen.findByRole("button", { name: "Load older events" }));
  expect(await screen.findByText("Created agent")).toBeTruthy();
  const more = api.asked.at(-1)!;
  expect([more.get("cursor"), more.get("summary")]).toEqual(["2026-11-19T08:00:00.000000Z|3", null]);
  expect(screen.getByText(/Showing 8 events/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Load older events" })).toBeNull();
});

test("an event opens with its details, each save, and what else happened to the same thing", async () => {
  const api = auditApi();
  fakeApi({ extra: api.handlers });
  renderApp("/audit");
  fireEvent.click(await screen.findByText("Saved draft"));
  const drawer = screen.getByRole("dialog");
  expect(drawer.textContent).toContain("Agent · 3 saves");
  expect(within(drawer).getByText("Each save · 3")).toBeTruthy();
  expect(within(drawer).getByRole("link", { name: /Open agent/ }).getAttribute("href")).toBe("http://localhost:3000/agents/a-1");
  // The history leaves out the rows already open.
  await waitFor(() => expect(drawer.querySelector(".au-history")).toBeTruthy());
  expect([...drawer.querySelectorAll(".au-history b")].map((b) => b.textContent)).toEqual(["Published agent", "Created agent"]);
  const asked = api.asked.find((a) => a.get("entityId"))!;
  expect(asked.toString()).toBe("days=0&limit=120&entity=agent&entityId=a-1");

  fireEvent.keyDown(window, { key: "Escape" });
  expect(screen.queryByRole("dialog")).toBeNull();

  fireEvent.click(screen.getByText("Changed a member's role"));
  const d2 = screen.getByRole("dialog");
  const detail = (label: string) => within(d2).getByText(label, { selector: "dt" }).nextElementSibling!.textContent;
  expect(detail("Role")).toBe("approver");
  expect(detail("Member")).toBe("bob@x.io");
  fireEvent.click(within(d2).getByRole("button", { name: "Show everything by this person" }));
  expect(screen.queryByRole("dialog")).toBeNull();
  await waitFor(() => expect(api.asked.at(-1)!.get("actor")).toBe("u-1"));
});

test("an event about nothing that still exists says so, and has no history to fetch", async () => {
  const api = auditApi();
  fakeApi({ extra: api.handlers });
  renderApp("/audit");
  fireEvent.click(await screen.findByText("Refused a sign-in"));
  const drawer = screen.getByRole("dialog");
  expect(drawer.textContent).toContain("system · system");
  expect(within(drawer).getByText("No other events.")).toBeTruthy();
  expect(api.asked.some((a) => a.get("entityId"))).toBe(false);
  fireEvent.keyDown(window, { key: "Escape" });
  fireEvent.click(screen.getByText("Deleted agent"));
  expect(within(screen.getByRole("dialog")).getByText("No longer in the workspace.")).toBeTruthy();
});

test("nothing in the period, or nothing matching", async () => {
  const empty: AuditSummary = { ...SUMMARY, total: 0, categories: { ...SUMMARY.categories, agents: 0, access: 0 } };
  fakeApi({ extra: auditApi([], empty).handlers });
  renderApp("/audit");
  expect(await screen.findByText("No events in this period")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: /Access & security/ }));
  expect(await screen.findByText("Nothing matches these filters")).toBeTruthy();
});

test("the rail has the audit trail for everyone", async () => {
  fakeApi({ extra: auditApi().handlers });
  renderApp("/audit");
  const group = await screen.findByRole("group", { name: "Oversee" });
  expect(within(group).getByRole("link", { name: "Audit trail" }).getAttribute("href")).toBe("/audit");
});
