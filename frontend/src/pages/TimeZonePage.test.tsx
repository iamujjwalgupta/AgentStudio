import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import type { Me } from "@/api/client";
import { ANN, fakeApi, renderApp } from "@/test/renderApp";

const ZONES = ["UTC", "America/New_York", "Asia/Kolkata", "Europe/London"];
const RUN = { id: "a-1", name: "Daily report", schedule: "Every day at 09:00", before: "2027-01-05T03:30:00Z", after: "2027-01-05T14:00:00Z" };

/** Keeps the zone it is given, as the server does. */
function zoneApi(start = "Asia/Kolkata", agents = [RUN]) {
  let me: Me = { ...ANN, timezone: start };
  const sent: unknown[] = [];
  const asked: string[] = [];
  return {
    sent,
    asked,
    handlers: {
      "GET /api/me": () => ({ body: me }),
      "GET /api/workspace/timezone": (_: unknown, url: URL) => {
        asked.push(url.searchParams.get("mine") ?? "");
        return { body: { timezone: me.timezone, zones: ZONES, mine: "America/New_York" } };
      },
      "GET /api/workspace/timezone/preview": (_: unknown, url: URL) => ({ body: { timezone: url.searchParams.get("to"), agents } }),
      "PUT /api/workspace/timezone": (init: RequestInit | undefined) => {
        const body = JSON.parse(String(init?.body));
        sent.push(body);
        me = { ...me, timezone: body.timezone };
        return { body: { timezone: body.timezone, agents } };
      },
    },
  };
}

test("an admin sees what a new zone would move before choosing it", async () => {
  const api = zoneApi();
  fakeApi({ extra: api.handlers });
  renderApp("/timezone");
  expect(await screen.findByRole("heading", { name: "Asia/Kolkata (UTC+05:30)" })).toBeTruthy();
  expect(api.asked).toEqual(["America/New_York"]);
  const select = screen.getByLabelText("Time zone") as HTMLSelectElement;
  expect(select.value).toBe("Asia/Kolkata");
  expect(screen.queryByRole("button", { name: /Change to/ })).toBeNull();

  fireEvent.click(screen.getByRole("button", { name: "Use this browser's: America/New York" }));
  expect(select.value).toBe("America/New_York");
  const row = (await screen.findByRole("link", { name: "Daily report" })).closest("tr")!;
  // 09:00 by the old clock, 09:00 by the new one, which is later.
  expect(within(row).getByText(/05 Jan, 09:00 UTC\+05:30/)).toBeTruthy();
  expect(within(row).getByText(/05 Jan, 09:00 UTC-05:00/)).toBeTruthy();
  expect(within(row).getByText("10 h 30 min later")).toBeTruthy();
  expect(api.sent).toEqual([]);

  fireEvent.click(screen.getByRole("button", { name: "Change to America/New York" }));
  expect(await screen.findByText(/^Times are now in America\/New York \(UTC-0[45]:00\)\. 1 scheduled agent runs by its clock\.$/)).toBeTruthy();
  expect(api.sent).toEqual([{ timezone: "America/New_York" }]);
  // The label in the menu follows.
  await waitFor(() => expect(screen.getByRole("link", { name: /^Times in America\/New York/ })).toBeTruthy());
});

test("choosing the zone it already has, or cancelling, changes nothing", async () => {
  const api = zoneApi("Asia/Kolkata", []);
  fakeApi({ extra: api.handlers });
  renderApp("/timezone");
  const select = (await screen.findByLabelText("Time zone")) as HTMLSelectElement;
  fireEvent.change(select, { target: { value: "Europe/London" } });
  expect(await screen.findByText("No agent has a scheduled run ahead, so no run moves.")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(select.value).toBe("Asia/Kolkata");
  fireEvent.change(select, { target: { value: "Asia/Kolkata" } });
  expect(screen.queryByRole("button", { name: /Change to/ })).toBeNull();
  expect(api.sent).toEqual([]);
});

test("a refusal is said, and the choice stays", async () => {
  const api = zoneApi("UTC", []);
  fakeApi({ extra: { ...api.handlers, "PUT /api/workspace/timezone": () => ({ status: 400, body: { detail: "Choose one from the list." } }) } });
  renderApp("/timezone");
  fireEvent.change(await screen.findByLabelText("Time zone"), { target: { value: "Europe/London" } });
  await screen.findByText("No agent has a scheduled run ahead, so no run moves.");
  fireEvent.click(screen.getByRole("button", { name: "Change to Europe/London" }));
  await waitFor(() => expect(screen.getByText("Choose one from the list.")).toBeTruthy());
  expect((screen.getByLabelText("Time zone") as HTMLSelectElement).value).toBe("Europe/London");
});

test("anyone else is told the zone, and cannot change it", async () => {
  fakeApi({ me: { ...ANN, role: "builder", is_owner: false, can_manage_members: false, permissions: [] } });
  renderApp("/timezone");
  expect(await screen.findByText(/Times are in Asia\/Kolkata \(UTC\+05:30\)\. Only the workspace owner and admins can change it\./)).toBeTruthy();
  expect(screen.getByText("Times in Asia/Kolkata (UTC+05:30)")).toBeTruthy();
  expect(screen.queryByRole("link", { name: "Time zone" })).toBeNull();
});
