import { keepPreviousData, useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  api,
  ApiError,
  type AgentListPage,
  type AgentListParams,
  type AgentSummary,
  type ApiKeyList,
  type ApprovalList,
  type AuditFilters,
  type AuditPage,
  type Connection,
  type ConnectionActivity,
  type ConnectionTypes,
  type McpEffect,
  type McpFound,
  type McpServer,
  type McpTool,
  auditQuery,
  type DecisionResult,
  type OutcomeAnswer,
  type OutcomeResult,
  type ExportBundle,
  type ExportRuntime,
  type ExportTarget,
  exportPath,
  type GraphSmoke,
  type Health,
  type LimitChange,
  type InviteResult,
  type Me,
  type MembersList,
  type MyInvitation,
  type NavCounts,
  type NewApiKey,
  type RetireResult,
  type RunDetail,
  type RunFormData,
  type RunListPage,
  type RunListParams,
  type StartRun,
  type ShareResult,
  type SharesList,
  type SecuritySettings,
  type SkillDownloadRequest,
  type UsageOverview,
  type WorkspaceKeyState,
} from "./client";
import { goTo } from "@/lib/goTo";
import { HERE } from "@/lib/time";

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
    // A refusal is an answer (a suspended workspace, say): asking again would only delay it.
    retry: (n, e) => n < 1 && !(e instanceof ApiError && e.status === 403),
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

/** What is waiting, for the rail's badges; refreshed every 30 seconds. */
export function useNavCounts() {
  return useQuery({
    queryKey: ["nav-counts"],
    queryFn: () => api<NavCounts>("/nav-counts"),
    refetchInterval: 30_000,
  });
}

/**
 * Switch to another workspace ({ orgId }) or start one ({ name }). Everything cached
 * belonged to the previous workspace, so it is all fetched again.
 */
export function useWorkspace() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (change: { orgId: string } | { name: string }) =>
      api<{ ok: boolean; orgId?: string; name?: string }>("/workspace", {
        method: "POST",
        body: JSON.stringify("orgId" in change ? { orgId: change.orgId } : { action: "create", name: change.name, timezone: HERE }),
      }),
    onSuccess: () => qc.invalidateQueries(),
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

/**
 * One page of agents for the given filters. While a new page or filter loads, the
 * previous rows stay on screen. The summary and filter counts come separately
 * (useAgentListMeta), so paging does not recompute them.
 */
export function useAgentList(params: AgentListParams) {
  return useQuery({
    queryKey: ["agents", "list", params],
    queryFn: () => {
      const qs = new URLSearchParams({
        ...Object.fromEntries(Object.entries(params).map(([k, v]) => [k, String(v)])),
        meta: "0",
      });
      return api<AgentListPage>(`/agents/list?${qs}`);
    },
    placeholderData: keepPreviousData,
  });
}

/** The summary bar's numbers and the filter counts, across the whole workspace. */
export function useAgentListMeta() {
  return useQuery({
    queryKey: ["agents", "meta"],
    queryFn: () => api<AgentListPage>("/agents/list?pageSize=10"),
    staleTime: 30_000,
  });
}

/** What the quick look shows for one agent; fetched when it opens. */
export function useAgentSummary(id: string | null) {
  return useQuery({
    queryKey: ["agents", "summary", id],
    queryFn: () => api<AgentSummary>(`/agents/${id}/summary`),
    enabled: !!id,
  });
}

/** Retire an agent, or restore it. The list, its counts and any open quick look are re-read. */
export function useSetRetired() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, action }: { id: string; name: string; action: "retire" | "restore" }) =>
      api<RetireResult>(`/agents/${id}/retire`, { method: "POST", body: JSON.stringify({ action }) }),
    onSettled: () => qc.invalidateQueries({ queryKey: ["agents"] }),
  });
}

/** The export package for a target and runtime, as the export dialog previews it. */
export function useAgentExport(id: string, target: ExportTarget, runtime: ExportRuntime) {
  return useQuery({
    queryKey: ["agents", "export", id, target, runtime],
    queryFn: async () => (await api<{ bundle: ExportBundle }>(exportPath(id, target, runtime, "json"))).bundle,
    placeholderData: keepPreviousData,
    // A fresh access token is minted on each fetch; the preview need not chase it.
    staleTime: Infinity,
  });
}

