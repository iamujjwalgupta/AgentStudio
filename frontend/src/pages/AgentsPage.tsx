import { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import type { AgentListParams, AgentRow } from "@/api/client";
import { useAgentList, useAgentListMeta } from "@/api/queries";
import { LEGACY_APP_URL } from "@/app/AppShell";
import { useCurrentUser } from "@/app/RequireAuth";
import { ChatIcon, GridIcon, LayersIcon, ListIcon, OpenIcon } from "@/components/icons";
import { Pagination } from "@/components/Pagination";
import { DomainTags, pc } from "@/lib/domain";
import { formatWhen } from "@/lib/format";

/**
 * The Agents list: the summary bar, search and filters, list / grid / by-cycle views
 * and paging, as in the Next.js app, with the filters kept in the address so the
 * back button, refresh and shared links keep them.
 *
 * Opening an agent, chatting with it and its other actions still happen in the
 * current app (the builder has not moved yet); the links go there.
 */

const TYPES = ["analyst", "author", "operator", "sentinel"];
const PAGE_SIZES = [10, 25, 50, 100];
const DEFAULTS: AgentListParams = {
  q: "",
  archetype: "all",
  status: "all",
  industry: "",
  process: "",
  flag: "",
  sort: "updated",
  page: 1,
  pageSize: 25,
};
type View = "list" | "grid" | "process";
const VIEW_KEY = "agent-studio.agents.view";

const cap = (s: string) => (s ? s[0]!.toUpperCase() + s.slice(1) : s);
const legacy = (path: string) => `${LEGACY_APP_URL}${path}`;

const statusOf = (a: { status: string; published_ver: number | null }) =>
  a.status === "retired"
    ? { cls: "grey", label: "Retired" }
    : a.status === "published"
      ? { cls: "green", label: `v${a.published_ver} live` }
      : { cls: "grey", label: "Draft" };

const RUN_STATE: Record<string, { label: string; cls: string }> = {
  completed: { label: "Succeeded", cls: "ok" },
  failed: { label: "Failed", cls: "bad" },
  rejected: { label: "Finished without a rejected action", cls: "bad" },
  running: { label: "Running", cls: "live" },
  awaiting_approval: { label: "Waiting for approval", cls: "wait" },
};

const FLAG_LABEL: Record<string, string> = { scheduled: "Scheduled", recent: "Ran this week", awaiting: "Waiting for approval" };
const STATUS_LABEL: Record<string, string> = { published: "Live", draft: "Drafts", retired: "Retired" };

/** Filters from the address, with defaults; changing any filter goes back to page 1. */
function useListParams(): [AgentListParams, (patch: Partial<AgentListParams>) => void] {
  const [sp, setSp] = useSearchParams();
  const params: AgentListParams = {
    q: sp.get("q") ?? DEFAULTS.q,
    archetype: sp.get("archetype") ?? DEFAULTS.archetype,
    status: sp.get("status") ?? DEFAULTS.status,
    industry: sp.get("industry") ?? DEFAULTS.industry,
    process: sp.get("process") ?? DEFAULTS.process,
    flag: sp.get("flag") ?? DEFAULTS.flag,
    sort: sp.get("sort") ?? DEFAULTS.sort,
    page: Math.max(1, Number(sp.get("page")) || 1),
    pageSize: PAGE_SIZES.includes(Number(sp.get("pageSize"))) ? Number(sp.get("pageSize")) : DEFAULTS.pageSize,
  };
  const update = (patch: Partial<AgentListParams>) => {
    const next: AgentListParams = { ...params, ...patch };
    if (!("page" in patch)) next.page = 1;
    const out = new URLSearchParams();
    for (const [k, v] of Object.entries(next)) {
      if (v !== DEFAULTS[k as keyof AgentListParams]) out.set(k, String(v));
    }
    setSp(out, { replace: !("page" in patch) });
  };
  return [params, update];
}

export function AgentsPage() {
  const me = useCurrentUser();
  const [params, update] = useListParams();
  const meta = useAgentListMeta();
  const list = useAgentList(params);
  const [term, setTerm] = useState(params.q);
  const [view, setView] = useState<View>(() => {
    try {
      const saved = localStorage.getItem(VIEW_KEY);
      return saved === "grid" || saved === "process" ? saved : "list";
    } catch {
      return "list";
    }
  });

  // Typing searches a moment after the last key, not on every key.
  useEffect(() => {
    const t = setTimeout(() => {
      if (term.trim() !== params.q) update({ q: term.trim() });
    }, 250);
    return () => clearTimeout(t);
    // Only the typed text starts a search.
  }, [term]);
  // The address can change the search too (back button).
  useEffect(() => setTerm(params.q), [params.q]);

  const choose = (v: View) => {
    setView(v);
    try {
      localStorage.setItem(VIEW_KEY, v);
    } catch {
      /* private window: the choice lasts this visit */
    }
  };

  const summary = meta.data?.summary;
  const facets = meta.data?.facets;
  const data = list.data;
  const loading = list.isFetching;

  type Shortcut = "live" | "drafts" | "scheduled" | "recent" | "awaiting" | "retired";
  const active: Shortcut | null =
    params.flag === "scheduled" ? "scheduled"
      : params.flag === "recent" ? "recent"
        : params.flag === "awaiting" ? "awaiting"
          : params.status === "published" ? "live"
            : params.status === "draft" ? "drafts"
              : params.status === "retired" ? "retired"
                : null;
  const shortcut = (s: Shortcut) => {
    if (active === s) return update({ status: "all", flag: "" });
    const map: Record<Shortcut, [string, string]> = {
      live: ["published", ""],
      drafts: ["draft", ""],
      scheduled: ["all", "scheduled"],
      recent: ["all", "recent"],
      awaiting: ["all", "awaiting"],
      retired: ["retired", ""],
    };
    update({ status: map[s][0], flag: map[s][1] });
    if (view === "process") choose("list");
  };
  const clearAll = () => {
    setTerm("");
    update({ q: "", archetype: "all", status: "all", industry: "", process: "", flag: "" });
  };

  const chips: { label: string; clear: () => void }[] = [
    ...(params.q ? [{ label: `“${params.q}”`, clear: () => { setTerm(""); update({ q: "" }); } }] : []),
    ...(params.archetype !== "all" ? [{ label: cap(params.archetype), clear: () => update({ archetype: "all" }) }] : []),
    ...(params.industry ? [{ label: params.industry, clear: () => update({ industry: "" }) }] : []),
    ...(params.process ? [{ label: params.process === "other" ? "Other cycles" : params.process, clear: () => update({ process: "" }) }] : []),
    ...(params.status !== "all" ? [{ label: STATUS_LABEL[params.status] ?? params.status, clear: () => update({ status: "all" }) }] : []),
    ...(params.flag ? [{ label: FLAG_LABEL[params.flag] ?? params.flag, clear: () => update({ flag: "" }) }] : []),
  ];

  const header = (
    <header className="page-head">
      <div>
        <div className="eyebrow">Agent Studio</div>
        <h1>Agents</h1>
        <p className="sub" style={{ maxWidth: "none" }}>
          Describe work in plain language. Publish it as an agent that runs with the tools you grant it.
        </p>
      </div>
      <div className="ag-head-actions">
        <a className="btn btn-ghost" href={legacy("/sandbox")}>
          Import an agent
        </a>
        <a className="btn btn-primary" href={legacy("/agents/new")}>
          New agent
        </a>
      </div>
    </header>
  );

  if (meta.isError || (list.isError && !data)) {
    const err = (meta.error ?? list.error)!;
    return (
      <div className="page">
        {header}
        <div className="error" role="alert">
          Agents could not be loaded: {err.message}{" "}
          <button className="link-btn" onClick={() => { meta.refetch(); list.refetch(); }}>
            Try again
          </button>
        </div>
      </div>
    );
  }

  if (meta.data && meta.data.totalAll === 0) {
    return (
      <div className="page">
        {header}
        <div className="empty">
          <h3>Nothing here yet</h3>
          <p>Start with something you do every week. Describe it once and it runs on its own.</p>
          <a className="btn btn-primary" href={legacy("/agents/new")}>
            New agent
          </a>
        </div>
      </div>
    );
  }

  const total = data?.total ?? 0;
  const totalPages = Math.max(1, Math.ceil(total / params.pageSize));
  const typeTotal = TYPES.reduce((n, t) => n + (facets?.types[t] ?? 0), 0);
  const shortcuts: { key: Shortcut; label: string; value: number; tone?: string }[] = summary
    ? [
        { key: "live", label: "Live", value: summary.live, tone: "ok" },
        { key: "drafts", label: "Drafts", value: summary.drafts },
        { key: "scheduled", label: "Scheduled", value: summary.scheduled },
        { key: "recent", label: "Ran this week", value: summary.ranThisWeek },
        { key: "awaiting", label: "Waiting for approval", value: summary.awaiting, tone: summary.awaiting ? "warn" : undefined },
        ...(summary.retired ? [{ key: "retired" as Shortcut, label: "Retired", value: summary.retired }] : []),
      ]
    : [];

  return (
    <div className="page">
      {header}

      <div className="al-summary" role="group" aria-label="Agent summary">
        {shortcuts.map((s) => (
          <button
            key={s.key}
            className={`al-stat ${s.tone ?? ""} ${active === s.key ? "on" : ""}`}
            onClick={() => shortcut(s.key)}
            aria-pressed={active === s.key}
            title={active === s.key ? "Show all again" : `Show ${s.label.toLowerCase()}`}
          >
            <span className="v">{s.value}</span>
            <span className="l">{s.label}</span>
          </button>
        ))}
      </div>

      <div className="al-toolbar">
        <div className="al-toolbar-row">
          <input
            className="input search al-search"
            value={term}
            placeholder="Search by name, description or domain"
            onChange={(e) => setTerm(e.target.value)}
            aria-label="Search agents"
          />
          <select className="select-sm" value={params.industry} onChange={(e) => update({ industry: e.target.value })} aria-label="Industry">
            <option value="">All industries</option>
            {facets?.industries.map((i) => (
              <option key={i.name} value={i.name}>
                {i.name} ({i.count})
              </option>
            ))}
          </select>
          <select
            className="select-sm"
            value={params.process}
            onChange={(e) => {
              update({ process: e.target.value });
              if (view === "process" && e.target.value) choose("list");
            }}
            aria-label="Cycle"
          >
            <option value="">All cycles</option>
            {facets?.processes.map((p) => (
              <option key={p.code} value={p.code}>
                {p.code} ({p.count})
              </option>
            ))}
            {!!facets?.otherProcess && <option value="other">Other ({facets.otherProcess})</option>}
          </select>
          <button
            type="button"
            className={`al-cycle-btn ${view === "process" ? "on" : ""}`}
            onClick={() => choose(view === "process" ? "list" : "process")}
            aria-pressed={view === "process"}
            title={view === "process" ? "Back to the list of agents" : "See agents grouped into their cycles (O2C, P2P, R2R…)"}
          >
            <LayersIcon size={14} /> {view === "process" ? "Close cycles" : "Browse by cycle"}
          </button>
          <select className="select-sm" value={params.status} onChange={(e) => update({ status: e.target.value })} aria-label="Status">
            <option value="all">All (incl. retired)</option>
            <option value="published">Live</option>
            <option value="draft">Drafts</option>
            <option value="retired">Retired{meta.data?.retiredCount ? ` (${meta.data.retiredCount})` : ""}</option>
          </select>
          <select className="select-sm" value={params.sort} onChange={(e) => update({ sort: e.target.value })} aria-label="Sort">
            <option value="updated">Recently updated</option>
            <option value="lastrun">Last run</option>
            <option value="name">Name</option>
            <option value="runs">Most runs</option>
            <option value="domain">Domain</option>
          </select>
          <div className="seg" role="group" aria-label="Layout">
            {(["list", "grid"] as View[]).map((v) => (
              <button
                key={v}
                className={`seg-opt icon ${view === v ? "on" : ""}`}
                onClick={() => choose(v)}
                aria-pressed={view === v}
                aria-label={v === "list" ? "List" : "Grid"}
                title={v === "list" ? "List" : "Grid"}
              >
                {v === "list" ? <ListIcon size={16} /> : <GridIcon size={16} />}
              </button>
            ))}
          </div>
        </div>
        <div className="al-toolbar-row">
          <div className="chips">
            <button className={`chip ${params.archetype === "all" ? "on" : ""}`} onClick={() => update({ archetype: "all" })}>
              All types <span className="al-n">{typeTotal}</span>
            </button>
            {TYPES.map((t) => (
              <button key={t} className={`chip ${params.archetype === t ? "on" : ""}`} onClick={() => update({ archetype: t })}>
                {cap(t)} <span className="al-n">{facets?.types[t] ?? 0}</span>
              </button>
            ))}
          </div>
          <span className="al-count" aria-live="polite">
            {view !== "process" && data && (
              <>
                {total} {total === 1 ? "agent" : "agents"}
                {chips.length > 0 && <span className="dim"> of {data.totalAll}</span>}
                {totalPages > 1 && (
                  <span className="dim">
                    {" "}
                    · page {data.page} of {totalPages}
                  </span>
                )}
              </>
            )}
            {loading && <span className="spin" style={{ marginLeft: 8 }} aria-label="Loading" />}
          </span>
        </div>
        {chips.length > 0 && (
          <div className="al-active">
            {chips.map((c) => (
              <button key={c.label} className="al-chip" onClick={c.clear} aria-label={`Remove filter ${c.label}`}>
                {c.label} <span aria-hidden="true">×</span>
              </button>
            ))}
            <button className="link-btn" onClick={clearAll}>
              Clear all
            </button>
          </div>
        )}
      </div>

      {view === "process" ? (
        <div className="al-procs">
          {facets?.processes.map((p) => (
            <button
              key={p.code}
              className="al-proc-tile"
              style={pc(p.code)}
              onClick={() => {
                update({ process: p.code });
                choose("list");
              }}
              title={`Show the ${p.count} ${p.code} agents`}
            >
              <div className="al-proc-head">
                <span className="al-proc-code">{p.code}</span>
                <span className="al-proc-n">{p.count}</span>
              </div>
              <div className="al-proc-live">{p.live} live</div>
              <div className="al-proc-fns">{p.functions.slice(0, 3).join(" · ") || "—"}</div>
              <div className="al-proc-inds">{p.industries.join(", ")}</div>
            </button>
          ))}
          {!!facets?.otherProcess && (
            <button
              className="al-proc-tile"
              style={pc(null)}
              onClick={() => {
                update({ process: "other" });
                choose("list");
              }}
            >
              <div className="al-proc-head">
                <span className="al-proc-code">Other</span>
                <span className="al-proc-n">{facets.otherProcess}</span>
              </div>
              <div className="al-proc-fns">Agents whose domain names a function rather than a cycle code</div>
            </button>
          )}
        </div>
      ) : !data ? (
        <div className="al-table" role="table" aria-busy="true">
          <Head />
          {Array.from({ length: 6 }, (_, i) => (
            <div key={i} className="al-row al-skel" aria-hidden="true">
              <div>
                <span className="al-bar w60" />
                <span className="al-bar w90 thin" />
              </div>
              <div><span className="al-bar w40" /></div>
              <div><span className="al-bar w30" /></div>
              <div><span className="al-bar w40" /></div>
              <div><span className="al-bar w50" /></div>
              <div />
            </div>
          ))}
        </div>
      ) : total === 0 ? (
        <div className="empty">
          <h3>Nothing matches</h3>
          <p>No agent matches those filters. Widen the search or clear them.</p>
          <button className="btn mt-s" onClick={clearAll}>
            Clear all filters
          </button>
        </div>
      ) : view === "list" ? (
        <div className="al-table" role="table" aria-busy={loading}>
          <Head />
          {data.agents.map((a) => {
            const s = statusOf(a);
            return (
              <div key={a.id} className={`al-row ${a.status === "retired" ? "is-retired" : ""}`} role="row">
                <div className="al-main">
                  <a href={legacy(`/agents/${a.id}`)} className="al-name" title={a.name}>
                    {a.name}
                  </a>
                  <div className="al-desc" title={a.description || undefined}>
                    {a.description || "No description yet"}
                  </div>
                </div>
                <div>
                  <DomainTags a={a} />
                </div>
                <div>
                  <span className="al-type">{cap(a.archetype)}</span>
                </div>
                <div>
                  <span className={`pill ${s.cls}`}>{s.label}</span>
                  <Waiting a={a} />
                  {a.next_run_at && a.status === "published" && (
                    <div className="al-small dim" title={a.schedule_caveat || undefined}>
                      next {formatWhen(a.next_run_at, me.timezone)}
                    </div>
                  )}
                </div>
                <div>
                  <LastRun a={a} tz={me.timezone} />
                </div>
                <Actions a={a} />
              </div>
            );
          })}
        </div>
      ) : (
        <div className="al-cards">
          {data.agents.map((a) => {
            const s = statusOf(a);
            return (
              <div key={a.id} className={`al-card ${a.status === "retired" ? "is-retired" : ""}`} style={pc(a.process)}>
                <div className="al-card-head">
                  <DomainTags a={a} />
                  <span className={`pill ${s.cls}`}>{s.label}</span>
                </div>
                <a href={legacy(`/agents/${a.id}`)} className="al-card-name" title={a.name}>
                  {a.name}
                </a>
                <p className="al-card-desc" title={a.description || undefined}>
                  {a.description || "No description yet"}
                </p>
                <div className="al-card-meta">
                  <span className="al-type">{cap(a.archetype)}</span>
                  <LastRun a={a} tz={me.timezone} />
                </div>
                <div className="al-card-foot">
                  {a.pending_approvals > 0 ? (
                    <Waiting a={a} />
                  ) : a.next_run_at && a.status === "published" ? (
                    <span className="al-small dim">next {formatWhen(a.next_run_at, me.timezone)}</span>
                  ) : (
                    <span />
                  )}
                  <Actions a={a} />
                </div>
              </div>
            );
          })}
        </div>
      )}

      {view !== "process" && data && total > 0 && (
        <Pagination
          currentPage={data.page}
          totalItems={total}
          pageSize={params.pageSize}
          onPageChange={(page) => update({ page })}
          onPageSizeChange={(pageSize) => update({ pageSize })}
          pageSizeOptions={PAGE_SIZES}
          itemLabel="agent"
          itemLabelPlural="agents"
        />
      )}
    </div>
  );
}

function Head() {
  return (
    <div className="al-row al-head" role="row">
      <div>Agent</div>
      <div>Domain</div>
      <div>Type</div>
      <div>Status</div>
      <div>Last run</div>
      <div />
    </div>
  );
}

function Waiting({ a }: { a: AgentRow }) {
  if (a.pending_approvals <= 0) return null;
  return (
    <a href={legacy("/approvals")} className="al-waiting" title="Waiting for approval (opens in the current app)">
      {a.pending_approvals} waiting
    </a>
  );
}

function LastRun({ a, tz }: { a: AgentRow; tz: string }) {
  if (!a.last_run_at) return null;
  const s = RUN_STATE[a.last_run_status ?? ""] ?? { label: a.last_run_status ?? "", cls: "" };
  return (
    <span className="al-lastrun" title={`${s.label} · ${a.run_count} ${a.run_count === 1 ? "run" : "runs"} in total`}>
      <span className={`al-dot ${s.cls}`} />
      <span className="al-small">{formatWhen(a.last_run_at, tz)}</span>
    </span>
  );
}

/** Chat and open: both in the current app for now. */
function Actions({ a }: { a: AgentRow }) {
  return (
    <div className="al-actions">
      {a.status !== "retired" && (
        <a href={legacy(`/agents/${a.id}/chat`)} className="btn sm al-run" title={`Talk to ${a.name}`}>
          <ChatIcon /> Chat
        </a>
      )}
      <a href={legacy(`/agents/${a.id}`)} className="icon-act" aria-label={`Open ${a.name}`} title="Open in the builder (current app)">
        <OpenIcon />
      </a>
    </div>
  );
}
