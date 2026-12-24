import type { Impact } from "@/components/ApprovalImpact";
import type { RunOutput } from "@/components/RunFiles";
import type { Contract } from "@/lib/builder/output";
// A small typed fetch wrapper for /api. It will be replaced by a client generated
// from the backend's OpenAPI schema (/api/openapi.json) as endpoints move across.

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly body: unknown,
  ) {
    super(message);
  }
}

/**
 * Calls the API and returns the parsed JSON. Errors carry the server's message:
 * {"error": "..."} from the Next.js routes, {"detail": ...} from FastAPI.
 * `acceptStatuses` lists non-2xx statuses whose body is a normal answer (e.g. 503 from /health).
 */
export async function api<T>(path: string, init: RequestInit & { acceptStatuses?: number[] } = {}): Promise<T> {
  const { acceptStatuses = [], ...rest } = init;
  const res = await fetch(`/api${path}`, {
    ...rest,
    headers: { ...(rest.body ? { "content-type": "application/json" } : {}), ...rest.headers },
  });
  const body: unknown = await res.json().catch(() => null);
  if (res.ok || acceptStatuses.includes(res.status)) return body as T;
  const b = body as { error?: string; detail?: unknown } | null;
  const message =
    b?.error ?? (typeof b?.detail === "string" ? b.detail : null) ?? `The request failed (HTTP ${res.status}).`;
  throw new ApiError(message, res.status, body);
}

export type Health = { ok: boolean; db: boolean; build: string };

export type GraphSmoke = { reply: string; steps: string[]; trace_id: string | null; trace_url: string | null };

export type Permission =
  | "manage_members"
  | "publish_agents"
  | "create_workspace"
  | "decide_approvals"
  | "manage_connections"
  | "manage_apps";

export type Membership = {
  org_id: string;
  org_name: string;
  role: string;
  is_owner: boolean;
  /** Why it cannot be opened now: suspended, or it asks for its own sign-in (`sso` is that one's name). */
  blocked?: "suspended" | "sso";
  sso?: string;
};

/** The signed-in person, as GET /api/me returns them. */
export type Me = {
  id: string;
  email: string;
  name: string;
  org_id: string;
  org_name: string;
  role: string;
  is_owner: boolean;
  timezone: string;
  memberships: Membership[];
  permissions: Permission[];
  can_manage_members: boolean;
  can_publish: boolean;
  /** Runs the installation: may open the platform's own pages. */
  platform_admin?: boolean;
  signed_in_with?: "password" | "sso";
  /** Signed in through one workspace's provider: only that one opens. */
  limited?: boolean;
};

export type NavCounts = { approvals: number; shares: number; running: number };

// ---- Agents list (GET /api/agents/list): the same JSON as the Next.js app --------

export type AgentRow = {
  id: string;
  name: string;
  description: string;
  archetype: string;
  status: string;
  published_ver: number | null;
  run_count: number;
  domain: string | null;
  industry: string | null;
  process: string | null;
  process_name: string | null;
  next_run_at: string | null;
  schedule_caveat: string;
  last_run_at: string | null;
  last_run_status: string | null;
  pending_approvals: number;
  owner_id: string | null;
};

export type AgentListSummary = { live: number; drafts: number; scheduled: number; ranThisWeek: number; awaiting: number; retired: number };

export type AgentListFacets = {
  types: Record<string, number>;
  industries: { name: string; count: number }[];
  processes: { code: string; count: number; live: number; functions: string[]; industries: string[] }[];
  otherProcess: number;
};

export type AgentListPage = {
  agents: AgentRow[];
  total: number;
  totalAll: number;
  retiredCount: number;
  page: number;
  pageSize: number;
  summary?: AgentListSummary;
  facets?: AgentListFacets;
};

export type AgentListParams = {
  q: string;
  archetype: string;
  status: string;
  industry: string;
  process: string;
  flag: string;
  sort: string;
  page: number;
  pageSize: number;
};

// ---- One agent: the quick look and retire / restore ------------------------------

