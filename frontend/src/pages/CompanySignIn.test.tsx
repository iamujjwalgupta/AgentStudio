/**
 * @vitest-environment-options {"url": "http://localhost:5190/"}
 */
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, vi } from "vitest";
import type { IdentitySettings, SupportRequest, WorkspaceIdentity } from "@/api/identity";
import { goTo } from "@/lib/goTo";
import { ANN, fakeApi, renderApp } from "@/test/renderApp";

vi.mock("@/lib/goTo", () => ({ goTo: vi.fn() }));
beforeEach(() => vi.mocked(goTo).mockClear());

const START = "http://localhost:5190/api/auth/sso/start";
const signIn = { "POST /api/auth": () => ({ body: { ok: true } }) };

// ---- the sign-in page ----------------------------------------------------------------

test("someone signs in with their company, and comes back to where they were going", async () => {
  fakeApi({ me: null });
  renderApp("/runs?status=failed");
  fireEvent.click(await screen.findByRole("button", { name: "Sign in with your company" }));
  expect(screen.queryByLabelText("Password")).toBeNull();
  fireEvent.change(screen.getByLabelText(/^Company sign-in name/), { target: { value: " Acme-Finance " } });
  fireEvent.click(screen.getByRole("button", { name: "Continue" }));
  expect(goTo).toHaveBeenCalledWith(`${START}?name=acme-finance&next=${encodeURIComponent("/runs?status=failed")}`);
});

test("a company's own link opens with its name filled in, and a refusal is said in words", async () => {
  fakeApi({ me: null });
  renderApp("/login?sso=acme&sso_error=not_invited");
  expect((await screen.findByRole("alert")).textContent).toMatch(/not in this workspace yet/);
  expect((screen.getByLabelText(/^Company sign-in name/) as HTMLInputElement).value).toBe("acme");
  // A code nobody wrote words for still says something, and shows nothing of the address.
  document.body.innerHTML = "";
  renderApp("/login?sso_error=%3Cb%3Ehi");
  expect((await screen.findByRole("alert")).textContent).toMatch(/not signed in/);
});

test("an account that already exists is proved with its password, then connected", async () => {
  fakeApi({ me: null, extra: signIn });
  renderApp("/login?sso=acme&sso_error=link");
  expect((await screen.findByText(/Sign in with its password once/)).getAttribute("role")).toBe("alert");
  fireEvent.change(screen.getByLabelText(/^Work email/), { target: { value: "ann@example.test" } });
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: "right-password" } });
  fireEvent.click(screen.getByRole("button", { name: /^Sign in$/ }));
  await waitFor(() => expect(vi.mocked(goTo).mock.calls[0]?.[0]).toMatch(/sso\/start\?name=acme/), { timeout: 3000 });
});

