import { fireEvent, screen, waitFor } from "@testing-library/react";
import type { Me, SecuritySettings } from "@/api/client";
import { ANN, fakeApi, renderApp } from "@/test/renderApp";

const START: SecuritySettings = {
  access: { connections: "admins", apps: "admins" },
  masking: { cards: false, credentials: false, national_ids: false, phones: false, emails: false },
  urlsAfterWarning: "given",
};

/** Keeps what is saved, as the server does: only what is sent changes. */
function securityApi(refuse?: string) {
  let now = structuredClone(START);
  const sent: unknown[] = [];
  return {
    sent,
    handlers: {
      "GET /api/workspace/security": () => ({ body: now }),
      "PUT /api/workspace/security": (init: RequestInit | undefined) => {
        const body = JSON.parse(String(init?.body));
        sent.push(body);
        if (refuse) return { status: 403, body: { detail: refuse } };
        now = { ...now, ...body, access: { ...now.access, ...body.access }, masking: { ...now.masking, ...body.masking } };
        return { body: now };
      },
    },
  };
}

test("an admin sets who may change connections, what is masked and what a warned run may open", async () => {
  const api = securityApi();
  fakeApi({ extra: api.handlers });
  renderApp("/security");
  expect(await screen.findByRole("heading", { name: "Security", level: 1 })).toBeTruthy();
  const who = (await screen.findByLabelText("Who may change connections")) as HTMLSelectElement;
  expect(who.value).toBe("admins");
  fireEvent.change(who, { target: { value: "builders" } });
  expect(await screen.findByText("Connections: admins and builders may change them.")).toBeTruthy();
  expect(who.value).toBe("builders");

  const cards = screen.getByRole("checkbox", { name: "Card numbers" }) as HTMLInputElement;
  expect(cards.checked).toBe(false);
  fireEvent.click(cards);
  expect(await screen.findByText("Card numbers are now masked in new runs.")).toBeTruthy();
  expect(cards.checked).toBe(true);

  const urls = screen.getByRole("checkbox", { name: /open only web addresses/ }) as HTMLInputElement;
  fireEvent.click(urls);
  await waitFor(() => expect(urls.checked).toBe(false));
  // Each is saved on its own, so two admins do not undo each other's choices.
  expect(api.sent).toEqual([{ access: { connections: "builders" } }, { masking: { cards: true } }, { urlsAfterWarning: "any" }]);
});

test("a change the server refuses is said, and nothing looks changed", async () => {
  fakeApi({ extra: securityApi("Only the workspace owner and admins can see or change its security settings.").handlers });
  renderApp("/security");
  const cards = (await screen.findByRole("checkbox", { name: "Card numbers" })) as HTMLInputElement;
  fireEvent.click(cards);
  expect((await screen.findByRole("alert")).textContent).toContain("Only the workspace owner and admins");
  expect(cards.checked).toBe(false);
});

test("a builder has no link to it, and is told whose it is", async () => {
  const bob: Me = { ...ANN, is_owner: false, role: "builder", permissions: [], can_manage_members: false, can_publish: false };
  const { calls } = fakeApi({ me: bob, extra: securityApi().handlers });
  renderApp("/security");
  expect(await screen.findByText(/Only the workspace owner and admins/)).toBeTruthy();
  expect(screen.queryByRole("link", { name: "Security" })).toBeNull();
  expect(calls).not.toContain("GET /api/workspace/security");
});
