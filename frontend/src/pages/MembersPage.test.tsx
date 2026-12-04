/**
 * @vitest-environment-options {"url": "http://localhost:5190/"}
 * At the new app's address (5190), where its links and examples must point; jsdom's
 * default address (3000) was the Next.js app's.
 */
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import type { Invitation, Me, Member, MembersList } from "@/api/client";
import { ANN, fakeApi, renderApp } from "@/test/renderApp";

const DAY = 864e5;
const iso = (msFromNow: number) => new Date(Date.now() + msFromNow).toISOString();

const MEMBERS: Member[] = [
  { id: "u-1", email: "ann@example.test", name: "Ann Lee", role: "admin", created_at: iso(-90 * DAY), is_owner: true },
  { id: "u-2", email: "ada@example.test", name: "Ada King", role: "admin", created_at: iso(-30 * DAY), is_owner: false },
  { id: "u-3", email: "bob@example.test", name: "Bob Ray", role: "builder", created_at: iso(-3 * DAY), is_owner: false },
];
const INVITES: Invitation[] = [
  { id: "i-1", email: "new@example.test", role: "approver", status: "pending", invited_by_name: "Ann Lee",
    created_at: iso(-DAY), expires_at: iso(13 * DAY - 60_000), expired: false },
  { id: "i-2", email: "late@example.test", role: "builder", status: "pending", invited_by_name: "Ada King",
    created_at: iso(-20 * DAY), expires_at: iso(-6 * DAY), expired: true },
];

/** The members endpoints, keeping state so changes show when the list is read again. */
function membersApi(opts: { viewer?: MembersList["viewer"]; canManage?: boolean; members?: Member[]; invites?: Invitation[] } = {}) {
  let members = [...(opts.members ?? MEMBERS)];
  let invites = [...(opts.invites ?? INVITES)];
  const canManage = opts.canManage ?? true;
  const sent: { method: string; path: string; body: unknown }[] = [];
  const log = (method: string, url: URL, init?: RequestInit) =>
    sent.push({ method, path: url.pathname, body: init?.body ? JSON.parse(String(init.body)) : null });
  return {
    sent,
    handlers: {
      "GET /api/members": () => ({
        body: {
          members,
          invitations: canManage ? invites : [],
          canManageMembers: canManage,
          viewer: opts.viewer ?? { id: "u-1", isOwner: true, role: "admin" },
          inviteDays: 14,
        } satisfies MembersList,
      }),
      "POST /api/members": (init: RequestInit | undefined, url: URL) => {
        log("POST", url, init);
        const { email } = JSON.parse(String(init?.body));
        if (email === "bob@example.test") return { status: 409, body: { detail: "Bob Ray is already in this workspace." } };
        return { body: { invitation: { id: "i-9", email, role: "builder", expires_at: iso(14 * DAY) }, link: "/login?invite=tok123", hasAccount: false } };
      },
      "PATCH /api/members/u-3": (init: RequestInit | undefined, url: URL) => {
        log("PATCH", url, init);
        const { role } = JSON.parse(String(init?.body));
        members = members.map((m) => (m.id === "u-3" ? { ...m, role } : m));
        return { body: { ok: true, role } };
      },
      "DELETE /api/members/u-3": (init: RequestInit | undefined, url: URL) => {
        log("DELETE", url, init);
        members = members.filter((m) => m.id !== "u-3");
        return { body: { ok: true } };
      },
      "DELETE /api/members/u-2": () => ({ status: 403, body: { detail: "Only the workspace owner can remove members." } }),
      "DELETE /api/invitations/i-1": (init: RequestInit | undefined, url: URL) => {
        log("DELETE", url, init);
        invites = invites.filter((i) => i.id !== "i-1");
        return { body: { ok: true } };
      },
    },
  };
}

const table = () => screen.getByRole("table", { name: "Members" });
const rowOf = (text: string) => within(table()).getByText(text).closest("[role=row]") as HTMLElement;

