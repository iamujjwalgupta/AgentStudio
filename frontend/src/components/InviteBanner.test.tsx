import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import type { MyInvitation } from "@/api/client";
import { fakeApi, renderApp } from "@/test/renderApp";

const INVITE: MyInvitation = {
  id: "i-1",
  role: "approver",
  created_at: new Date().toISOString(),
  expires_at: new Date(Date.now() + 864e6).toISOString(),
  invited_by_name: "Zed Ford",
  org_name: "Zed Co",
};

function invitesApi() {
  let waiting = [INVITE, { ...INVITE, id: "i-2", org_name: "Other Ltd", role: "builder" }];
  const decided: unknown[] = [];
  return {
    decided,
    handlers: {
      "GET /api/invitations": () => ({ body: { invitations: waiting } }),
      "POST /api/invitations": (init: RequestInit | undefined) => {
        const body = JSON.parse(String(init?.body));
        decided.push(body);
        waiting = waiting.filter((i) => i.id !== body.id);
        return { body: body.action === "accept" ? { ok: true, status: "accepted", orgName: "Zed Co" } : { ok: true, status: "declined" } };
      },
    },
  };
}

test("invitations for you show on every page, and can be declined or accepted", async () => {
  const api = invitesApi();
  const { calls } = fakeApi({ extra: api.handlers });
  renderApp("/status");
  const bar = await screen.findByRole("region", { name: "Invitations for you" });
  expect(bar.textContent).toContain("Zed Ford invited you to Zed Co as approver.");
  expect(bar.textContent).toContain("invited you to Other Ltd as builder.");

  const other = within(bar).getByText("Other Ltd").closest(".invite-row") as HTMLElement;
  fireEvent.click(within(other).getByRole("button", { name: "Decline" }));
  await waitFor(() => expect(screen.queryByText("Other Ltd")).toBeNull());

  const meBefore = calls.filter((c) => c === "GET /api/me").length;
  fireEvent.click(screen.getByRole("button", { name: "Join workspace" }));
  await waitFor(() => expect(screen.queryByRole("region", { name: "Invitations for you" })).toBeNull());
  expect(api.decided).toEqual([{ id: "i-2", action: "decline" }, { id: "i-1", action: "accept" }]);
  // Joining switches workspace, so who you are and where is read again.
  await waitFor(() => expect(calls.filter((c) => c === "GET /api/me").length).toBeGreaterThan(meBefore));
});

test("no invitations, or none that can be loaded, means no banner", async () => {
  fakeApi({ extra: { "GET /api/invitations": () => ({ status: 500, body: null }) } });
  renderApp("/status");
  expect(await screen.findByText("Connected")).toBeTruthy();
  expect(screen.queryByRole("region", { name: "Invitations for you" })).toBeNull();
});
