import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";
import { HERE } from "@/lib/time";

/** `mine`: this browser's own zone under its current name, or null when it is not one to use. */
export type Zones = { zones: string[]; mine: string | null };
export type WorkspaceZone = Zones & { timezone: string };
/** A scheduled agent, and its next run before and after a change of zone. */
export type Moved = { id: string; name: string; schedule: string; before: string; after: string | null };

const KEY = ["workspace-timezone"];

export function useWorkspaceZone(enabled: boolean) {
  return useQuery({ queryKey: KEY, queryFn: () => api<WorkspaceZone>(`/workspace/timezone?${new URLSearchParams({ mine: HERE })}`), enabled });
}

/** What choosing a zone would do to the scheduled agents. Nothing changes. */
export function useZonePreview(to: string | null) {
  return useQuery({
    queryKey: [...KEY, "preview", to],
    queryFn: () => api<{ timezone: string; agents: Moved[] }>(`/workspace/timezone/preview?${new URLSearchParams({ to: to! })}`),
    enabled: !!to,
  });
}

export function useChangeZone() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (timezone: string) =>
      api<{ timezone: string; agents: Moved[] }>("/workspace/timezone", { method: "PUT", body: JSON.stringify({ timezone }) }),
    // Every time on every page is shown in it.
    onSuccess: () => client.invalidateQueries(),
  });
}
