import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";

// How agents are doing (backend app/repositories/operations.py says what each figure means), what
// needs attention, and the rules that decide it.

export type Figures = {
  runs: number;
  succeeded: number;
  review: number;
  failed: number;
  stopped: number;
  open: number;
  /** Of the runs that ended by themselves; null when none has. */
  successRate: number | null;
  costUsd: number;
  seconds: number | null;
  secondsP95: number | null;
  lastRunAt: string | null;
  approvals: { asked: number; approved: number; rejected: number; waiting: number; waitSeconds: number | null };
};

export type HealthDay = {
  day: string;
  runs: number;
  succeeded: number;
  review: number;
  failed: number;
  other: number;
  cost: number;
};

export type AttentionKind = "outcome_unknown" | "stuck" | "not_started" | "failing" | "approval_waiting" | "cost";

export type Attention = {
  kind: AttentionKind;
  title: string;
  target: string;
  agentId: string;
  agentName: string;
  runId: string | null;
  detail: string;
  since: string;
  known: { by: string | null; at: string } | null;
};

export type Health = {
  days: number;
  since: string;
  now: Figures;
  before: Figures;
  daily: HealthDay[];
  tools: { tool: string; label: string; calls: number; errors: number; runs: number; ms: number; msP95: number }[];
  skills: { skill: string; opened: number; runs: number }[];
  failures: { reason: string; runs: number; runId: string; lastAt: string }[];
  unknownOutcomes: { open: number; settled: number };
  attention: Attention[];
};

export type AlertNumber = "approvalHours" | "failurePercent" | "failureRuns" | "costTimes" | "costUsd";
export type AlertRules = { notify: boolean; off: AttentionKind[] } & Record<AlertNumber, number>;

export type AgentRow = Figures & { id: string; name: string; status: string; successRateBefore: number | null };

export type Operations = Health & {
  agents: AgentRow[];
  rules: AlertRules;
  kinds: { id: AttentionKind; label: string }[];
  bounds: Record<AlertNumber, { least: number; most: number }>;
  canManage: boolean;
  sending: boolean;
};

export const PERIODS = [1, 7, 30, 90] as const;

export function useOperations(days: number) {
  return useQuery({
    queryKey: ["operations", days],
    queryFn: () => api<Operations>(`/operations?days=${days}`),
    placeholderData: (before) => before,
    refetchInterval: 60_000,
  });
}

export function useAgentHealth(agentId: string, days: number) {
  return useQuery({
    queryKey: ["agent-health", agentId, days],
    queryFn: () => api<Health>(`/agents/${agentId}/health?days=${days}`),
    placeholderData: (before) => before,
  });
}

function useAfter() {
  const client = useQueryClient();
  return () =>
    Promise.all([
      client.invalidateQueries({ queryKey: ["operations"] }),
      client.invalidateQueries({ queryKey: ["agent-health"] }),
    ]);
}

export function useSaveAlertRules() {
  const after = useAfter();
  return useMutation({
    mutationFn: (rules: AlertRules) =>
      api<{ rules: AlertRules }>("/operations/alerts", { method: "PUT", body: JSON.stringify(rules) }),
    onSuccess: after,
  });
}

export function useKnownAbout() {
  const after = useAfter();
  return useMutation({
    mutationFn: ({ kind, target }: Pick<Attention, "kind" | "target">) =>
      api("/operations/attention/known", { method: "POST", body: JSON.stringify({ kind, target }) }),
    onSuccess: after,
  });
}
