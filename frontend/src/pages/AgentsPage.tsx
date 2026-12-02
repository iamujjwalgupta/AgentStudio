import { useIsMutating } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import type { AgentListParams, AgentRow, Me } from "@/api/client";
import { DELETE_AGENT_KEY, useAgentList, useAgentListMeta, useSetRetired } from "@/api/queries";
import { useCurrentUser } from "@/app/RequireAuth";
import { DeleteAgentDialog, ShareAgentDialog } from "@/components/AgentDialogs";
import { AgentQuickLook } from "@/components/AgentQuickLook";
import { ExportAgentDialog } from "@/components/ExportAgentDialog";
import {
  ArchiveIcon,
  ChatIcon,
  ExportIcon,
  EyeIcon,
  GridIcon,
  LayersIcon,
  ListIcon,
  MoreIcon,
  RestoreIcon,
  ShareIcon,
  TrashIcon,
} from "@/components/icons";
import { Pagination } from "@/components/Pagination";
import { canDeleteAgent, deleteDeniedReason } from "@/lib/agentPerms";
import { cap, legacy, RUN_STATE, statusOf } from "@/lib/agents";
import { DomainTags, pc } from "@/lib/domain";
import { formatWhen } from "@/lib/format";

/**
 * The Agents list: the summary bar, search and filters, list / grid / by-cycle views
 * and paging, as in the Next.js app, with the filters kept in the address so the
 * back button, refresh and shared links keep them.
 *
 * A row opens a quick look; the row menu retires or restores, exports, shares or
 * deletes the agent. Opening the builder and chatting still happen in the current
 * app, which has not moved yet; the links go there.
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
  const [peekId, setPeekId] = useState<string | null>(null);
  const [menuFor, setMenuFor] = useState<string | null>(null);
  const [confirming, setConfirming] = useState<AgentRow | null>(null);
  const [exporting, setExporting] = useState<AgentRow | null>(null);
  const [sharing, setSharing] = useState<AgentRow | null>(null);
  const [deleting, setDeleting] = useState<AgentRow | null>(null);
  const [notice, setNotice] = useState("");
  const setRetired = useSetRetired();
  // A deletion under way is not abandoned by Escape (the dialog runs it).
  const deleteInFlight = useIsMutating({ mutationKey: DELETE_AGENT_KEY }) > 0;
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

  // A click anywhere else closes the row menu.
  useEffect(() => {
    if (!menuFor) return;
    const close = () => setMenuFor(null);
    window.addEventListener("click", close);
    return () => window.removeEventListener("click", close);
  }, [menuFor]);

  // Escape closes the innermost thing that is open.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      if (deleting) {
        if (!deleteInFlight) setDeleting(null);
      } else if (sharing) setSharing(null);
      else if (exporting) setExporting(null);
      else if (confirming) setConfirming(null);
      else if (menuFor) setMenuFor(null);
      else if (peekId) setPeekId(null);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  /** Retire (after the confirm dialog) or restore. The outcome is shown above the list. */
  const runRetire = (a: AgentRow, action: "retire" | "restore") => {
    setMenuFor(null);
    setNotice("");
    setRetired.reset();
    setRetired.mutate(
      { id: a.id, name: a.name, action },
      {
        onSuccess: (r) => {
          setConfirming(null);
          if (action === "retire") {
            setNotice(`Retired “${a.name}”. It no longer runs; its versions, runs and approvals are kept.`);
            return;
          }
          const back = r.status === "published" ? "is live again" : "is back as a draft";
          const sched = r.schedule?.next
            ? ` Next run ${formatWhen(r.schedule.next, me.timezone)} (${r.schedule.description}).`
            : "";
          const caveat = r.schedule?.caveat ? ` Note: ${r.schedule.caveat}.` : "";
          setNotice(`Restored “${a.name}”: it ${back}.${sched}${caveat}`);
        },
      },
    );
  };
  const askRetire = (a: AgentRow) => {
    setMenuFor(null);
    setRetired.reset();
    setConfirming(a);
  };
  // Clicks on links and buttons inside a row keep their own meaning.
  const openPeek = (e: React.MouseEvent, a: AgentRow) => {
    if ((e.target as HTMLElement).closest("a, button")) return;
    setPeekId(a.id);
  };
  const actionProps = {
    me,
    menuFor,
    working: setRetired.isPending ? setRetired.variables?.id : undefined,
    onPeek: (a: AgentRow) => setPeekId(a.id),
    onMenu: (a: AgentRow) => setMenuFor(menuFor === a.id ? null : a.id),
    onRetire: askRetire,
    onRestore: (a: AgentRow) => runRetire(a, "restore"),
    onExport: (a: AgentRow) => {
      setMenuFor(null);
      setExporting(a);
    },
    onShare: (a: AgentRow) => {
      setMenuFor(null);
      setSharing(a);
    },
    onDelete: (a: AgentRow) => {
      setMenuFor(null);
      setDeleting(a);
    },
  };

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

      {notice && (
        <div className="ok-note" role="status" style={{ marginBottom: 12, display: "flex", alignItems: "center", gap: 10 }}>
          <span style={{ flex: 1 }}>{notice}</span>
          <button className="link-btn" onClick={() => setNotice("")}>
            Dismiss
          </button>
        </div>
      )}
      {setRetired.isError && !confirming && (
        <div className="error" role="alert" style={{ marginBottom: 12 }}>
          {setRetired.error.message}
        </div>
      )}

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
              <div
                key={a.id}
                className={`al-row ${a.status === "retired" ? "is-retired" : ""} ${peekId === a.id ? "peeked" : ""}`}
                role="row"
                onClick={(e) => openPeek(e, a)}
              >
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
                <Actions a={a} {...actionProps} />
              </div>
            );
          })}
        </div>
      ) : (
        <div className="al-cards">
          {data.agents.map((a) => {
            const s = statusOf(a);
            return (
              <div
                key={a.id}
                className={`al-card ${a.status === "retired" ? "is-retired" : ""}`}
                style={pc(a.process)}
                onClick={(e) => openPeek(e, a)}
              >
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
                  <Actions a={a} {...actionProps} />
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

      {peekId && <AgentQuickLook id={peekId} timezone={me.timezone} onClose={() => setPeekId(null)} />}

      {exporting && <ExportAgentDialog agentId={exporting.id} agentName={exporting.name} onClose={() => setExporting(null)} />}
      {sharing && <ShareAgentDialog agent={sharing} onClose={() => setSharing(null)} />}
      {deleting && (
        <DeleteAgentDialog
          agent={deleting}
          onClose={() => setDeleting(null)}
          onDeleted={(name) => {
            if (peekId === deleting.id) setPeekId(null);
            setDeleting(null);
            setNotice(`Deleted “${name}”, with its versions and runs.`);
          }}
        />
      )}

      {confirming && (
        <div className="modal-back" onMouseDown={() => !setRetired.isPending && setConfirming(null)}>
          <div
            className="panel modal"
            role="dialog"
            aria-modal="true"
            aria-labelledby="retire-title"
            onMouseDown={(e) => e.stopPropagation()}
          >
            <div className="eyebrow">Confirm</div>
            <h2 id="retire-title" style={{ margin: "2px 0 6px", fontSize: 17 }}>
              Retire “{confirming.name}”?
            </h2>
            <p className="help" style={{ marginTop: 0 }}>
              It stops running, on a schedule or by hand. Every version, run and approval it produced is kept, and
              you can restore it at any time.
            </p>
            {setRetired.isError && (
              <div className="error" style={{ marginTop: 12 }}>
                {setRetired.error.message}
              </div>
            )}
            <div className="panel-foot">
              <button className="btn" onClick={() => setConfirming(null)} disabled={setRetired.isPending}>
                Cancel
              </button>
              <button
                className="btn btn-primary"
                autoFocus
                onClick={() => runRetire(confirming, "retire")}
                disabled={setRetired.isPending}
              >
                {setRetired.isPending ? "Retiring…" : "Retire agent"}
              </button>
            </div>
          </div>
        </div>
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

type ActionProps = {
  a: AgentRow;
  me: Me;
  menuFor: string | null;
  working: string | undefined;
  onPeek: (a: AgentRow) => void;
  onMenu: (a: AgentRow) => void;
  onRetire: (a: AgentRow) => void;
  onRestore: (a: AgentRow) => void;
  onExport: (a: AgentRow) => void;
  onShare: (a: AgentRow) => void;
  onDelete: (a: AgentRow) => void;
};

/**
 * Chat (in the current app), quick look, and the menu: retire / restore, export,
 * share and delete. Restoring puts an agent live again, so only owners and admins
 * may; deleting is for admins, or the creator of a never-published draft. Both are
 * shown disabled, with the reason, to everyone else (the server enforces the same).
 */
function Actions(props: ActionProps) {
  const { a, me, menuFor, working, onPeek, onMenu, onRetire, onRestore, onExport, onShare, onDelete } = props;
  const open = menuFor === a.id;
  const retired = a.status === "retired";
  const mayRestore = me.can_publish;
  const mayDelete = canDeleteAgent(me, a);
  return (
    <div className="al-actions">
      {!retired && (
        <a href={legacy(`/agents/${a.id}/chat`)} className="btn sm al-run" title={`Talk to ${a.name}`}>
          <ChatIcon /> Chat
        </a>
      )}
      <button className="icon-act" onClick={() => onPeek(a)} aria-label={`Quick look at ${a.name}`} title="Quick look">
        <EyeIcon />
      </button>
      <div className="al-menu-wrap">
        <button
          className="icon-act"
          aria-label={`More actions for ${a.name}`}
          aria-haspopup="menu"
          aria-expanded={open}
          title="More actions"
          onClick={(e) => {
            e.stopPropagation();
            onMenu(a);
          }}
        >
          <MoreIcon />
        </button>
        {open && (
          <div className="al-menu" role="menu" onClick={(e) => e.stopPropagation()}>
            {retired ? (
              <>
                <button
                  role="menuitem"
                  onClick={() => onRestore(a)}
                  disabled={working === a.id || !mayRestore}
                  title={mayRestore ? "Put it back as it was before it was retired" : undefined}
                >
                  <RestoreIcon /> Restore
                </button>
                {!mayRestore && (
                  <div className="al-menu-note">Only the owner or an admin can restore, as it goes live again</div>
                )}
              </>
            ) : (
              <button role="menuitem" onClick={() => onRetire(a)} disabled={working === a.id}>
                <ArchiveIcon /> Retire
              </button>
            )}
            <button role="menuitem" onClick={() => onExport(a)}>
              <ExportIcon /> Export to cloud
            </button>
            <button role="menuitem" onClick={() => onShare(a)}>
              <ShareIcon /> Share
            </button>
            <div className="al-menu-sep" />
            {/* Always listed so people know it exists; who may use it is lib/agentPerms,
                and the server enforces the same rule as well as asking for a password. */}
            <button
              role="menuitem"
              className="danger"
              onClick={() => mayDelete && onDelete(a)}
              disabled={!mayDelete}
              title={mayDelete ? "Delete permanently — asks for your password" : deleteDeniedReason(a)}
            >
              <TrashIcon /> Delete…
            </button>
            {!mayDelete && (
              <div className="al-menu-note">
                {a.published_ver != null ? "Published: only an admin can delete" : "Only its creator or an admin can delete"}
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
