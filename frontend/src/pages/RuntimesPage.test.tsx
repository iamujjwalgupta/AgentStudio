import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import type { AgentRuntime, AgentRuntimes } from "@/api/runtimes";
import { ANN, fakeApi, renderApp } from "@/test/renderApp";

const agent = (id: string, name: string, over: Partial<AgentRuntime> = {}): AgentRuntime => ({
  id, name, status: "published", version: 1, runtime: "classic", draftRuntime: "classic", team: false, problems: [],
  tested: null, since: null, runs: { total: 0, failed: 0, waiting: 0 }, ...over,
});
const PAGE: AgentRuntimes = {
  adkEnabled: true,
  newAgents: "adk",
  agents: [
    agent("a-1", "Invoice checker", {
      tested: { batch: "b-1", ended_at: new Date(Date.now() - 7_200_000).toISOString(), mode: "recorded", cases: 3, passed: 3 },
      runs: { total: 12, failed: 1, waiting: 2 },
    }),
    agent("a-2", "Rates team", { team: true, problems: ["Rates is an outside agent given by its address only."] }),
    agent("a-3", "Vendor helper"),
    agent("a-4", "Month end", { runtime: "adk", draftRuntime: "classic", version: 4 }),
  ],
};

function open(over: Partial<AgentRuntimes> = {}, me = ANN) {
  const sent: { agents: string[]; to: "adk" | "classic" }[] = [];
  let page = { ...PAGE, ...over };
  fakeApi({
    me,
    extra: {
      "GET /api/workspace/runtimes": () => ({ body: page }),
      "POST /api/workspace/runtimes": (init) => {
        const move = JSON.parse(String(init?.body));
        sent.push(move);
        const stuck = move.agents.includes("a-3");
        page = { ...page, agents: page.agents.map((a) => (move.agents.includes(a.id) && a.id !== "a-3" ? { ...a, runtime: move.to, version: a.version! + 1 } : a)) };
        return {
          body: {
            results: move.agents.map((id: string) => {
              const a = page.agents.find((x) => x.id === id)!;
              return id === "a-3" && stuck
                ? { id, name: a.name, moved: false, version: null, problems: ["Grant the agent at least one tool."] }
                : { id, name: a.name, moved: true, version: a.version, problems: [] };
            }),
          },
        };
      },
    },
  });
  renderApp("/runtime");
  return sent;
}

test("moves the agents chosen, and says which stayed and why", async () => {
  const sent = open();
  await screen.findByText("New agents start on ADK");
  const team = screen.getByRole("checkbox", { name: "Choose Rates team" }) as HTMLInputElement;
  expect(team.disabled).toBe(true);
  expect(screen.getByText(/Stays on Classic: Rates is an outside agent/)).toBeTruthy();
  const row = screen.getByRole("row", { name: /Invoice checker/ });
  expect(row.textContent).toContain("Passed 3 cases");
  expect(row.textContent).toContain("12 runs · 1 failed · 2 waiting");
  expect((screen.getByRole("button", { name: "Move agents to ADK" }) as HTMLButtonElement).disabled).toBe(true);

  fireEvent.click(screen.getByRole("checkbox", { name: "Choose every agent that can move" }));
  fireEvent.click(screen.getByRole("button", { name: "Move 2 agents to ADK" }));
  expect((await screen.findByRole("status")).textContent).toContain("Invoice checker is now on ADK. You can move back at any time.");
  expect(sent).toEqual([{ agents: ["a-1", "a-3"], to: "adk" }]);
  expect(screen.getByRole("alert").textContent).toContain("1 agent stayed where it was:Vendor helper: Grant the agent at least one tool.");
  await waitFor(() => expect(screen.queryByRole("row", { name: /Invoice checker/ })).toBeNull());
});

test("moves an agent back to Classic", async () => {
  const sent = open();
  fireEvent.click(await screen.findByRole("button", { name: "On ADK (1)" }));
  expect(screen.getByRole("row", { name: /Month end/ }).textContent).toContain("Version 4 · its draft is set to Classic");
  fireEvent.click(screen.getByRole("checkbox", { name: "Choose Month end" }));
  fireEvent.click(screen.getByRole("button", { name: "Move 1 agent back to Classic" }));
  expect((await screen.findByRole("status")).textContent).toContain("Month end is now on Classic.");
  expect(sent).toEqual([{ agents: ["a-4"], to: "classic" }]);
});

test("with ADK off, nothing moves to it, and what is on it can still be moved back", async () => {
  open({ adkEnabled: false, newAgents: "classic" });
  await screen.findByText("ADK is switched off here");
  expect(screen.queryByRole("button", { name: /to ADK$/ })).toBeNull();
  expect(screen.queryByRole("checkbox")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "On ADK (1)" }));
  expect(within(screen.getByRole("table")).getByRole("checkbox", { name: "Choose Month end" })).toBeTruthy();
});

test("is for those who may publish", async () => {
  open({}, { ...ANN, is_owner: false, role: "builder", can_publish: false, can_manage_members: false });
  await screen.findByText("Only the workspace owner and admins can see or change where agents run.");
  expect(screen.queryByRole("link", { name: "Agent runtime" })).toBeNull();
});