/** Offer an agent to someone in another workspace. */
export function useShareAgent() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: { agentId: string; email: string; note: string }) =>
      api<ShareResult>("/shares", { method: "POST", body: JSON.stringify(body) }),
    onSuccess: () => qc.invalidateQueries({ queryKey: SHARES_KEY }),
  });
}

export const DELETE_AGENT_KEY = ["agents", "delete"] as const;

/** Delete an agent (with the password re-entered). The list and its counts are re-read. */
export function useDeleteAgent() {
  const qc = useQueryClient();
  return useMutation({
    mutationKey: DELETE_AGENT_KEY,
    mutationFn: ({ id, password }: { id: string; password: string }) =>
      api<{ ok: boolean; name: string }>(`/agents/${id}`, { method: "DELETE", body: JSON.stringify({ password }) }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["agents"] }),
  });
}

export const SHARES_KEY = ["shares"] as const;

/** What was sent to you and what this workspace sent, for the Shares page. */
export function useShares() {
  return useQuery({ queryKey: SHARES_KEY, queryFn: () => api<SharesList>("/shares") });
}

/** Accept or decline an offer sent to you. Accepting adds a draft agent, so the
 * agents, the shares and the rail's count are all read again. */
export function useDecideShare() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, action }: { id: string; action: "accept" | "decline" }) =>
      api<{ ok: boolean; status: string; agentId?: string }>(`/shares/${id}`, {
        method: "POST",
        body: JSON.stringify({ action }),
      }),
    onSettled: () =>
      Promise.all([
        qc.invalidateQueries({ queryKey: SHARES_KEY }),
        qc.invalidateQueries({ queryKey: ["nav-counts"] }),
        qc.invalidateQueries({ queryKey: ["agents"] }),
      ]),
  });
}

/** Withdraw an offer this workspace sent, while it is still waiting. */
export function useWithdrawShare() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api<{ ok: boolean }>(`/shares/${id}`, { method: "DELETE" }),
    onSettled: () => qc.invalidateQueries({ queryKey: SHARES_KEY }),
  });
}

export const APPROVALS_KEY = ["approvals"] as const;

/** Held actions: what is waiting (oldest first) or what was decided (the last 50). */
export function useApprovals(status: "pending" | "decided") {
  return useQuery({
    queryKey: [...APPROVALS_KEY, status],
    queryFn: () => api<ApprovalList>(`/approvals?status=${status}`),
  });
}

/** Approve or reject a held action. The run carries on, so the lists and the rail's counts are read again. */
export function useDecideApproval() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, decision, comment }: { id: string; decision: "approved" | "rejected"; comment: string }) =>
      api<DecisionResult>(`/approvals/${id}`, { method: "POST", body: JSON.stringify({ decision, comment }) }),
    onSettled: () =>
      Promise.all([
        qc.invalidateQueries({ queryKey: APPROVALS_KEY }),
        qc.invalidateQueries({ queryKey: ["nav-counts"] }),
      ]),
  });
}

/** Answers "Did this happen?" for a run stopped mid-action (app/engine/outcome_checks.py). */
export function useAnswerCheck() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, outcome, comment }: { id: string; outcome: OutcomeAnswer; comment: string }) =>
      api<OutcomeResult>(`/approvals/${id}`, { method: "POST", body: JSON.stringify({ outcome, comment }) }),
    onSettled: () =>
      Promise.all([
        qc.invalidateQueries({ queryKey: APPROVALS_KEY }),
        qc.invalidateQueries({ queryKey: ["nav-counts"] }),
      ]),
  });
}

/**
 * One page of runs with the summary. While a run on screen is still going, it is
 * read again every 5 seconds, so live runs stay live.
 */
export function useRunList(params: RunListParams) {
  return useQuery({
    queryKey: ["runs", "list", params],
    queryFn: () => {
      const qs = new URLSearchParams({
        ...Object.fromEntries(Object.entries(params).map(([k, v]) => [k, String(v)])),
        summary: "1",
      });
      return api<RunListPage>(`/runs/list?${qs}`);
    },
    placeholderData: keepPreviousData,
    refetchInterval: (q) => (q.state.data?.runs.some((r) => r.status === "running" && !r.stuck) ? 5000 : false),
  });
}

const SECURITY_KEY = ["security"] as const;

