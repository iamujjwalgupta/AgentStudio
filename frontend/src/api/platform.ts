import { createContext, useContext } from "react";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiError } from "./client";
import type { SupportRequest } from "./identity";

// The platform's administration (/api/platform). Every call but the first two carries a token given
// for typing the password again. It lives in this page's memory only (pages/platform/PlatformShell):
// not in a cookie or in storage, where a page shown from this site could use it.

export type PlatformMe = { id: string; name: string; email: string; hasWorkspace: boolean };
export type Opened = { token: string; until: string };

export type PlatformWorkspace = {
  id: string;
  name: string;
  createdAt: string;
  owner: { id: string; name: string; email: string } | null;
  suspendedAt: string | null;
  suspendedWhy: string | null;
  members: number;
  publishedAgents: number;
  runs30Days: number;
  spentThisMonth: number;
  ownLimit: number | null;
  limit: number | null;
  singleSignOn: "off" | "on" | "required";
  directory: boolean;
};

export type PlatformWorkspaces = {
  workspaces: PlatformWorkspace[];
  total: number;
  page: number;
  pageSize: number;
  counts: { workspaces: number; suspended: number; people: number; spent: number };
};

export type PlatformWorkspaceDetail = PlatformWorkspace & {
  people: { id: string; name: string; email: string; role: string; disabled: boolean }[];
  support: SupportRequest[];
  mayReadRuns: SupportRequest | null;
};

export type PlatformPerson = {
  id: string;
  name: string;
  email: string;
  createdAt: string;
  disabledAt: string | null;
  managedBy: string | null;
  platformAdmin: boolean;
  lastSeenAt: string | null;
  workspaces: { id: string; name: string; role: string }[];
};

export type Outside = { allow: "any" | "listed" | "off"; hosts: string[] };
export type PlatformPolicy = {
  signUps: "open" | "domains" | "invited";
  signUpDomains: string[];
  creators: "admins" | "platform";
  monthlyUsd: number | null;
  providers: string[] | null;
  models: string[];
  mcp: Outside;
  a2a: Outside;
};
export type PlatformPolicyPage = {
  policy: PlatformPolicy;
  providers: { id: string; label: string }[];
  installation: Record<"mcp" | "a2a", { off: boolean; hosts: string[] }>;
};

export type PlatformAdmins = {
  admins: { id: string; name: string; email: string; grantedBy: string; grantedAt: string }[];
  me: string;
};

export type PlatformEvent = {
  id: string;
  at: string;
  actor: string;
  action: string;
  workspace: { id: string; name: string } | null;
  detail: Record<string, unknown> | null;
};

/** Counts across every workspace, never whose. */
export type PlatformHealth = {
  now: Record<"running" | "stuck" | "interrupted" | "awaitingApproval" | "awaitingCheck" | "lateSchedules" | "openAlerts", number>;
  lastDay: Record<"started" | "completed" | "failed" | "failedIn" | "workspaces" | "notDelivered", number>;
  workers: Record<"schedules" | "recovery" | "reminders" | "alerts" | "tracing", boolean>;
  build: string;
};

export type SupportRunRow = {
  id: string;
  agent: string;
  status: string;
  started_at: string;
  ended_at: string | null;
  error: string | null;
  cost: number | null;
};
export type SupportRun = {
  run: SupportRunRow & { version: number | null; trigger: string | null; model: string | null; input: unknown; output: unknown };
  steps: { idx: number; kind: string; tool: string | null; title: string | null; status: string; input: unknown; output: unknown; duration_ms: number | null }[];
  approvals: { tool: string; status: string; payload: unknown; comment: string | null; created_at: string; decided_at: string | null }[];
};

export const PLATFORM_KEY = "platform";

/** 403 when the person is no administrator; answers even when no workspace of theirs opens. */
export function usePlatformMe(enabled = true) {
  return useQuery({
    queryKey: ["platform-me"],
    queryFn: async (): Promise<PlatformMe | null> => {
      try {
        return await api<PlatformMe>("/platform/me");
      } catch (e) {
        if (e instanceof ApiError && (e.status === 401 || e.status === 403)) return null;
        throw e;
      }
    },
    enabled,
    retry: false,
    staleTime: 60_000,
  });
}

export const enterPlatform = (password: string) =>
  api<Opened>("/platform/enter", { method: "POST", body: JSON.stringify({ password }) });

/** The open administration: who you are there, its token, and what to do when it closes. */
export const PlatformContext = createContext<{ me: PlatformMe; token: string; close: () => void } | null>(null);

export function usePlatform() {
  const open = useContext(PlatformContext);
  if (!open) throw new Error("Outside the platform pages");
  return open;
}

const HEADER = "x-platform-token";
const isClosed = (body: unknown) => (body as { code?: string } | null)?.code === "platform_closed";

function useCall() {
  const { token, close } = usePlatform();
  return async function call<T>(path: string, init: RequestInit = {}): Promise<T> {
    try {
      return await api<T>(`/platform${path}`, { ...init, headers: { [HEADER]: token } });
    } catch (e) {
      if (e instanceof ApiError && (e.status === 401 || isClosed(e.body))) close();
      throw e;
    }
  };
}

export function usePlatformGet<T>(path: string, enabled = true) {
  const call = useCall();
  return useQuery({
    queryKey: [PLATFORM_KEY, path],
    queryFn: () => call<T>(path),
    placeholderData: keepPreviousData,
    retry: false,
    enabled,
  });
}

export type PlatformChange = { method: "POST" | "PUT" | "PATCH" | "DELETE"; path: string; body?: unknown };

/** Any change. Everything shown is read again after it: a change shows in more than one place. */
export function usePlatformChange<T = unknown>() {
  const call = useCall();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ method, path, body }: PlatformChange) =>
      call<T>(path, { method, ...(body === undefined ? {} : { body: JSON.stringify(body) }) }),
    onSuccess: () => qc.invalidateQueries({ queryKey: [PLATFORM_KEY] }),
  });
}

/** The trail as a file. Fetched, not linked to: a link cannot carry the token. */
export function useDownloadTrail() {
  const { token, close } = usePlatform();
  return useMutation({
    mutationFn: async (query: string) => {
      const res = await fetch(`/api/platform/audit?${query}&format=csv`, { headers: { [HEADER]: token } });
      if (!res.ok) {
        const body: unknown = await res.json().catch(() => null);
        if (res.status === 401 || isClosed(body)) close();
        throw new Error("The trail could not be downloaded.");
      }
      const url = URL.createObjectURL(await res.blob());
      const a = document.createElement("a");
      a.href = url;
      a.download = "platform-audit-trail.csv";
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 10_000);
    },
  });
}
