import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";

export type RuntimeId = "classic" | "adk";
export type AgentRuntime = {
  id: string;
  name: string;
  status: string;
  /** The live version; null for an agent that was never published. */
  version: number | null;
  runtime: RuntimeId;
  draftRuntime: RuntimeId;
  team: boolean;
  /** What keeps it from moving to the other runtime. */
  problems: string[];
  /** The latest evaluation of the live version on ADK. */
  tested: { batch: string; ended_at: string; mode: "recorded" | "live"; cases: number; passed: number } | null;
  since: string | null;
  runs: { total: number; failed: number; waiting: number };
};
export type AgentRuntimes = { adkEnabled: boolean; newAgents: RuntimeId; agents: AgentRuntime[] };
export type MoveResult = { id: string; name: string; moved: boolean; version: number | null; problems: string[] };

const KEY = ["agent-runtimes"];

export function useAgentRuntimes(enabled: boolean) {
  return useQuery({ queryKey: KEY, queryFn: () => api<AgentRuntimes>("/workspace/runtimes"), enabled });
}

export function useMoveAgents() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (move: { agents: string[]; to: RuntimeId }) =>
      api<{ results: MoveResult[] }>("/workspace/runtimes", { method: "POST", body: JSON.stringify(move) }),
    // Each agent moved has a new live version, which its own page and the lists show.
    onSettled: () => Promise.all([client.invalidateQueries({ queryKey: KEY }), client.invalidateQueries({ queryKey: ["agents"] })]),
  });
}