test("the owner sees everyone, the roles and the invitations, with what each role may do", async () => {
  fakeApi({ extra: membersApi().handlers });
  renderApp("/members");
  await screen.findByText("Ada King");

  const table = screen.getByRole("table", { name: "Members" });
  const names = within(table).getAllByRole("row").slice(1).map((r) => r.querySelector(".al-name")!.textContent);
  expect(names).toEqual(["Ann LeeYou", "Ada King", "Bob Ray"]);
  expect(rowOf("Ann Lee").textContent).toContain("Owner");
  expect((screen.getByLabelText("Role of Bob Ray") as HTMLSelectElement).value).toBe("builder");

  const stats = screen.getByRole("group", { name: "Members summary" });
  expect(stats.textContent).toContain("3Members");
  expect(stats.textContent).toContain("1Admins"); // the owner is counted as the owner, not as an admin
  expect(stats.textContent).toContain("0Approvers · nobody but the owner can decide approvals");
  expect(stats.textContent).toContain("1Invitations waiting");

  const invites = screen.getByRole("table", { name: "Invitations waiting" });
  expect(within(invites).getByText("new@example.test").closest("[role=row]")!.textContent).toContain("Expires in 13 days");
  const late = within(invites).getByText("late@example.test").closest("[role=row]") as HTMLElement;
  expect(late.textContent).toContain("Expired");
  expect(within(late).getByRole("button", { name: "Remove" })).toBeTruthy();
  expect(screen.getByText("Change roles and remove members")).toBeTruthy();
});

