import { useMutation, useQuery } from "@tanstack/react-query";
import { api, type GraphSmoke, type Health } from "./client";

/** API and database health, refreshed every 15 seconds. */
export function useHealth() {
  return useQuery({
    queryKey: ["health"],
    queryFn: () => api<Health>("/health", { acceptStatuses: [503] }),
    refetchInterval: 15_000,
  });
}

/** Runs the developer-only LangGraph smoke graph once. */
export function useGraphSmoke() {
  return useMutation({
    mutationFn: (message: string) =>
      api<GraphSmoke>("/dev/graph-smoke", { method: "POST", body: JSON.stringify({ message }) }),
  });
}