/** The workspace's security settings; only its owner and admins may read them. */
export function useSecurity(enabled: boolean) {
  return useQuery({ queryKey: SECURITY_KEY, queryFn: () => api<SecuritySettings>("/workspace/security"), enabled });
}

/** Changes only what is sent; the answer is all of it as it now stands. */
export function useSaveSecurity() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: Partial<SecuritySettings>) =>
      api<SecuritySettings>("/workspace/security", { method: "PUT", body: JSON.stringify(body) }),
    onSuccess: (now) => qc.setQueryData(SECURITY_KEY, now),
  });
}

export const MEMBERS_KEY = ["members"] as const;

/** Who is in the workspace, and (for the owner and admins) the invitations waiting. */
export function useMembers() {
  return useQuery({ queryKey: MEMBERS_KEY, queryFn: () => api<MembersList>("/members") });
}

/** Invite someone by email with a role. Nobody is added until they accept. */
export function useInviteMember() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: { email: string; role: string }) =>
      api<InviteResult>("/members", { method: "POST", body: JSON.stringify(body) }),
    onSettled: () => qc.invalidateQueries({ queryKey: MEMBERS_KEY }),
  });
}

/** Change someone's role (the owner only). */
export function useChangeRole() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, role }: { id: string; role: string }) =>
      api<{ ok: boolean; role: string }>(`/members/${id}`, { method: "PATCH", body: JSON.stringify({ role }) }),
    onSettled: () => qc.invalidateQueries({ queryKey: MEMBERS_KEY }),
  });
}

/** Remove someone from the workspace (the owner only). */
export function useRemoveMember() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api<{ ok: boolean }>(`/members/${id}`, { method: "DELETE" }),
    onSettled: () => qc.invalidateQueries({ queryKey: MEMBERS_KEY }),
  });
}

/** Withdraw an invitation that has not been accepted; its link stops working. */
export function useWithdrawInvitation() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api<{ ok: boolean }>(`/invitations/${id}`, { method: "DELETE" }),
    onSettled: () => qc.invalidateQueries({ queryKey: MEMBERS_KEY }),
  });
}

export const MY_INVITATIONS_KEY = ["invitations", "mine"] as const;

/** Invitations waiting for the signed-in person, shown across the top of every page. */
export function useMyInvitations() {
  return useQuery({
    queryKey: MY_INVITATIONS_KEY,
    queryFn: () => api<{ invitations: MyInvitation[] }>("/invitations"),
  });
}

/**
 * Accept or decline an invitation. Accepting joins that workspace and switches to it,
 * so, as when switching, everything is fetched again.
 */
export function useDecideInvitation() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, action }: { id: string; action: "accept" | "decline" }) =>
      api<{ ok: boolean; status: string; orgName?: string }>("/invitations", {
        method: "POST",
        body: JSON.stringify({ id, action }),
      }),
    onSettled: (data) =>
      data?.status === "accepted" ? qc.invalidateQueries() : qc.invalidateQueries({ queryKey: MY_INVITATIONS_KEY }),
  });
}

export const API_KEYS_KEY = ["api-keys"] as const;

/** The workspace's keys (never the keys themselves) and the agents a key may run. Admins only. */
export function useApiKeys(enabled = true) {
  return useQuery({ queryKey: API_KEYS_KEY, queryFn: () => api<ApiKeyList>("/api-keys"), enabled });
}

/** Create a key. `agentIds` null lets it run every agent. The answer is the only time the key is shown. */
export function useCreateApiKey() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: { name: string; agentIds: string[] | null }) =>
      api<NewApiKey>("/api-keys", { method: "POST", body: JSON.stringify(body) }),
    onSettled: () => qc.invalidateQueries({ queryKey: API_KEYS_KEY }),
  });
}

/** Revoke a key: calls with it fail from then on. */
export function useRevokeApiKey() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api<{ ok: boolean }>(`/api-keys/${id}`, { method: "DELETE" }),
    onSettled: () => qc.invalidateQueries({ queryKey: API_KEYS_KEY }),
  });
}

export const AUDIT_KEY = ["audit"] as const;

/**
 * The audit trail for some filters: the first page with the period's numbers, then
 * older pages on request ("Load older events"), each starting after the last.
 */
