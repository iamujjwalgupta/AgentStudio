import { fireEvent, screen } from "@testing-library/react";
import { MemoryRouter, Outlet, Route, Routes } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import type { Me } from "@/api/client";
import { ANN, fakeApi } from "@/test/renderApp";
import { ExportAgentDialog } from "./ExportAgentDialog";

function open(me: Me = ANN) {
  fakeApi({ me });
  const onClose = vi.fn();
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <Routes>
          <Route element={<Outlet context={me} />}>
            <Route path="/" element={<ExportAgentDialog agentId="a-1" agentName="Month end" onClose={onClose} />} />
          </Route>
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return onClose;
}

test("Escape closes it, wherever it was opened from", () => {
  const onClose = open();
  fireEvent.keyDown(window, { key: "a" });
  expect(onClose).not.toHaveBeenCalled();
  fireEvent.keyDown(window, { key: "Escape" });
  expect(onClose).toHaveBeenCalledTimes(1);
});

test("calls from another system use an API key, from the page that makes them", () => {
  open();
  fireEvent.click(screen.getByRole("tab", { name: /Call it/ }));
  expect(screen.getByRole("link", { name: "Create one under API keys" }).getAttribute("href")).toBe("/api-keys");
  expect(document.body.textContent).toContain('Authorization: "Bearer YOUR_API_KEY"');
  expect(document.body.textContent).not.toContain("no API keys yet");
});

test("whoever cannot make a key is told who can", () => {
  open({ ...ANN, role: "builder", is_owner: false, can_manage_members: false });
  fireEvent.click(screen.getByRole("tab", { name: /Call it/ }));
  expect(screen.queryByRole("link", { name: "Create one under API keys" })).toBeNull();
  expect(screen.getByText(/Ask the workspace owner or an admin to create one/)).toBeTruthy();
});
