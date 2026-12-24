import { vi } from "vitest";
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { ANN, fakeApi, renderApp } from "@/test/renderApp";

const card = () => screen.getByTitle("Switch or create a workspace");

async function openMenu() {
  fireEvent.click(await screen.findByTitle("Switch or create a workspace"));
  return screen.getByRole("menu", { name: "Workspaces" });
}

test("the card shows the workspace being viewed and the role in it", async () => {
  fakeApi();
  renderApp("/");
  const button = await screen.findByTitle("Switch or create a workspace");
  expect(within(button).getByText("Acme Finance")).toBeTruthy();
  expect(within(button).getByText("Owner · 2 workspaces")).toBeTruthy();
});

test("the menu lists every workspace and marks the current one", async () => {
  fakeApi();
  renderApp("/");
  const menu = await openMenu();
  const items = within(menu).getAllByRole("menuitemradio");
  expect(items.map((i) => i.textContent)).toEqual(["AAcme FinanceOwner", "BBeta LtdApprover"]);
  expect(items[0]!.getAttribute("aria-checked")).toBe("true");
  expect(items[1]!.getAttribute("aria-checked")).toBe("false");
});

test("switching moves the whole app to the other workspace", async () => {
  const { calls } = fakeApi();
  renderApp("/");
  const menu = await openMenu();
  fireEvent.click(within(menu).getByRole("menuitemradio", { name: /Beta Ltd/ }));
  await waitFor(() => expect(within(card()).getByText("Beta Ltd")).toBeTruthy());
  expect(within(card()).getByText("Approver · 2 workspaces")).toBeTruthy();
  expect(screen.queryByRole("menu")).toBeNull();
  expect(calls).toContain("POST /api/workspace");
  // Everything is fetched again for the new workspace, including the badges.
  expect(calls.filter((c) => c === "GET /api/nav-counts").length).toBeGreaterThan(1);
  // And the agents list, for the new workspace.
  expect(calls.filter((c) => c.startsWith("GET /api/agents/list")).length).toBeGreaterThan(1);
});

test("an admin starts a new workspace and lands in it", async () => {
  const { calls } = fakeApi();
  renderApp("/");
  const menu = await openMenu();
  fireEvent.click(within(menu).getByRole("menuitem", { name: /New workspace/ }));
  // In the time zone of whoever starts it, which it says.
  expect(screen.getByText(/It starts in your time zone \(UTC-0[45]:00\)/)).toBeTruthy();
  const create = screen.getByRole("button", { name: "Create" }) as HTMLButtonElement;
  expect(create.disabled).toBe(true); // nothing typed yet
  fireEvent.change(screen.getByLabelText("New workspace name"), { target: { value: "New Venture" } });
  fireEvent.click(create);
  await waitFor(() => expect(within(card()).getByText("New Venture")).toBeTruthy());
  expect(within(card()).getByText("Owner · 3 workspaces")).toBeTruthy();
  const sent = vi.mocked(fetch).mock.calls.find(([, init]) => String(init?.body).includes("New Venture"))!;
  expect(JSON.parse(String(sent[1]!.body))).toEqual({ action: "create", name: "New Venture", timezone: "America/New_York" });
  expect(calls).toContain("POST /api/workspace");
});

test("someone who is not an admin is told who can create a workspace", async () => {
  fakeApi({ me: { ...ANN, role: "builder", is_owner: false, permissions: [] } });
  renderApp("/");
  const menu = await openMenu();
  expect(within(menu).getByText("Only workspace admins can create a workspace.")).toBeTruthy();
  expect(within(menu).queryByRole("menuitem", { name: /New workspace/ })).toBeNull();
});

test("a refusal from the server is shown in the menu", async () => {
  fakeApi({
    extra: {
      "POST /api/workspace": () => ({ status: 403, body: { detail: "You are not a member of that workspace." } }),
    },
  });
  renderApp("/");
  const menu = await openMenu();
  fireEvent.click(within(menu).getByRole("menuitemradio", { name: /Beta Ltd/ }));
  expect((await within(menu).findByRole("alert")).textContent).toBe("You are not a member of that workspace.");
  expect(within(card()).getByText("Acme Finance")).toBeTruthy();
});

test("Escape closes the menu", async () => {
  fakeApi();
  renderApp("/");
  await openMenu();
  fireEvent.keyDown(document, { key: "Escape" });
  expect(screen.queryByRole("menu")).toBeNull();
});