export function useAuditTrail(filters: AuditFilters) {
  return useInfiniteQuery({
    queryKey: [...AUDIT_KEY, "list", filters],
    initialPageParam: "",
    queryFn: ({ pageParam }) =>
      api<AuditPage>(
        `/audit?${auditQuery(filters)}${pageParam ? `&cursor=${encodeURIComponent(pageParam)}` : "&summary=1"}`,
      ),
    getNextPageParam: (last) => last.nextCursor ?? undefined,
    placeholderData: keepPreviousData,
  });
}

/** Everything recorded about one thing (an agent, a run...), newest first. */
export function useAuditHistory(entity: string, entityId: string | null) {
  return useQuery({
    queryKey: [...AUDIT_KEY, "history", entity, entityId],
    queryFn: () =>
      api<AuditPage>(
        `/audit?days=0&limit=120&entity=${encodeURIComponent(entity)}&entityId=${encodeURIComponent(entityId ?? "")}`,
      ),
    enabled: !!entityId,
  });
}

export const USAGE_KEY = ["usage"] as const;

/** The Usage & limits page's data; `days` is the daily chart's range. */
export function useUsage(days: number) {
  return useQuery({
    queryKey: [...USAGE_KEY, days],
    queryFn: () => api<UsageOverview>(`/usage?days=${days}`),
    placeholderData: keepPreviousData,
  });
}

/** Set a limit, or clear it by sending neither tokens nor dollars. */
export function useSaveLimit() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: LimitChange) =>
      api<{ ok: boolean; removed?: boolean }>("/usage/limits", { method: "PUT", body: JSON.stringify(body) }),
    onSettled: () => qc.invalidateQueries({ queryKey: USAGE_KEY }),
  });
}

export const CONNECTIONS_KEY = ["connections"] as const;

/** The kinds of connection agents can use, and what each asks for. They change only with a deploy. */
export function useConnectionTypes() {
  return useQuery({
    queryKey: [...CONNECTIONS_KEY, "types"],
    queryFn: () => api<ConnectionTypes>("/connections/types"),
    staleTime: Infinity,
  });
}

/** The workspace's connections, each with the agents attached. Secrets never come back. */
export function useConnections() {
  return useQuery({
    queryKey: [...CONNECTIONS_KEY, "list"],
    queryFn: async () => (await api<{ connections: Connection[] }>("/connections")).connections,
  });
}

/** A connection's history: who added, edited and tested it. Read again after each test. */
export function useConnectionActivity(id: string, lastTestAt?: string) {
  return useQuery({
    queryKey: [...CONNECTIONS_KEY, "activity", id, lastTestAt ?? ""],
    queryFn: async () => (await api<{ activity: ConnectionActivity[] }>(`/connections/${id}`)).activity,
  });
}

/** Add a connection, or edit one in place (an empty secret keeps the stored one). */
export function useSaveConnection() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, ...body }: { id?: string; name: string; kind: string; config: Record<string, unknown>; secret: string }) =>
      api<{ connection: Connection }>(id ? `/connections/${id}` : "/connections", {
        method: id ? "PATCH" : "POST",
        body: JSON.stringify(body),
      }),
    onSettled: () => qc.invalidateQueries({ queryKey: CONNECTIONS_KEY }),
  });
}

export function useRemoveConnection() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api<{ ok: boolean }>(`/connections/${id}`, { method: "DELETE" }),
    onSettled: () => qc.invalidateQueries({ queryKey: CONNECTIONS_KEY }),
  });
}

/** Test a connection. The result is kept on it, so the list is read again afterwards. */
export function useTestConnection() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api<{ ok: boolean; detail: string }>(`/connections/${id}`, { method: "POST" }),
    onSettled: () => qc.invalidateQueries({ queryKey: CONNECTIONS_KEY }),
  });
}

/** An MCP server's tools and your sign-in to it. `settings`: read again when they change. */
export function useMcpServer(id: string, settings: string) {
  return useQuery({
    queryKey: [...CONNECTIONS_KEY, id, "mcp", settings],
    queryFn: () => api<McpServer>(`/connections/${id}/mcp`),
  });
}

/** Ask the server what it offers now. */
export function useFindMcpTools(id: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api<McpFound>(`/connections/${id}/mcp/tools`, { method: "POST" }),
    onSettled: () => qc.invalidateQueries({ queryKey: CONNECTIONS_KEY }),
  });
}