/** GET /api/agents/{id}/summary: the live version (or the draft) and recent runs. */
export type AgentSummary = {
  agent: {
    id: string;
    name: string;
    description: string;
    archetype: string;
    status: string;
    published_ver: number | null;
    next_run_at: string | null;
    schedule_caveat: string;
    owner_name: string | null;
    updated_at: string;
    domain: string | null;
    trigger: { type?: string; schedule?: string } | null;
    steps: number;
    inputs: string[];
  };
  /** gate is what actually happens: medium- and high-risk tools always wait for approval. */
  tools: { id: string; label: string; risk: string; gate: string }[];
  sources: { name: string; kind: string }[];
  skills: { label: string; status: string }[];
  runs: { id: string; status: string; trigger: string; started_at: string; ended_at: string | null; cost: number }[];
  runCount: number;
};

/** POST /api/agents/{id}/retire. A restore also says how its schedule was re-armed. */
export type RetireResult = {
  ok: boolean;
  status: string;
  schedule?: { schedule: unknown; caveat: string; next: string | null; description: string };
};

// ---- Export, share, delete -------------------------------------------------------

export type ExportTarget = "gcp" | "aws" | "azure" | "docker" | "python";
export type ExportRuntime = "container" | "serverless";
export type ExportFile = { path: string; language: string; description: string; content: string };

/** GET /api/agents/{id}/export?format=json: the package and what it does and needs. */
export type ExportBundle = {
  agentName: string;
  slug: string;
  version: number | null;
  target: ExportTarget;
  runtime: ExportRuntime;
  files: ExportFile[];
  requiredEnvVars: { key: string; description: string; hint: string; required: boolean }[];
  deployCommand: string;
  actions: { id: string; label: string; gate: string; works: boolean; note: string; env: string[] }[];
  skills: { label: string; included: boolean }[];
  notCarried: string[];
  call: { inputs: { key?: string; label?: string; required: boolean }[]; rateLimitRpm: number; dlp: boolean };
};

/** The export request's path under /api (format=json previews, format=zip downloads). */
export const exportPath = (id: string, target: ExportTarget, runtime: ExportRuntime, format: "json" | "zip") =>
  `/agents/${id}/export?target=${target}&runtime=${runtime}&format=${format}`;

export type ShareResult = { ok: boolean; id: string; to: { name: string; org: string } };

// ---- Shares (GET /api/shares) ----------------------------------------------------

export type ShareStatus = "pending" | "accepted" | "declined" | "revoked";

/** An agent sent to the signed-in person. `spec` is the snapshot that was sent. */
export type IncomingShare = {
  id: string;
  agent_name: string;
  spec: { purpose?: string; steps?: unknown[]; trigger?: { type?: string } } | null;
  note: string;
  status: ShareStatus;
  from_user_name: string;
  from_org_name: string;
  created_at: string;
  decided_at: string | null;
  accepted_agent_id: string | null;
  source_version: number | null;
  tool_labels: string[];
};

/** An agent this workspace sent. */
export type OutgoingShare = {
  id: string;
  agent_id: string;
  agent_name: string;
  note: string;
  status: ShareStatus;
  created_at: string;
  decided_at: string | null;
  source_version: number | null;
  to_email: string;
  to_name: string;
  to_org_name: string;
};

/** Both lists, and the workspace an accepted agent would land in (the one being viewed). */
export type SharesList = { incoming: IncomingShare[]; outgoing: OutgoingShare[]; workspace: string };

// ---- Approvals (GET /api/approvals) ----------------------------------------------

/** A held action. `canDecide` / `blocked` say whether the signed-in person may decide it, and why not. */
export type Approval = {
  id: string;
  run_id: string;
  agent_id: string;
  agent_name: string;
  tool: string;
  tool_label: string;
  tool_risk: "low" | "medium" | "high";
  payload: unknown;
  /** What it would do, worked out by the platform from the data (held database changes). */
  impact?: Impact | null;
  /** Text from outside the run had read before asking that tries to instruct the agent. */
  warnings?: { title: string; flags: string[] }[] | null;
  /** "outcome_check": a run stopped mid-action asks whether it happened (answered, never approved). */
  kind?: ApprovalKind;
  status: "pending" | "approved" | "rejected";
  comment: string | null;
  created_at: string;
  decided_at: string | null;
  started_by: string | null;
  started_by_name: string | null;
  decided_by_name: string | null;
  parent_run_id: string | null;
  parent_agent_name: string | null;
  run_input: string | null;
  run_status: string;
  self_approved: boolean | null;
  canDecide: boolean;
  blocked: string | null;
  selfWouldApprove: boolean;
};

