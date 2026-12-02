import { fireEvent, screen } from "@testing-library/react";
import { fakeApi, renderApp } from "@/test/renderApp";

function fill(email: string, password: string) {
  fireEvent.change(screen.getByLabelText("Email"), { target: { value: email } });
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: password } });
  fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
}

test("a signed-out visitor is sent to sign in, then back to where they were going", async () => {
  fakeApi({ me: null });
  const app = renderApp("/somewhere");
  expect(await screen.findByRole("heading", { name: "Sign in" })).toBeTruthy();
  expect(app.location()).toBe("/login");

  fill("ann@example.test", "right-password");
  // Back to the page they asked for (which does not exist yet), inside the signed-in app.
  expect(await screen.findByText("Page not found")).toBeTruthy();
  expect(app.location()).toBe("/somewhere");
  expect(screen.getByText("Ann Lee")).toBeTruthy();
});

test("a wrong password shows the server's message and stays on sign-in", async () => {
  fakeApi({ me: null });
  renderApp("/");
  await screen.findByRole("heading", { name: "Sign in" });
  fill("ann@example.test", "wrong");
  expect((await screen.findByRole("alert")).textContent).toBe("That email and password do not match.");
  expect(screen.getByRole("heading", { name: "Sign in" })).toBeTruthy();
});

test("empty fields are explained without calling the API", async () => {
  const { calls } = fakeApi({ me: null });
  renderApp("/login");
  await screen.findByRole("heading", { name: "Sign in" });
  fill("", "");
  expect(screen.getByRole("alert").textContent).toBe("Enter your email address and password.");
  expect(calls).not.toContain("POST /api/auth/login");
});

test("the lock-out message is shown after too many attempts", async () => {
  fakeApi({
    me: null,
    extra: {
      "POST /api/auth/login": () => ({
        status: 429,
        body: { detail: "Too many failed attempts. Please try again in 300 seconds." },
      }),
    },
  });
  renderApp("/login");
  await screen.findByRole("heading", { name: "Sign in" });
  fill("ann@example.test", "anything");
  expect((await screen.findByRole("alert")).textContent).toContain("Too many failed attempts");
});

test("someone already signed in who opens /login goes straight into the app", async () => {
  fakeApi();
  const app = renderApp("/login");
  expect(await screen.findByRole("heading", { name: "System status" })).toBeTruthy();
  expect(app.location()).toBe("/");
});

test("sign out returns to sign-in", async () => {
  const { calls } = fakeApi();
  const app = renderApp("/");
  fireEvent.click(await screen.findByRole("button", { name: "Sign out" }));
  expect(await screen.findByRole("heading", { name: "Sign in" })).toBeTruthy();
  expect(calls).toContain("POST /api/auth/logout");
  expect(app.location()).toBe("/login");
});

test("when the API cannot be reached at all, the app says so instead of showing sign-in", async () => {
  fakeApi({ extra: { "GET /api/me": () => ({ status: 502, body: null }) } });
  renderApp("/");
  expect(await screen.findByText("Agent Studio can’t be reached")).toBeTruthy();
});
