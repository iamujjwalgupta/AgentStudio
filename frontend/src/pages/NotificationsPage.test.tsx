import { fireEvent, screen, within } from "@testing-library/react";
import type { Notifications } from "@/api/notifications";
import { ANN, fakeApi, renderApp } from "@/test/renderApp";

const PAGE: Notifications = {
  events: [
    { id: "approval_waiting", label: "An action is waiting for approval", to: "The owner and approvers", channels: ["email", "slack"] },
    { id: "invitation", label: "Someone was invited to the workspace", to: "The person invited", channels: ["email"] },
  ],
  available: { email: true, slack: false },
  recent: [
    { id: "n-1", event: "approval_waiting", label: "An action is waiting for approval", channel: "email", recipient: "bo@acme.example",
      subject: "Month end is waiting for approval", status: "failed", detail: "The mail server refused the password.", at: new Date(Date.now() - 7_200_000).toISOString() },
    { id: "n-2", event: "invitation", label: "Someone was invited to the workspace", channel: "email", recipient: "cy@acme.example",
      subject: "Ann Lee invited you to Acme Finance", status: "sent", detail: "", at: new Date(Date.now() - 86_400_000).toISOString() },
  ],
};

function open(over: Partial<Notifications> = {}, answer?: { status: number; body: unknown }) {
  const sent: unknown[] = [];
  let page = { ...PAGE, ...over };
  fakeApi({
    extra: {
      "GET /api/workspace/notifications": () => ({ body: page }),
      "PUT /api/workspace/notifications": (init) => {
        const choice = JSON.parse(String(init?.body));
        sent.push(choice);
        if (answer) return answer;
        page = { ...page, events: page.events.map((e) => (e.id === choice.event ? { ...e, channels: choice.channels } : e)) };
        return { body: page };
      },
    },
  });
  renderApp("/notifications");
  return sent;
}
const box = (name: string) => screen.findByRole("checkbox", { name }) as Promise<HTMLInputElement>;

test("chooses how each message is sent, one at a time", async () => {
  const sent = open();
  const slack = await box("Someone was invited to the workspace: Slack");
  expect(slack.checked).toBe(false);
  expect(screen.getByRole("link", { name: "Notifications" }).getAttribute("href")).toBe("/notifications");

  fireEvent.click(slack);
  expect((await screen.findByRole("status")).textContent).toContain("Someone was invited to the workspace: sent by Email and Slack.");
  expect((await box("Someone was invited to the workspace: Slack")).checked).toBe(true);
  fireEvent.click(await box("An action is waiting for approval: Email"));
  await screen.findByText("An action is waiting for approval: sent by Slack.");
  fireEvent.click(await box("An action is waiting for approval: Slack"));
  await screen.findByText("An action is waiting for approval: not sent.");
  expect(sent).toEqual([
    { event: "invitation", channels: ["email", "slack"] },
    { event: "approval_waiting", channels: ["slack"] },
    { event: "approval_waiting", channels: [] },
  ]);
});

test("says why a message did not arrive, and which connection is missing", async () => {
  open();
  const recent = await screen.findByRole("region", { name: "Recent messages" });
  expect(within(recent).getAllByRole("listitem")).toHaveLength(2);
  expect(recent.textContent).toContain("FailedMonth end is waiting for approvalEmail to bo@acme.example. The mail server refused the password.2 h ago");
  expect(screen.getByText(/Nothing goes by Slack until the workspace has a Slack connection/)).toBeTruthy();
  expect(screen.queryByText(/Nothing goes by Email/)).toBeNull();

  fireEvent.click(within(recent).getByRole("checkbox", { name: "Only those that did not arrive" }));
  expect(within(recent).getAllByRole("listitem")).toHaveLength(1);
});

test("a refused change is said, and the choice stays as it was", async () => {
  open({ recent: [] }, { status: 500, body: { detail: "The change could not be saved." } });
  expect((await screen.findByRole("region", { name: "Recent messages" })).textContent).toContain("None yet.");
  fireEvent.click(await box("Someone was invited to the workspace: Email"));
  expect((await screen.findByRole("alert")).textContent).toContain("The change could not be saved.");
  expect((await box("Someone was invited to the workspace: Email")).checked).toBe(true);
});

test("is for the owner and admins only", async () => {
  fakeApi({ me: { ...ANN, role: "builder", is_owner: false, can_manage_members: false } });
  renderApp("/notifications");
  expect(await screen.findByText("Only the workspace owner and admins can see or change notifications.")).toBeTruthy();
  expect(screen.queryByRole("link", { name: "Notifications" })).toBeNull();
});
