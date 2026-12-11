import { useEffect, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import type { RunListParams } from "@/api/client";
import { useRunList } from "@/api/queries";
import { Pagination } from "@/components/Pagination";
import { ago, duration, money, statusOf, tokensText, TRIGGER } from "@/lib/runs";

/**
 * Runs: every time an agent ran, filterable, with status, duration and cost. The
 * Next.js app's RunsList, with the filters kept in the address (as on Agents) so the
 * back button, refresh and shared links keep them. Rows open the run's own page.
 */

const PERIODS = [
  { v: 1, label: "Last 24 hours" },
  { v: 7, label: "Last 7 days" },
  { v: 30, label: "Last 30 days" },
  { v: 90, label: "Last 90 days" },
  { v: 0, label: "All time" },
];
const PAGE_SIZES = [10, 25, 50, 100];
const DEFAULTS: RunListParams = { q: "", status: "", trigger: "", agent: "", days: 30, page: 1, pageSize: 25 };

function useRunParams(): [RunListParams, (patch: Partial<RunListParams>) => void] {
  const [sp, setSp] = useSearchParams();
  const days = Number(sp.get("days"));
  const params: RunListParams = {
    q: sp.get("q") ?? "",
    status: sp.get("status") ?? "",
    trigger: sp.get("trigger") ?? "",
    agent: sp.get("agent") ?? "",
    days: sp.has("days") && PERIODS.some((p) => p.v === days) ? days : DEFAULTS.days,
    page: Math.max(1, Number(sp.get("page")) || 1),
    pageSize: PAGE_SIZES.includes(Number(sp.get("pageSize"))) ? Number(sp.get("pageSize")) : DEFAULTS.pageSize,
  };
  const update = (patch: Partial<RunListParams>) => {
    const next: RunListParams = { ...params, ...patch };
    // Any other change goes back to the first page.
    if (!("page" in patch)) next.page = 1;
    const out = new URLSearchParams();
    for (const [k, v] of Object.entries(next)) if (v !== DEFAULTS[k as keyof RunListParams]) out.set(k, String(v));
    setSp(out, { replace: !("page" in patch) });
  };
  return [params, update];
}

export function RunsPage() {
  const navigate = useNavigate();
  const [params, update] = useRunParams();
  const list = useRunList(params);
  const [term, setTerm] = useState(params.q);

  // Typing searches a moment after the last key; the address can change it too.
  useEffect(() => {
    const t = setTimeout(() => {
      if (term.trim() !== params.q) update({ q: term.trim() });
    }, 250);
    return () => clearTimeout(t);
    // Only the typed text starts a search.
  }, [term]);
  useEffect(() => setTerm(params.q), [params.q]);

  const data = list.data;
  const rows = data?.runs ?? [];
  const total = data?.total ?? 0;
  const summary = data?.summary ?? null;
  const loading = list.isFetching;
  const { status, trigger, agent, days, page, pageSize } = params;

  const chips: { label: string; clear: () => void }[] = [
    ...(params.q ? [{ label: `“${params.q}”`, clear: () => { setTerm(""); update({ q: "" }); } }] : []),
    ...(status ? [{ label: statusOf(status === "stuck" ? "running" : status, status === "stuck").label, clear: () => update({ status: "" }) }] : []),
    ...(trigger ? [{ label: TRIGGER[trigger] ?? trigger, clear: () => update({ trigger: "" }) }] : []),
    ...(agent ? [{ label: summary?.agents.find((a) => a.id === agent)?.name ?? "Agent", clear: () => update({ agent: "" }) }] : []),
  ];
  const clearAll = () => {
    setTerm("");
    update({ q: "", status: "", trigger: "", agent: "" });
  };

  const shortcuts: { key: string; label: string; value: number; tone?: string }[] = summary
    ? [
        { key: "running", label: "Running now", value: summary.running },
        { key: "awaiting_approval", label: "Waiting for approval", value: summary.waiting, tone: summary.waiting ? "warn" : "" },
        { key: "failed", label: "Failed", value: summary.failed, tone: summary.failed ? "warn" : "" },
        { key: "completed", label: "Succeeded", value: summary.completed, tone: "ok" },
        ...(summary.needs_review ? [{ key: "needs_review", label: "Needs review", value: summary.needs_review, tone: "warn" }] : []),
        ...(summary.stuck ? [{ key: "stuck", label: "Stopped responding", value: summary.stuck, tone: "warn" }] : []),
        ...(summary.cancelled ? [{ key: "cancelled", label: "Cancelled", value: summary.cancelled }] : []),
      ]
    : [];
  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  const periodLabel = PERIODS.find((p) => p.v === days)?.label.toLowerCase() ?? "";
  const openRun = (id: string) => navigate(`/runs/${id}`);

  return (
    <div className="page rn">
      <header className="page-head">
        <div>
          <div className="eyebrow">Agent Studio</div>
          <h1>Runs</h1>
          <p className="sub" style={{ maxWidth: "none" }}>
            Every time an agent ran — what it was asked, what it did step by step, what it produced, and what it cost.
          </p>
        </div>
      </header>

      <div className="al-summary" role="group" aria-label="Run summary">
        {shortcuts.map((s) => (
          <button
            key={s.key}
            className={`al-stat ${s.tone ?? ""} ${status === s.key ? "on" : ""}`}
            onClick={() => update({ status: status === s.key ? "" : s.key })}
            aria-pressed={status === s.key}
          >
            <span className="v">
              {s.key === "running" && s.value > 0 ? (
                <>
                  <span className="al-dot live" /> {s.value}
                </>
              ) : (
                s.value
              )}
            </span>
            <span className="l">{s.label}</span>
          </button>
        ))}
        {summary && (
          <div className="al-stat rn-stat-static">
            <span className="v">{money(summary.cost)}</span>
            <span className="l">
              Model cost, {periodLabel}
              {summary.avg_seconds
                ? ` · avg ${duration(new Date(0).toISOString(), new Date(summary.avg_seconds * 1000).toISOString())}`
                : ""}
            </span>
          </div>
        )}
      </div>

      <div className="al-toolbar">
        <div className="al-toolbar-row">
          <input
            className="input search al-search"
            value={term}
            onChange={(e) => setTerm(e.target.value)}
            placeholder="Search by agent or what it was asked"
            aria-label="Search runs"
          />
          <select className="select-sm" value={agent} onChange={(e) => update({ agent: e.target.value })} aria-label="Agent">
            <option value="">All agents</option>
            {(summary?.agents ?? []).map((a) => (
              <option key={a.id} value={a.id}>
                {a.name} ({a.n})
              </option>
            ))}
          </select>
          <select className="select-sm" value={trigger} onChange={(e) => update({ trigger: e.target.value })} aria-label="Trigger">
            <option value="">All triggers</option>
            {Object.entries(TRIGGER)
              .filter(([k]) => k !== "other")
              .map(([k, v]) => (
                <option key={k} value={k}>
                  {v}
                </option>
              ))}
          </select>
          <select className="select-sm" value={days} onChange={(e) => update({ days: Number(e.target.value) })} aria-label="Period">
            {PERIODS.map((p) => (
              <option key={p.v} value={p.v}>
                {p.label}
              </option>
            ))}
          </select>
        </div>
        <div className="al-toolbar-row">
          <span />
          <span className="al-count" aria-live="polite">
            {total} {total === 1 ? "run" : "runs"}
            {totalPages > 1 && <span className="dim"> · page {page} of {totalPages}</span>}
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

      {list.isError && !data ? (
        <div className="error" role="alert">
          Runs could not be loaded: {list.error.message}{" "}
          <button className="link-btn" onClick={() => list.refetch()}>
            Try again
          </button>
        </div>
      ) : !loading && data && total === 0 ? (
        <div className="empty">
          <h3>{chips.length ? "Nothing matches" : "No runs in this period"}</h3>
          <p>
            {chips.length ? (
              "No run matches those filters."
            ) : (
              <>
                Run an agent from <Link to="/agents">Agents</Link> and it appears here.
              </>
            )}
          </p>
          {chips.length > 0 && (
            <button className="btn mt-s" onClick={clearAll}>
              Clear all filters
            </button>
          )}
        </div>
      ) : (
        <div className="al-table rn-table" role="table" aria-busy={loading}>
          <div className="al-row al-head" role="row">
            <div>Run</div>
            <div>Status</div>
            <div>Started</div>
            <div>Trigger</div>
            <div>Took</div>
            <div>Cost</div>
          </div>
          {rows.map((r) => {
            const s = statusOf(r.status, r.stuck, r.review_status);
            return (
              <div
                key={r.id}
                className={`al-row ${r.stuck ? "rn-stuck" : ""}`}
                role="row"
                onClick={(e) => {
                  // Links inside the row keep their own meaning.
                  if ((e.target as HTMLElement).closest("a, button")) return;
                  openRun(r.id);
                }}
              >
                <div className="al-main">
                  <Link to={`/runs/${r.id}`} className="al-name" title={r.agent_name}>
                    {r.agent_name}
                  </Link>
                  <div className="al-desc" title={r.input || undefined}>
                    {r.input || <span className="dim">No task text — it ran from its instructions</span>}
                  </div>
                </div>
                <div>
                  <span className="al-lastrun">
                    <span className={`al-dot ${s.dot}`} />
                    <span className="al-small">{s.label}</span>
                  </span>
                  {r.waiting > 0 && (
                    <Link to="/approvals" className="al-waiting">
                      {r.waiting} waiting
                    </Link>
                  )}
                </div>
                <div className="al-small" title={new Date(r.started_at).toLocaleString()}>
                  {ago(r.started_at)}
                  <div className="dim">
                    {new Date(r.started_at).toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })}
                  </div>
                </div>
                <div className="al-small">
                  {TRIGGER[r.trigger_kind] ?? r.trigger}
                  {r.started_by_name && r.trigger_kind === "manual" && <div className="dim">{r.started_by_name}</div>}
                  {r.trigger_kind !== "manual" && r.version != null && <div className="dim">v{r.version}</div>}
                </div>
                <div className="al-small">
                  {r.status === "running" && !r.stuck ? (
                    <span className="dim">{duration(r.started_at)} so far</span>
                  ) : r.ended_at ? (
                    duration(r.started_at, r.ended_at)
                  ) : (
                    "—"
                  )}
                  <div className="dim">
                    {r.steps} {r.steps === 1 ? "step" : "steps"}
                  </div>
                </div>
                <div className="al-small">
                  {money(r.cost_usd)}
                  {r.tokens > 0 && <div className="dim">{tokensText(r.tokens)} tokens</div>}
                </div>
              </div>
            );
          })}
        </div>
      )}

      {total > 0 && (
        <Pagination
          currentPage={page}
          totalItems={total}
          pageSize={pageSize}
          onPageChange={(p) => update({ page: p })}
          onPageSizeChange={(n) => update({ pageSize: n })}
          pageSizeOptions={PAGE_SIZES}
          itemLabel="run"
          itemLabelPlural="runs"
        />
      )}
    </div>
  );
}
