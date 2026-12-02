import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiError, type GraphSmoke, type Health, type Me } from "./client";

export const ME_KEY = ["me"] as const;

/** The signed-in person, or null when nobody is signed in (401). */
export function useMe() {
  return useQuery({
    queryKey: ME_KEY,
    queryFn: async (): Promise<Me | null> => {
      try {
        return await api<Me>("/me");
      } catch (e) {
        if (e instanceof ApiError && e.status === 401) return null;
        throw e;
      }
    },
    staleTime: 60_000,
  });
}

export function useLogin() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: { email: string; password: string }) =>
      api<{ ok: boolean }>("/auth/login", { method: "POST", body: JSON.stringify(body) }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ME_KEY }),
  });
}

export function useLogout() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api<{ ok: boolean }>("/auth/logout", { method: "POST" }),
    onSuccess: () => {
      // Forget everything cached for the person who just left.
      qc.clear();
      qc.setQueryData(ME_KEY, null);
    },
  });
}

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