test("where accounts need an invitation, signing up is not offered", async () => {
  fakeApi({ me: null, extra: { "GET /api/auth/options": () => ({ body: { signUps: "invited", signUpDomains: [] } }) } });
  renderApp("/login");
  expect(await screen.findByText("New here? Ask a workspace admin for an invitation.")).toBeTruthy();
  expect(screen.queryByRole("tab", { name: "Sign up" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Sign up" })).toBeNull();
});

test("where accounts are for some domains, signing up says which", async () => {
  fakeApi({ me: null, extra: { "GET /api/auth/options": () => ({ body: { signUps: "domains", signUpDomains: ["acme.test"] } }) } });
  renderApp("/login");
  fireEvent.click(await screen.findByRole("tab", { name: "Sign up" }));
  expect(await screen.findByText(/addresses at acme.test/)).toBeTruthy();
});

// ---- a workspace that cannot be opened -----------------------------------------------

const refusal = (body: object) => ({ "GET /api/me": () => ({ status: 403, body }) });

test("a suspended workspace says so and why, and offers signing out", async () => {
  const api = fakeApi({
    extra: refusal({ detail: "This workspace is suspended. Reason: Unpaid.", code: "suspended", workspace: "Acme", sso: null }),
  });
  const app = renderApp("/agents");
  expect(await screen.findByRole("heading", { name: "This workspace is suspended" })).toBeTruthy();
  expect(screen.getByText(/Reason: Unpaid/)).toBeTruthy();
  expect(screen.queryByRole("link", { name: "Platform administration" })).toBeNull();
  expect(api.calls.filter((c) => c === "GET /api/me")).toHaveLength(1);
  fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
  await waitFor(() => expect(api.calls).toContain("POST /api/auth/logout"));
  await waitFor(() => expect(app.location()).toBe("/login"));
});

test("a workspace that asks for its own sign-in sends the person there", async () => {
  fakeApi({ extra: refusal({ detail: "Acme asks its people to use its own sign-in.", code: "sso", workspace: "Acme", sso: "acme" }) });
  renderApp("/usage");
  fireEvent.click(await screen.findByRole("button", { name: /Continue to Acme/ }));
  expect(goTo).toHaveBeenCalledWith(`${START}?name=acme&next=%2Fusage`);
});

test("the workspace menu shows which ones are closed, and opens one through its own sign-in", async () => {
  const [mine] = ANN.memberships;
  const api = fakeApi({
    me: {
      ...ANN,
      memberships: [
        mine!,
        { org_id: "o-2", org_name: "Beta", role: "builder", is_owner: false, blocked: "suspended" },
        { org_id: "o-3", org_name: "Gamma", role: "builder", is_owner: false, blocked: "sso", sso: "gamma" },
      ],
    },
  });
  renderApp("/agents");
  fireEvent.click(await screen.findByTitle("Switch or create a workspace"));
  const beta = screen.getByRole("menuitemradio", { name: /Beta/ }) as HTMLButtonElement;
  expect(beta.disabled).toBe(true);
  expect(beta.textContent).toMatch(/Suspended/);
  fireEvent.click(screen.getByRole("menuitemradio", { name: /Gamma/ }));
  expect(goTo).toHaveBeenCalledWith(`${START}?name=gamma`);
  expect(api.calls).not.toContain("POST /api/workspace");
});

// ---- the owner's page ----------------------------------------------------------------

const SETTINGS: IdentitySettings = {
  signInName: "acme", issuer: "https://id.acme.test", clientId: "studio", hasSecret: true, enabled: true, required: false,
  trustEmail: false, letIn: "members", domains: [], defaultRole: "builder", groupsClaim: "groups",
  roleGroups: { admin: [], builder: [], approver: [] },
};

function identityApi(opts: { settings?: Partial<IdentitySettings>; support?: SupportRequest[] } = {}) {
  let now: WorkspaceIdentity = {
    available: true,
    settings: { ...SETTINGS, ...opts.settings },
    redirect: "http://localhost:5190/api/auth/sso/callback",
    signInLink: "http://localhost:5190/login?sso=acme",
    linked: [{ id: "l-1", name: "Bo Chen", email: "bo@acme.test", lastUsedAt: "2026-12-20T09:00:00Z" }],
    directory: { address: "http://localhost:5190/api/scim/v2", tokens: [] },
  };
  let support = opts.support ?? [];
  const saved: Record<string, unknown>[] = [];
  const decided: unknown[] = [];
  const api = fakeApi({
    extra: {
      "GET /api/workspace/identity": () => ({ body: now }),
      "PUT /api/workspace/identity": (init) => {
        const { clientSecret, ...body } = JSON.parse(String(init?.body));
        saved.push({ ...body, ...(clientSecret ? { clientSecret } : {}) });
        now = { ...now, settings: { ...now.settings, ...body } };
        return { body: now };
      },
      "POST /api/workspace/scim-tokens": () => {
        now = {
          ...now,
          directory: {
            ...now.directory,
            tokens: [{ id: "t-1", name: "Entra", prefix: "scim_ab", createdByName: "Ann Lee", createdAt: "2026-12-23T09:00:00Z", lastUsedAt: null }],
          },
        };
        return { body: { id: "t-1", token: "scim_ab_the-whole-token" } };
      },
      "GET /api/workspace/support-access": () => ({ body: { requests: support, canDecide: true } }),
      "POST /api/workspace/support-access/r-1": (init) => {
        const body = JSON.parse(String(init?.body));
        decided.push(body);
        support = support.map((r) => ({ ...r, status: body.action === "approve" ? "approved" : "ended", expiresAt: "2026-12-24T09:00:00Z" }));
        return { body: { requests: support, canDecide: true } };
      },
    },
  });
  return { ...api, saved, decided };
}

test("the owner changes the provider; the stored secret is never shown and stays when left empty", async () => {
  const api = identityApi();
  renderApp("/identity");
  const secret = (await screen.findByLabelText(/^Client secret/)) as HTMLInputElement;
  expect(secret.value).toBe("");
  const save = within(secret.closest("form")!).getByRole("button", { name: "Save" }) as HTMLButtonElement;
  expect(save.disabled).toBe(true);
  fireEvent.change(screen.getByLabelText(/^Client ID/), { target: { value: "studio-2" } });
  fireEvent.click(save);
  expect(await screen.findByText("Identity provider saved.")).toBeTruthy();
  expect(api.saved).toEqual([{ signInName: "acme", issuer: "https://id.acme.test", clientId: "studio-2" }]);
});

test("requiring company sign-in is asked about first", async () => {
  const api = identityApi();
  renderApp("/identity");
  fireEvent.click(await screen.findByLabelText("Require it for everyone but you"));
  const dialog = screen.getByRole("dialog", { name: "Require company sign-in?" });
  expect(api.saved).toEqual([]);
  fireEvent.click(within(dialog).getByRole("button", { name: "Require it" }));
  await waitFor(() => expect(api.saved).toEqual([{ required: true }]));
  expect(await screen.findByText("On, required")).toBeTruthy();
});

test("who comes in, their domains and the groups for each role are saved together", async () => {
  const api = identityApi();
  renderApp("/identity");
  fireEvent.click(await screen.findByRole("radio", { name: /Anyone with an address/ }));
  fireEvent.change(screen.getByLabelText(/^Your email domains/), { target: { value: "acme.test, acme.example" } });
  fireEvent.change(screen.getByLabelText(/^Groups that make admins/), { target: { value: "Studio Admins, EU\n\nIT\n" } });
  fireEvent.click(within(screen.getByRole("region", { name: "Who comes in, and as what" })).getByRole("button", { name: "Save" }));
  await screen.findByText("Who may come in, and their roles, are saved.");
  expect(api.saved).toEqual([
    {
      letIn: "domains", domains: ["acme.test", "acme.example"], defaultRole: "builder", trustEmail: false, groupsClaim: "groups",
      roleGroups: { admin: ["Studio Admins, EU", "IT"], approver: [], builder: [] },
    },
  ]);
});

test("a directory token is shown once", async () => {
  identityApi();
  renderApp("/identity");
  fireEvent.click(await screen.findByRole("button", { name: "+ Create token" }));
  fireEvent.change(screen.getByLabelText(/^Name/), { target: { value: "Entra" } });
  fireEvent.click(screen.getByRole("button", { name: "Create token" }));
  expect(await screen.findByText("scim_ab_the-whole-token")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Done" }));
  expect(screen.queryByText("scim_ab_the-whole-token")).toBeNull();
  expect(await screen.findByText("Entra")).toBeTruthy();
});

test("the owner is told a platform administrator asks to read runs, lets them, and ends it", async () => {
  const api = identityApi({
    support: [
      { id: "r-1", status: "requested", reason: "Look into a failed run", requestedBy: "Pat", createdAt: "2026-12-23T09:00:00Z", decidedBy: null, decidedAt: null, expiresAt: null },
    ],
  });
  const app = renderApp("/agents");
  const banner = await screen.findByRole("region", { name: "Request to read runs" });
  expect(banner.textContent).toMatch(/Pat.*Look into a failed run/);
  fireEvent.click(within(banner).getByRole("link", { name: "Review" }));
  expect(app.location()).toBe("/identity");
  fireEvent.change(await screen.findByLabelText("For how long"), { target: { value: "1" } });
  fireEvent.click(screen.getByRole("button", { name: "Allow" }));
  fireEvent.click(await screen.findByRole("button", { name: "End now" }));
  await waitFor(() => expect(api.decided).toEqual([{ action: "approve", hours: 1 }, { action: "end" }]));
  expect(screen.queryByRole("region", { name: "Request to read runs" })).toBeNull();
});

test("an admin who is not the owner is told so, and nothing is asked for", async () => {
  const api = fakeApi({ me: { ...ANN, is_owner: false } });
  renderApp("/identity");
  expect(await screen.findByText(/Only the workspace owner can see/)).toBeTruthy();
  expect(screen.queryByRole("link", { name: "Company sign-in" })).toBeNull();
  expect(api.calls.some((c) => /identity|support-access/.test(c))).toBe(false);
});

// ---- your own sign-ins ---------------------------------------------------------------

test("someone sees where they are signed in, and ends one", async () => {
  const row = { method: "password", everywhere: true, ip: "10.0.0.1", createdAt: "2026-12-22T09:00:00Z", lastSeenAt: "2026-12-23T09:00:00Z" };
  let sessions = [
    { ...row, id: "s-1", current: true, userAgent: "Mozilla/5.0 (Windows NT 10.0) Chrome/140.0 Safari/537.36" },
    { ...row, id: "s-2", current: false, userAgent: "Mozilla/5.0 (iPhone; CPU iPhone OS 19) Version/19 Safari/604" },
  ];
  const api = fakeApi({
    extra: {
      "GET /api/account/sessions": () => ({ body: { sessions } }),
      "DELETE /api/account/sessions/s-2": () => {
        sessions = sessions.slice(0, 1);
        return { body: { ok: true } };
      },
    },
  });
  renderApp("/account");
  expect(await screen.findByText("Chrome on Windows")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "End" }));
  fireEvent.click(within(screen.getByRole("dialog", { name: "End the sign-in on Safari on iOS?" })).getByRole("button", { name: "End sign-in" }));
  expect(await screen.findByText("That sign-in has ended.")).toBeTruthy();
  await waitFor(() => expect(screen.queryByText("Safari on iOS")).toBeNull());
  expect(api.calls).toContain("DELETE /api/account/sessions/s-2");
});