export type ApprovalList = { approvals: Approval[]; canDecide: boolean };

/** What deciding returns: the action was carried out (or the agent told it was rejected) and the run carried on. */
export type DecisionResult = { ok: boolean; runId: string; selfApproved: boolean; resumeError: string | null };

export type ApprovalKind = "action" | "outcome_check";
export type OutcomeAnswer = "happened" | "did_not_happen" | "stop";
/** What answering an outcome check returns: the run carried on, ran the action again, or stopped. */
export type OutcomeResult = { ok: boolean; runId: string; outcome: OutcomeAnswer; resumeError: string | null };

// ---- Runs (GET /api/runs/list) -----------------------------------------------------

export type RunRow = {
  id: string;
  status: string;
  trigger: string;
  trigger_kind: string;
  started_at: string;
  ended_at: string | null;
  input: string;
  version: number | null;
  agent_id: string;
  agent_name: string;
  started_by_name: string | null;
  cost_usd: number;
  tokens: number;
  dry_run: boolean;
  parent_run_id: string | null;
  steps: number;
  waiting: number;
  stuck: boolean;
  review_status?: RunReview["status"] | null;
};

/** Whether a completed run's outputs agree with what it did (app/engine/review.py). */
export type RunReview = {
  status: "passed" | "needs_review";
  issues: { check: string; message: string }[];
  checked?: string[];
  at?: string;
};

export type RunSummary = {
  total: number;
  running: number;
  stuck: number;
  waiting: number;
  failed: number;
  rejected: number;
  completed: number;
  needs_review?: number;
  cancelled?: number;
  cost: number;
  avg_seconds: number;
  agents: { id: string; name: string; n: number }[];
};

export type RunListPage = {
  runs: RunRow[];
  total: number;
  page: number;
  pageSize: number;
  summary: RunSummary | null;
  timezone: string;
};

export type RunListParams = {
  q: string;
  status: string;
  trigger: string;
  agent: string;
  days: number;
  page: number;
  pageSize: number;
};

// ---- Members and invitations (/api/members, /api/invitations) -----------------------

export type Member = { id: string; email: string; name: string; role: string; created_at: string; is_owner: boolean };

export type Invitation = {
  id: string;
  email: string;
  role: string;
  status: string;
  invited_by_name: string;
  created_at: string;
  expires_at: string;
  expired: boolean;
};

// ---- Security settings (/api/workspace/security), for the owner and admins -----------------

export type MaskKind = "cards" | "credentials" | "national_ids" | "phones" | "emails";
export type SecuritySettings = {
  access: Record<"connections" | "apps", "admins" | "builders">;
  masking: Record<MaskKind, boolean>;
  /** After text that tries to instruct the agent: only addresses the run was given, or any. */
  urlsAfterWarning: "given" | "any";
};

export type MembersList = {
  members: Member[];
  /** Only for the owner and admins; never with their tokens. */
  invitations: Invitation[];
  canManageMembers: boolean;
  viewer: { id: string; isOwner: boolean; role: string };
  inviteDays: number;
};

export type InviteResult = {
  invitation: { id: string; email: string; role: string; expires_at: string };
  /** A path in the current (Next.js) app, where signing up through it happens. */
  link: string;
  hasAccount: boolean;
};

/** An invitation waiting for the signed-in person. */
export type MyInvitation = {
  id: string;
  role: string;
  created_at: string;
  expires_at: string;
  invited_by_name: string;
  org_name: string;
};

// ---- API keys (/api/api-keys) -------------------------------------------------------

export type ApiKeyRow = {
  id: string;
  name: string;
  /** The first characters, to tell keys apart; the key itself is never listed. */
  prefix: string;
  /** null: every agent in the workspace. */
  agent_ids: string[] | null;
  created_by_name: string;
  created_at: string;
  last_used_at: string | null;
  revoked_at: string | null;
  runs: number;
};

