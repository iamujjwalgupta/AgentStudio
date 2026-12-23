import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { goTo } from "@/lib/goTo";
import { api } from "./client";

// How people sign in: the workspace's identity provider and directory (its owner's page), leave for
// the platform's administrators to read runs, and a person's own sign-ins.

export type RoleGroups = { admin: string[]; builder: string[]; approver: string[] };

export type IdentitySettings = {
  signInName: string | null;
  issuer: string | null;
  clientId: string | null;
  hasSecret: boolean;
  enabled: boolean;
  required: boolean;
  trustEmail: boolean;
  letIn: "members" | "domains";
  domains: string[];
  defaultRole: "builder" | "approver";
  groupsClaim: string;
  roleGroups: RoleGroups;
};

export type LinkedAccount = { id: string; name: string; email: string; lastUsedAt: string | null };
export type ScimToken = {
  id: string;
  name: string;
  prefix: string;
  createdByName: string;
  createdAt: string;
  lastUsedAt: string | null;
};

export type WorkspaceIdentity = {
  available: boolean;
  settings: IdentitySettings;
  redirect: string;
  signInLink: string | null;
  linked: LinkedAccount[];
  directory: { address: string; tokens: ScimToken[] };
};

export type IdentityChange = Partial<Omit<IdentitySettings, "hasSecret">> & { clientSecret?: string };

export type SupportRequest = {
  id: string;
  status: "requested" | "approved" | "declined" | "ended" | "expired";
  reason: string;
  requestedBy: string;
  createdAt: string;
  decidedBy: string | null;
  decidedAt: string | null;
  expiresAt: string | null;
};

export type SupportAccess = { requests: SupportRequest[]; canDecide: boolean };

export type SignInSession = {
  id: string;
  current: boolean;
  method: "password" | "sso";
  everywhere: boolean;
  ip: string;
  userAgent: string;
  createdAt: string;
  lastSeenAt: string;
};

export type SignInOptions = { signUps: "open" | "domains" | "invited"; signUpDomains: string[] };

/** Leaves for a workspace's own sign-in page; `next` is where to come back to. */
export function startSso(name: string, next = "") {
  const q = new URLSearchParams({ name, ...(next ? { next } : {}) });
  goTo(`${window.location.origin}/api/auth/sso/start?${q}`);
}

/** Who may make an account without an invitation. Anyone, until the server says otherwise. */
export function useSignInOptions() {
  return useQuery({
    queryKey: ["sign-in-options"],
    queryFn: () => api<SignInOptions>("/auth/options"),
    retry: false,
    staleTime: 60_000,
  });
}

const IDENTITY_KEY = ["workspace-identity"] as const;
const SUPPORT_KEY = ["support-access"] as const;
const SESSIONS_KEY = ["my-sessions"] as const;

export function useWorkspaceIdentity(enabled: boolean) {
  return useQuery({ queryKey: IDENTITY_KEY, queryFn: () => api<WorkspaceIdentity>("/workspace/identity"), enabled });
}

/** Changes only what is sent; the answer is all of it as it now stands. */
export function useSaveIdentity() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: IdentityChange) =>
      api<WorkspaceIdentity>("/workspace/identity", { method: "PUT", body: JSON.stringify(body) }),
    onSuccess: (now) => qc.setQueryData(IDENTITY_KEY, now),
  });
}

export function useCheckProvider() {
  return useMutation({
    mutationFn: (issuer: string) =>
      api<{ ok: boolean; issuer: string }>("/workspace/identity/check", { method: "POST", body: JSON.stringify({ issuer }) }),
  });
}

/** Disconnects a linked account, or revokes a directory's token. */
export function useRemoveIdentityPart(part: "identity/links" | "scim-tokens") {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api<{ ok: boolean }>(`/workspace/${part}/${id}`, { method: "DELETE" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: IDENTITY_KEY }),
  });
}

/** The token is in this answer and never again. */
export function useCreateScimToken() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (name: string) =>
      api<{ id: string; token: string }>("/workspace/scim-tokens", { method: "POST", body: JSON.stringify({ name }) }),
    onSuccess: () => qc.invalidateQueries({ queryKey: IDENTITY_KEY }),
  });
}

export function useSupportAccess(enabled: boolean) {
  return useQuery({
    queryKey: SUPPORT_KEY,
    queryFn: () => api<SupportAccess>("/workspace/support-access"),
    enabled,
    retry: false,
    staleTime: 60_000,
  });
}

export function useDecideSupport() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, ...body }: { id: string; action: "approve" | "decline" | "end"; hours?: number }) =>
      api<SupportAccess>(`/workspace/support-access/${id}`, { method: "POST", body: JSON.stringify(body) }),
    onSuccess: (now) => qc.setQueryData(SUPPORT_KEY, now),
  });
}

export function useMySessions() {
  return useQuery({ queryKey: SESSIONS_KEY, queryFn: () => api<{ sessions: SignInSession[] }>("/account/sessions") });
}

/** Ends one of your sign-ins, or with no id every one but this. */
export function useEndSessions() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string | null) =>
      id
        ? api<{ ok: boolean }>(`/account/sessions/${id}`, { method: "DELETE" })
        : api<{ ok: boolean }>("/account/sessions/end-others", { method: "POST" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: SESSIONS_KEY }),
  });
}