/** Approve a tool, saying what it does, or block it (owner and admins). */
export function useRateMcpTool(connId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, ...body }: { id: string; status: "approved" | "blocked"; effect: McpEffect; repeatable: boolean; digest: string }) =>
      api<{ tool: McpTool }>(`/connections/${connId}/mcp/tools/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
    onSettled: () => qc.invalidateQueries({ queryKey: CONNECTIONS_KEY }),
  });
}

/** Leaves for the server's own sign-in page, which sends you back to Connections. */
export function useMcpSignIn(id: string) {
  return useMutation({
    mutationFn: () => api<{ url: string }>(`/connections/${id}/oauth`, { method: "POST" }),
    onSuccess: ({ url }) => goTo(url),
  });
}

export function useMcpSignOut(id: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api<{ ok: boolean }>(`/connections/${id}/oauth`, { method: "DELETE" }),
    onSettled: () => qc.invalidateQueries({ queryKey: CONNECTIONS_KEY }),
  });
}

/** The workspace AI key (owner and admins). Read again whenever the connections change. */
export function useWorkspaceAiKey(enabled: boolean) {
  return useQuery({
    queryKey: [...CONNECTIONS_KEY, "ai-key"],
    queryFn: () => api<WorkspaceKeyState>("/workspace/ai-key"),
    enabled,
  });
}

/** Choose the workspace AI key: tested first, saved only when it works. */
export function useSetWorkspaceAiKey() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (value: string) =>
      api<{ ok: boolean; value: string; test: { ok: boolean; detail: string } }>("/workspace/ai-key", {
        method: "PUT",
        body: JSON.stringify({ value }),
      }),
    onSettled: () => qc.invalidateQueries({ queryKey: [...CONNECTIONS_KEY, "ai-key"] }),
  });
}

export const SKILL_DOWNLOADS_KEY = ["skill-downloads"] as const;

/** Skill download requests for the owner and admins: waiting, or decided. */
export function useSkillDownloads(status: "pending" | "decided", enabled = true) {
  return useQuery({
    queryKey: [...SKILL_DOWNLOADS_KEY, status],
    queryFn: async () => (await api<{ requests: SkillDownloadRequest[] }>(`/skill-downloads?status=${status}`)).requests,
    enabled,
  });
}

/** Approve (one download, within 7 days, of the skill as it is now) or reject, with a note. */
export function useDecideSkillDownload() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, decision, note }: { id: string; decision: "approved" | "rejected"; note: string }) =>
      api<{ ok: boolean }>(`/skill-downloads/${id}`, { method: "POST", body: JSON.stringify({ decision, note }) }),
    onSettled: () =>
      Promise.all([
        qc.invalidateQueries({ queryKey: SKILL_DOWNLOADS_KEY }),
        qc.invalidateQueries({ queryKey: ["nav-counts"] }),
      ]),
  });
}

// ---- One run, and starting one ----------------------------------------------------

export const runKey = (id: string) => ["runs", "one", id] as const;

/** A run with its steps and held actions. The page keeps it live from the run's feed. */
export function useRun(id: string) {
  return useQuery({
    queryKey: runKey(id),
    queryFn: () => api<RunDetail>(`/runs/${encodeURIComponent(id)}`),
    retry: (n, e) => !(e instanceof ApiError && e.status === 404) && n < 2,
  });
}

/** Cancels a run: one waiting for a person ends at once, one being worked on stops before
 * its next step. What it already did is not undone. */
export function useCancelRun() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) =>
      api<{ status: string }>(`/runs/${encodeURIComponent(id)}/cancel`, { method: "POST", body: "{}" }),
    onSettled: (_r, _e, id) =>
      Promise.all([
        qc.invalidateQueries({ queryKey: runKey(id) }),
        qc.invalidateQueries({ queryKey: APPROVALS_KEY }),
        qc.invalidateQueries({ queryKey: ["nav-counts"] }),
      ]),
  });
}

/** What the run form asks for: the agent's inputs, from the version it will run. */
export function useRunForm(agentId: string) {
  return useQuery({
    queryKey: ["agents", agentId, "run-form"],
    queryFn: () => api<RunFormData>(`/agents/${encodeURIComponent(agentId)}/run-form`),
    retry: (n, e) => !(e instanceof ApiError && e.status === 404) && n < 2,
  });
}

export function useStartRun() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: StartRun) => api<{ runId: string }>("/runs", { method: "POST", body: JSON.stringify(body) }),
    onSettled: () => qc.invalidateQueries({ queryKey: ["nav-counts"] }),
  });
}
