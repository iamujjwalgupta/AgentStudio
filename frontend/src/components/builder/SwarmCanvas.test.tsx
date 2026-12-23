/** An agent's team: outside agents from Connections on ADK, and typed addresses on Classic. */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { vi } from "vitest";
import type { SwarmWorker } from "@/lib/builder/types";
import SwarmCanvas from "./SwarmCanvas";

const RATES = { toolId: "a2a__fx", name: "Rates", connection: "FX desk", effect: "read", problem: "" };
const PAYER = { toolId: "a2a__pay", name: "Payer", connection: "Payer", effect: "write", problem: "" };
const NEW = { toolId: "a2a__new", name: "New one", connection: "New one", effect: null, problem: "New one has not been approved yet." };

function show(onAdk: boolean, workers: SwarmWorker[] = []) {
  const saved: any[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (_url, init) => {
    if (init?.method === "POST") saved.push(JSON.parse(String(init.body)).swarm);
    return new Response(JSON.stringify(init?.method === "POST" ? { ok: true } : { ok: true, outsideAgents: [RATES, PAYER, NEW] }));
  });
  render(
    <MemoryRouter>
      <SwarmCanvas
        agentId="a1" agentName="Lead" onAdk={onAdk}
        initialSwarm={{ enabled: true, strategy: "router", workers }}
        availableAgents={[{ id: "a2", name: "Checker", description: "", archetype: "analyst" }]}
      />
    </MemoryRouter>,
  );
  return saved;
}
const add = (value: string) => {
  fireEvent.change(screen.getAllByRole("combobox")[0], { target: { value } });
  fireEvent.click(screen.getByRole("button", { name: "Add" }));
};

test("on ADK an approved outside agent joins the team, and is asked with a person's approval", async () => {
  const saved = show(true);
  expect(((await screen.findByRole("option", { name: "New one — not approved" })) as HTMLOptionElement).disabled).toBe(true);
  expect(screen.queryByRole("button", { name: "+ External agent" })).toBeNull();
  add("a2a__fx");
  await waitFor(() => expect(saved.at(-1).workers).toEqual([{ id: "a2a__fx", toolId: "a2a__fx", name: "Rates", role: "", type: "external", gate: "approval" }]));
  // Only one that just reads may be asked without a person.
  fireEvent.click(screen.getByLabelText("A person approves each task it is given"));
  await waitFor(() => expect(saved.at(-1).workers[0].gate).toBe("auto"));
  add("a2a__pay");
  await waitFor(() => expect(saved.at(-1).workers).toHaveLength(2));
  const gates = screen.getAllByLabelText("A person approves each task it is given") as HTMLInputElement[];
  expect([gates[1].checked, gates[1].disabled]).toEqual([true, true]);
  add("a2");
  await waitFor(() => expect(saved.at(-1).workers[2]).toMatchObject({ agentId: "a2", type: "internal" }));
});

test("a member that cannot take part on this runtime says so", async () => {
  show(true, [{ name: "Old", role: "", type: "external", endpointUrl: "https://x.test/a2a" }]);
  expect(await screen.findByText(/Teams on ADK do not use an address typed in here/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Test connection" })).toBeNull();
});

test("on Classic the team is as it was, and an outside agent from Connections is named as unusable", () => {
  show(false, [
    { name: "Rates", role: "", type: "external", toolId: "a2a__fx" },
    { name: "Old", role: "", type: "external", endpointUrl: "https://x.test/a2a" },
  ]);
  expect(screen.getByText(/Teams on Classic cannot use outside agents/)).toBeTruthy();
  expect(screen.getByRole("button", { name: "Test connection" })).toBeTruthy();
  expect(screen.getByRole("button", { name: "+ External agent" })).toBeTruthy();
  expect(screen.queryByText("Outside agents (A2A)")).toBeNull();
});
