import { fireEvent, screen, within } from "@testing-library/react";
import { ANN, fakeApi, renderApp } from "@/test/renderApp";

const press = (key: string) => fireEvent.keyDown(window, { key });

test("welcomes a first visit once, and the tour has a stop for each link they can see", async () => {
  localStorage.clear();
  fakeApi({ me: { ...ANN, role: "builder", is_owner: false, can_manage_members: false } });
  renderApp("/agents");
  const welcome = await screen.findByRole("dialog", { name: "Agents that do real work, with people in control" });
  fireEvent.click(within(welcome).getByRole("button", { name: "Take the tour" }));

  const titles: string[] = [];
  for (;;) {
    const card = screen.getByRole("dialog");
    titles.push(within(card).getByRole("heading").textContent!);
    if (within(card).queryByRole("button", { name: "Finish" })) break;
    press("ArrowRight");
  }
  expect(titles).toEqual([
    "Welcome to Agent Studio", "Agents", "Skills", "Connections", "Sandbox", "Apps", "Approvals", "Runs",
    "Operations", "Usage & limits", "Audit trail", "Shares", "You're ready",
  ]);
  press("ArrowLeft");
  expect(screen.getByRole("dialog", { name: "Shares" })).toBeTruthy();
  press("Escape");
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(localStorage.getItem("agent-studio.tour-completed")).toBe("true");
});

test("never over a link someone was sent, and can be taken again", async () => {
  localStorage.clear();
  fakeApi();
  renderApp("/skills");
  const again = await screen.findByRole("button", { name: "Guided tour" });
  expect(screen.queryByRole("dialog")).toBeNull();

  fireEvent.click(again);
  fireEvent.click(screen.getByRole("button", { name: "Next" }));
  fireEvent.click(screen.getByRole("button", { name: "Open Agents" }));
  expect(await screen.findByRole("heading", { level: 1, name: "Agents" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Skip" }));
  expect(screen.queryByRole("dialog")).toBeNull();
});

test("the menu shrinks to icons, each still named, and stays that way", async () => {
  fakeApi();
  renderApp("/skills");
  fireEvent.click(await screen.findByRole("button", { name: "Collapse menu" }));
  expect(document.querySelector(".shell")!.classList.contains("rail-collapsed")).toBe(true);
  expect(localStorage.getItem("as_rail")).toBe("collapsed");
  for (const a of document.querySelectorAll(".rl-nav a")) expect(a.getAttribute("title")).toBeTruthy();
  expect(screen.getByRole("link", { name: "Agent Studio home" }).getAttribute("href")).toBe("/agents");

  fireEvent.click(screen.getByRole("button", { name: "Expand menu" }));
  expect(document.querySelector(".shell")!.classList.contains("rail-collapsed")).toBe(false);
});