export type ApiKeyAgent = { id: string; name: string; status: string; published_ver: number | null };

export type ApiKeyList = { keys: ApiKeyRow[]; agents: ApiKeyAgent[] };

/** A new key: the only time `key` is ever sent. */
export type NewApiKey = { id: string; name: string; prefix: string; key: string; agentIds: string[] | null };

// ---- Audit trail (/api/audit) -------------------------------------------------------

export type AuditEvent = {
  id: string;
  at: string;
  actor_id: string | null;
  actor_name: string;
  action: string;
  entity: string;
  entity_id: string | null;
  detail: Record<string, unknown>;
  /** The name of what it was about, if known. */
  target: string | null;
  /** Where that can be opened, if it still exists: a path in this app. */
  href: string | null;
  destructive: boolean;
  security: boolean;
};

export type AuditSummary = {
  total: number;
  people: number;
  publishes: number;
  destructive: number;
  security: number;
  failedChecks: number;
  categories: Record<string, number>;
  actors: { key: string; name: string; count: number; system: boolean }[];
};

export type AuditPage = { events: AuditEvent[]; nextCursor: string | null; summary: AuditSummary | null; timezone: string };

export type AuditFilters = { q: string; category: string; actor: string; flag: string; days: number };

/** The query string for a filtered list, as the Next.js page builds it (days always). */
export function auditQuery(f: AuditFilters) {
  const sp = new URLSearchParams();
  if (f.q.trim()) sp.set("q", f.q.trim());
  if (f.category) sp.set("category", f.category);
  if (f.actor) sp.set("actor", f.actor);
  if (f.flag) sp.set("flag", f.flag);
  sp.set("days", String(f.days));
  return sp.toString();
}

// ---- Usage & limits (/api/usage) ----------------------------------------------------

export type ProviderId = "gemini" | "anthropic" | "openai" | "azure_openai" | "openai_compatible";

export const PROVIDER_NAME: Record<ProviderId, string> = {
  gemini: "Google Gemini",
  anthropic: "Anthropic (Claude)",
  openai: "OpenAI",
  azure_openai: "Azure OpenAI",
  openai_compatible: "OpenAI-compatible",
};

export type UsageLimit = {
  scope: "provider" | "agent";
  target: string;
  period: "month" | "day";
  max_tokens: number | null;
  max_usd: number | null;
  updated_by: string | null;
  updated_at: string | null;
  name: string;
  used: { tokens: number; usd: number };
  /** How far into the limit, 0-1+: the larger of the token and dollar shares. */
  share: number;
  resetsAt: string;
};

export type ProviderUsage = {
  provider: ProviderId;
  configured: boolean;
  calls: number;
  runs: number;
  input: number;
  output: number;
  cacheRead: number;
  cacheWrite: number;
  tokens: number;
  usd: number;
  projectedTokens: number;
  projectedUsd: number;
  cacheSavingsUsd: number;
  today: { tokens: number; usd: number };
};

export type UsageOverview = {
  monthStart: string;
  nextMonth: string;
  providers: ProviderUsage[];
  limits: UsageLimit[];
  /** The platform administrator's limit on the whole workspace, when there is one. */
  platformLimit?: { usd: number; used: number; resetsAt: string } | null;
  daily: { day: string; provider: ProviderId; input: number; output: number; cache: number; usd: number }[];
  byAgent: { id: string; name: string; status: string; tokens: number; usd: number; calls: number; runs: number }[];
  byFeature: { feature: string; label: string; tokens: number; usd: number; calls: number }[];
  byUser: { id: string | null; name: string; tokens: number; usd: number; calls: number }[];
  byModel: { provider: ProviderId; model: string; tokens: number; usd: number; calls: number }[];
  heaviestRuns: { id: string; agent_id: string | null; agent: string; status: string; started_at: string; tokens: number; usd: number }[];
  alerts: { scope: string; target: string; name: string; period: string; level: number; detail: string; at: string }[];
  agents: { id: string; name: string }[];
  canManage: boolean;
  timezone: string;
};

