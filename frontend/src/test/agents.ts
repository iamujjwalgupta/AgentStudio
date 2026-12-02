/** Agent rows and a fake list endpoint, shared by the Agents page tests. */
import type { AgentListPage, AgentRow } from "@/api/client";
import { EMPTY_LIST } from "@/test/renderApp";

export const row = (over: Partial<AgentRow>): AgentRow => ({
  id: "a",
  name: "Agent",
  description: "",
  archetype: "analyst",
  status: "published",
  published_ver: 1,
  run_count: 0,
  domain: null,
  industry: null,
  process: null,
  process_name: null,
  next_run_at: null,
  schedule_caveat: "",
  last_run_at: null,
  last_run_status: null,
  pending_approvals: 0,
  owner_id: null,
  ...over,
});

export const AGENTS: AgentRow[] = [
  row({
    id: "a1", name: "Invoice matcher", description: "Matches invoices to POs",
    domain: "Automobile · P2P (Vendor Payment Excise)", industry: "Automobile", process: "P2P",
    process_name: "Vendor Payment Excise", next_run_at: "2026-12-03T09:00:00Z", run_count: 4,
    last_run_at: "2026-12-02T08:30:00Z", last_run_status: "completed", pending_approvals: 2,
  }),
  row({ id: "a2", name: "Close checker", archetype: "sentinel", domain: "Retail · R2R (Period Close)", industry: "Retail", process: "R2R" }),
  row({ id: "a3", name: "Board notes", archetype: "author", status: "draft", published_ver: null, domain: "financial close" }),
];

export const META: AgentListPage = {
  ...EMPTY_LIST,
  agents: [],
  total: 3,
  totalAll: 3,
  summary: { live: 2, drafts: 1, scheduled: 1, ranThisWeek: 1, awaiting: 1, retired: 0 },
  facets: {
    types: { analyst: 1, sentinel: 1, author: 1 },
    industries: [{ name: "Automobile", count: 1 }, { name: "Retail", count: 1 }],
    processes: [
      { code: "P2P", count: 1, live: 1, functions: ["Vendor Payment Excise"], industries: ["Automobile"] },
      { code: "R2R", count: 1, live: 1, functions: ["Period Close"], industries: ["Retail"] },
    ],
    otherProcess: 1,
  },
};

/** A fake list endpoint that filters and pages AGENTS the way the real one does (roughly). */
export function listApi(all: AgentRow[] = AGENTS, opts: { totalOverride?: number } = {}) {
  return {
    "GET /api/agents/list": (_init: RequestInit | undefined, url: URL) => {
      const p = url.searchParams;
      if (p.get("meta") !== "0") return { body: META };
      let rows = all;
      const status = p.get("status") ?? "all";
      if (status !== "all") rows = rows.filter((a) => a.status === status);
      const type = p.get("archetype") ?? "all";
      if (type !== "all") rows = rows.filter((a) => a.archetype === type);
      const q = (p.get("q") ?? "").toLowerCase();
      if (q) rows = rows.filter((a) => `${a.name} ${a.description} ${a.domain ?? ""}`.toLowerCase().includes(q));
      if (p.get("process")) rows = rows.filter((a) => a.process === p.get("process"));
      const pageSize = Number(p.get("pageSize")) || 25;
      const total = opts.totalOverride ?? rows.length;
      const page = Math.min(Number(p.get("page")) || 1, Math.max(1, Math.ceil(total / pageSize)));
      return { body: { agents: rows, total, totalAll: all.length, retiredCount: 0, page, pageSize } };
    },
  };
}
