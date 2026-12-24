/**
 * @vitest-environment-options {"url": "http://localhost:5190/"}
 */
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { ANN, fakeApi, renderApp } from "@/test/renderApp";

type Body = Record<string, unknown>;

/** /api/auth as the backend answers it: sign-in, sign-up and the invitation lookup. */
function authApi(opts: { invite?: Body; refuse?: { status: number; error: string } } = {}) {
  const posted: Body[] = [];
  let signedIn = false;
  const api = fakeApi({
    me: null,
    extra: {
      "GET /api/me": () => (signedIn ? { body: ANN } : { status: 401, body: { detail: "Sign in to continue." } }),
      "GET /api/auth": () => ({ body: opts.invite ?? { valid: false } }),
      "POST /api/auth": (init) => {
        const body = JSON.parse(String(init?.body)) as Body;
        posted.push(body);
        if (opts.refuse) return { status: opts.refuse.status, body: { error: opts.refuse.error } };
        signedIn = true;
        return { body: { ok: true, ...(opts.invite?.valid ? { joined: opts.invite.org } : {}) } };
      },
    },
  });
  return { ...api, posted };
}

function fill(email: string, password: string) {
  fireEvent.change(screen.getByLabelText(/^Work email/), { target: { value: email } });
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: password } });
}

test("a signed-out visitor is sent to sign in, then back to where they were going", async () => {
  const api = authApi();
  const app = renderApp("/somewhere");
  expect(await screen.findByRole("heading", { name: "Welcome back" })).toBeTruthy();
  expect(app.location()).toBe("/login");
  fill("ann@example.test", "right-password");
  fireEvent.click(screen.getByRole("button", { name: /^Sign in$/ }));
  // Back to the page they asked for (which does not exist), inside the signed-in app.
  expect(await screen.findByText("Page not found")).toBeTruthy();
  expect(app.location()).toBe("/somewhere");
  expect(api.posted).toEqual([{ action: "login", email: "ann@example.test", password: "right-password", name: "", org: "" }]);
});

test("a refusal shows the server's message and stays on sign-in", async () => {
  authApi({ refuse: { status: 401, error: "That email and password do not match." } });
  renderApp("/login");
  await screen.findByRole("heading", { name: "Welcome back" });
  fill("ann@example.test", "wrong");
  fireEvent.click(screen.getByRole("button", { name: /^Sign in$/ }));
  await waitFor(() => expect(screen.getByRole("alert").textContent).toBe("That email and password do not match."));
  expect(screen.getByRole("heading", { name: "Welcome back" })).toBeTruthy();
});

test("signing up starts a workspace", async () => {
  const api = authApi();
  const app = renderApp("/login");
  await screen.findByRole("heading", { name: "Welcome back" });
  fireEvent.click(screen.getByRole("tab", { name: "Sign up" }));
  expect(screen.getByRole("heading", { name: "Create your account" })).toBeTruthy();
  fireEvent.change(screen.getByLabelText("Your name"), { target: { value: "Solo" } });
  fireEvent.change(screen.getByLabelText(/^Workspace name/), { target: { value: "Solo Co" } });
  fill("solo@example.test", "long-enough-1");
  fireEvent.click(screen.getByRole("button", { name: /^Sign up$/ }));
  await waitFor(() => expect(app.location()).toBe("/agents"));
  expect(api.posted).toEqual([
    { action: "register", email: "solo@example.test", password: "long-enough-1", name: "Solo", org: "Solo Co", timezone: "America/New_York" },
  ]);
});

test("an invitation link says which workspace, and joining sends the token", async () => {
  const api = authApi({ invite: { valid: true, email: "new@example.test", org: "Acme", invitedBy: "Ann Lee", hasAccount: false } });
  const app = renderApp("/login?invite=tok123");
  expect(await screen.findByRole("heading", { name: "Join Acme" })).toBeTruthy();
  expect(screen.getByText(/You.re joining/).textContent).toContain("Acme at the invitation of Ann Lee");
  // The address the invitation was sent to, and nothing else.
  const email = screen.getByLabelText(/^Work email/) as HTMLInputElement;
  expect(email.value).toBe("new@example.test");
  expect(email.readOnly).toBe(true);
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: "long-enough-1" } });
  fireEvent.click(screen.getByRole("button", { name: /Join workspace/ }));
  await waitFor(() => expect(app.location()).toBe("/agents"));
  expect(api.posted[0]).toMatchObject({ action: "register", email: "new@example.test", invite: "tok123" });
  expect(api.calls).toContain("GET /api/auth?invite=tok123");
});

test("an invited address that already has an account is asked to sign in to join", async () => {
  const api = authApi({ invite: { valid: true, email: "bob@example.test", org: "Acme", invitedBy: "Ann Lee", hasAccount: true } });
  renderApp("/login?invite=tok9");
  expect(await screen.findByText("Sign in to your account to accept.", { exact: false })).toBeTruthy();
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: "bobs-password" } });
  fireEvent.click(screen.getByRole("button", { name: /Sign in and join/ }));
  await waitFor(() => expect(api.posted).toHaveLength(1));
  expect(api.posted[0]).toMatchObject({ action: "login", email: "bob@example.test", invite: "tok9" });
});

test("a spent invitation says so, and offers a workspace of one's own", async () => {
  authApi({ invite: { valid: false } });
  renderApp("/login?invite=old");
  expect(
    await screen.findByText("This invitation is no longer valid. Ask for a new one, or create your own workspace below."),
  ).toBeTruthy();
  expect(screen.getByRole("heading", { name: "Create your account" })).toBeTruthy();
});

test("someone already signed in who opens /login goes straight into the app", async () => {
  fakeApi();
  const app = renderApp("/login");
  expect(await screen.findByRole("heading", { name: "Agents" })).toBeTruthy();
  expect(app.location()).toBe("/agents");
});

test("someone signed in who follows an invitation link still sees it", async () => {
  fakeApi({ extra: { "GET /api/auth": () => ({ body: { valid: true, email: "x@example.test", org: "Acme", hasAccount: true } }) } });
  renderApp("/login?invite=tok1");
  expect(await screen.findByRole("heading", { name: "Join Acme" })).toBeTruthy();
});

test("sign out returns to sign-in", async () => {
  const { calls } = fakeApi();
  const app = renderApp("/");
  fireEvent.click(await screen.findByRole("button", { name: "Sign out" }));
  expect(await screen.findByRole("heading", { name: "Welcome back" })).toBeTruthy();
  expect(calls).toContain("POST /api/auth/logout");
  expect(app.location()).toBe("/login");
});

test("when the API cannot be reached at all, the app says so instead of showing sign-in", async () => {
  fakeApi({ extra: { "GET /api/me": () => ({ status: 502, body: null }) } });
  renderApp("/");
  expect(await screen.findByText("Agent Studio can’t be reached")).toBeTruthy();
});