export type LimitChange = { scope: string; target: string; period: string; maxTokens: number | null; maxUsd: number | null };

// ---- Connections (/api/connections, /api/workspace/ai-key) --------------------------

export type FieldDef = {
  key: string;
  label: string;
  hint: string;
  optional?: boolean;
  kind?: "text" | "number" | "checkbox" | "select";
  options?: { value: string; label: string; fill?: Record<string, string> }[];
  /** Whether calls on the connection are safe to repeat: set by owners and admins only. */
  admin?: boolean;
  /** Asked for only while another setting has one of these values. */
  when?: Record<string, string[]>;
};

export type ConnectionType = {
  kind: string;
  label: string;
  group: "data" | "messaging" | "work" | "mcp" | "a2a" | "model";
  description: string;
  fields: FieldDef[];
  secret: { label: string; hint: string; optional?: boolean; when?: Record<string, string[]> };
  /** What the Test button says, when there is one. */
  test?: string;
};

export type ConnectionTypes = {
  groups: { id: ConnectionType["group"]; title: string; note: string }[];
  types: ConnectionType[];
  /** What each kind lets agents (or the platform) do. */
  powers: Record<string, string[]>;
  /** Kinds a workspace may have only one of (the main AI keys). */
  single: string[];
};

export type LastTest = { ok: boolean; detail: string; at: string; by?: string };

export type Connection = {
  id: string;
  name: string;
  kind: string;
  config: Record<string, any>;
  created_at: string;
  created_by_name: string | null;
  has_secret: boolean;
  used_by: { id: string; name: string; status: string }[];
};

export type ConnectionActivity = { action: string; actor_name: string; detail: unknown; at: string };

// ---- MCP servers (/api/connections/{id}/mcp, /api/connections/{id}/oauth) ------------

export type McpEffect = "read" | "write" | "destructive";

export type McpTool = {
  id: string;
  toolId: string;
  name: string;
  title: string;
  description: string;
  schema: Record<string, any>;
  annotations: Record<string, boolean>;
  /** Of the whole description: a decision is about exactly this one. */
  digest: string;
  status: "new" | "approved" | "blocked" | "changed";
  offered: boolean;
  effect: McpEffect | null;
  suggested: McpEffect;
  repeatable: boolean;
  /** What was approved, when the server has changed it since. */
  previous: { title: string; description: string; input_schema: unknown; annotations: unknown } | null;
  warnings: string[];
  ratedBy: string | null;
  ratedAt: string | null;
};

export type McpServer = {
  enabled: boolean;
  auth: "none" | "token" | "oauth";
  /** Your own, and nobody else's. The tokens never come here. */
  signIn: {
    scope: string | null;
    wanted_scope: string | null;
    expires_at: string | null;
    created_at: string;
    renews: boolean;
    ended: boolean | null;
  } | null;
  redirect: string | null;
  canRate: boolean;
  tools: McpTool[];
};

export type McpFound = { new: number; changed: number; gone: number; refused: { name: string; why: string }[]; tools: McpTool[] };

export type WorkspaceKeyOption = { value: string; provider: string; label: string; model: string };
export type WorkspaceKeyState = { value: string; broken: boolean; options: WorkspaceKeyOption[] };

// ---- Skill download requests (/api/skill-downloads) ---------------------------------

export type SkillDownloadRequest = {
  id: string;
  skill_id: string | null;
  skill_label: string;
  requested_by_name: string;
  reason: string;
  status: "pending" | "approved" | "rejected" | "downloaded" | "expired";
  created_at: string;
  decided_by_name: string | null;
  decided_at: string | null;
  decision_note: string | null;
  expires_at: string | null;
  downloaded_at: string | null;
  skill_status: string | null;
};

// ---- Apps (GET /api/apps): the same JSON as the Next.js app ----------------------