test("search and the role filters narrow the list", async () => {
  fakeApi({ extra: membersApi().handlers });
  renderApp("/members");
  await screen.findByText("Ada King");
  fireEvent.click(screen.getByRole("button", { name: "Builder" }));
  expect(screen.queryByText("Ada King")).toBeNull();
  expect(screen.getByText("Bob Ray")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Owner" }));
  expect(within(table()).getByText("Ann Lee")).toBeTruthy();
  expect(screen.queryByText("Bob Ray")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Everyone" }));
  fireEvent.change(screen.getByLabelText("Search members"), { target: { value: "ADA@" } });
  expect(screen.getByText("Ada King")).toBeTruthy();
  expect(screen.queryByText("Bob Ray")).toBeNull();
  fireEvent.change(screen.getByLabelText("Search members"), { target: { value: "nobody" } });
  expect(screen.getByText("Nobody matches")).toBeTruthy();
});

test("the owner changes a role and removes someone", async () => {
  const api = membersApi();
  fakeApi({ extra: api.handlers });
  renderApp("/members");
  await screen.findByText("Bob Ray");

  fireEvent.change(screen.getByLabelText("Role of Bob Ray"), { target: { value: "approver" } });
  expect(await screen.findByText("Bob Ray is now an approver.")).toBeTruthy();
  expect(api.sent.at(-1)).toEqual({ method: "PATCH", path: "/api/members/u-3", body: { role: "approver" } });
  await waitFor(() => expect((screen.getByLabelText("Role of Bob Ray") as HTMLSelectElement).value).toBe("approver"));

  fireEvent.click(screen.getByRole("button", { name: "More for Bob Ray" }));
  fireEvent.click(screen.getByRole("menuitem", { name: /Remove from workspace/ }));
  const dialog = screen.getByRole("dialog", { name: "Remove Bob Ray?" });
  fireEvent.click(within(dialog).getByRole("button", { name: "Remove" }));
  expect(await screen.findByText("Removed Bob Ray from the workspace.")).toBeTruthy();
  await waitFor(() => expect(screen.queryByText("Bob Ray")).toBeNull());
  expect(api.sent.at(-1)).toMatchObject({ method: "DELETE", path: "/api/members/u-3" });
});

test("a refusal shows in the dialog and nothing changes", async () => {
  fakeApi({ extra: membersApi().handlers });
  renderApp("/members");
  await screen.findByText("Ada King");
  fireEvent.click(screen.getByRole("button", { name: "More for Ada King" }));
  fireEvent.click(screen.getByRole("menuitem", { name: /Remove from workspace/ }));
  const dialog = screen.getByRole("dialog", { name: "Remove Ada King?" });
  fireEvent.click(within(dialog).getByRole("button", { name: "Remove" }));
  expect((await within(dialog).findByRole("alert")).textContent).toBe("Only the workspace owner can remove members.");
  expect(screen.getByText("Ada King")).toBeTruthy();
});

test("inviting someone gives a link to this app's sign-in page, where they join", async () => {
  const api = membersApi();
  fakeApi({ extra: api.handlers });
  renderApp("/members");
  fireEvent.click(await screen.findByRole("button", { name: "+ Invite people" }));
  const dialog = screen.getByRole("dialog");
  fireEvent.change(within(dialog).getByPlaceholderText("colleague@company.com"), { target: { value: "bob@example.test" } });
  fireEvent.click(within(dialog).getByRole("button", { name: "Create invitation" }));
  expect((await within(dialog).findByRole("alert")).textContent).toBe("Bob Ray is already in this workspace.");

  fireEvent.change(within(dialog).getByPlaceholderText("colleague@company.com"), { target: { value: " New.One@Example.test " } });
  fireEvent.click(within(dialog).getByRole("radio", { name: /Admin/ }));
  fireEvent.click(within(dialog).getByRole("button", { name: "Create invitation" }));
  expect(await within(dialog).findByText("Invitation created for new.one@example.test")).toBeTruthy();
  expect(within(dialog).getByText("http://localhost:5190/login?invite=tok123")).toBeTruthy();
  expect(api.sent.at(-1)).toEqual({ method: "POST", path: "/api/members", body: { email: "New.One@Example.test", role: "admin" } });
});

test("withdrawing an invitation", async () => {
  const api = membersApi();
  fakeApi({ extra: api.handlers });
  renderApp("/members");
  const row = (await screen.findByText("new@example.test")).closest("[role=row]") as HTMLElement;
  fireEvent.click(within(row).getByRole("button", { name: "Withdraw" }));
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Withdraw" }));
  expect(await screen.findByText("Withdrew the invitation to new@example.test.")).toBeTruthy();
  await waitFor(() => expect(screen.queryByText("new@example.test")).toBeNull());
  expect(api.sent.at(-1)).toMatchObject({ method: "DELETE", path: "/api/invitations/i-1" });
});

test("an admin invites but cannot change roles; a builder sees no invitations", async () => {
  fakeApi({ extra: membersApi({ viewer: { id: "u-2", isOwner: false, role: "admin" } }).handlers });
  renderApp("/members");
  await screen.findByText("Bob Ray");
  expect(screen.queryByLabelText("Role of Bob Ray")).toBeNull();
  expect(screen.queryByRole("button", { name: "More for Bob Ray" })).toBeNull();
  expect(screen.getByText("Only the workspace owner can change roles or remove people.")).toBeTruthy();
  expect(screen.getByRole("button", { name: "+ Invite people" })).toBeTruthy();
});

test("a builder sees who is here, and nothing to manage", async () => {
  const bob: Me = { ...ANN, id: "u-3", is_owner: false, role: "builder", permissions: [], can_manage_members: false, can_publish: false };
  fakeApi({ me: bob, extra: membersApi({ viewer: { id: "u-3", isOwner: false, role: "builder" }, canManage: false }).handlers });
  renderApp("/members");
  await screen.findByText("Bob Ray");
  expect(screen.queryByRole("button", { name: "+ Invite people" })).toBeNull();
  expect(screen.queryByRole("region", { name: "Invitations" })).toBeNull();
  expect(screen.queryByText("Invitations waiting")).toBeNull();
  // Not in the rail either, as in the Next.js app.
  expect(screen.queryByRole("link", { name: "Members" })).toBeNull();
});