/** A web app, dashboard or agent front-end opened inside Agent Studio. */
export type EmbeddedApp = {
  id: string;
  org_id: string;
  name: string;
  description: string;
  url: string;
  category: string;
  icon: string;
  display_mode: string;
  /** "proxy" (via Agent Studio), "unrestricted" (direct), or sandbox flags. */
  permissions: string;
  position?: number;
  is_builtin?: boolean;
  created_by?: string | null;
  created_by_name?: string | null;
  created_at: string;
  updated_at: string;
};

export type AgentOption = { id: string; name: string; archetype?: string; description?: string };

// ---- One run (GET /api/runs/{id}), starting one (POST /api/runs) ------------------

export type RunStep = {
  id: string;
  idx: number;
  kind: string;
  tool: string | null;
  title: string;
  input: any;
  output: any;
  status: string;
  duration_ms: number;
  /** What was noticed in the text it brought in, in words; null when nothing was. */
  flags?: string[] | null;
};

/** A held action on a run's page: the approval row, with who may decide it. */
export type RunApproval = {
  id: string;
  tool: string;
  tool_label: string;
  tool_risk: "low" | "medium" | "high";
  payload: unknown;
  impact?: Impact | null;
  kind?: ApprovalKind;
  status: "pending" | "approved" | "rejected";
  comment: string | null;
  decided_at: string | null;
  decided_by_name: string | null;
  canDecide: boolean;
  blocked: string | null;
  selfWouldApprove: boolean;
};

export type RunDetail = {
  /** For the owner and admins, where the installation keeps traces. */
  traceId?: string;
  run: {
    id: string;
    agent_id: string;
    agent_name: string;
    status: string;
    stuck: boolean;
    trigger: string;
    dry_run: boolean;
    parent_run_id: string | null;
    chat_id: string | null;
    input: string;
    inputs: Record<string, unknown> | null;
    output: string | null;
    error: string | null;
    review?: RunReview | null;
    version: number | null;
    model: string | null;
    started_at: string;
    ended_at: string | null;
    started_by_name: string | null;
    input_tokens: number;
    output_tokens: number;
    cache_read_tokens: number;
    cache_write_tokens: number;
    cost_usd: string | number;
    /** Set once someone asked the run to stop (ADR-005 §2.7). */
    cancel_requested_at?: string | null;
    /** What it ran with. runtimeFallback: set to ADK, and run on Classic while ADK was off. */
    spec?: { runtime?: "classic" | "adk"; runtimeFallback?: boolean } | null;
  };
  steps: RunStep[];
  approvals: RunApproval[];
  parentRun: { id: string; agent_id: string; agent_name: string } | null;
  childRuns: {
    id: string;
    agent_id: string;
    agent_name: string;
    status: string;
    started_at: string;
    ended_at: string | null;
    input: string | null;
    /** The files it wrote: a team's own run writes none. */
    outputs?: RunOutput[];
  }[];
  /** The runs it started that it waits for: each is held for a person, or still at work. */
  waitingOn?: string[];
  deliverable: { id: string; spec: unknown; created_at: string } | null;
  /** The files the run wrote, documents first: its deliverables. */
  outputs?: RunOutput[];
  /** What the run was to hand back (app/domain/output.py); its main file is marked. */
  contract?: Contract;
};

/** A declared input of an agent, as the run form asks for it. */
export type RunInput = {
  key: string;
  label: string;
  hint: string;
  type: "text" | "longtext" | "number" | "date" | "choice" | "file";
  required: boolean;
  options?: string[];
  accept?: string[];
};

export type RunFormData = {
  agentId: string;
  agentName: string;
  spec: { purpose?: string };
  published: boolean;
  inputs: RunInput[];
};

export type StartRun = { agentId: string; values: Record<string, string>; input: string; dryRun: boolean; useDraft: boolean };

/** Uploads one file (multipart); the browser sets the content type. */
export async function uploadDocument(file: File): Promise<{ id: string; name: string; size_bytes: number }> {
  const fd = new FormData();
  fd.append("file", file);
  const res = await fetch("/api/documents", { method: "POST", body: fd });
  const body = (await res.json().catch(() => null)) as { document?: any; error?: string } | null;
  if (!res.ok || !body?.document) throw new ApiError(body?.error || `${file.name} could not be uploaded.`, res.status, body);
  return body.document;
}
