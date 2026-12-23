import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api } from "@/api/client";
import { normaliseInputs, runtimeOf, type AgentSpec } from "@/lib/builder/types";
import { formatDateTime } from "@/lib/builder/format";
import {
  BATCH_STATE, CHANGE, RESULT_STATE, byCase, changeOf, emptyCase, totals,
  type EvalBatch, type EvalCase, type EvalCaseInput, type EvalOverview, type EvalResult,
} from "@/lib/evals";
import { money, tokensText } from "@/lib/runs";
import EvalCaseEditor from "./EvalCaseEditor";

const POLL_MS = 2000;

type ToolInfo = { id: string; label: string };
type PastRun = { id: string; status: string; started_at: string; input: string; dry_run: boolean };
type BatchDetail = EvalBatch & { results: EvalResult[] };

const versionName = (v: number | null) => (v == null ? "Draft" : `Version ${v}`);

function State({ of, map }: { of: string; map: Record<string, { label: string; cls: string }> }) {
  const s = map[of] ?? { label: of, cls: "" };
  return <span className={`ab-state ${s.cls}`}>{s.label}</span>;
}

/**
 * An agent's evaluations: its cases, running them (from recordings, or live within a
 * spending limit) on one version or two sides, and what came of each. Nothing a case does
 * reaches outside the platform, live included; the server enforces that (app/evals/session.py).
 */
export default function EvalsTab({
  agentId,
  spec,
  publishedVer,
  versions,
  tools,
  runs,
  timezone,
  adkEnabled,
  retired = false,
}: {
  agentId: string;
  spec: AgentSpec;
  publishedVer: number | null;
  versions: { version: number }[];
  tools: ToolInfo[];
  runs: PastRun[];
  timezone: string;
  adkEnabled: boolean;
  retired?: boolean;
}) {
  const base = `/agents/${encodeURIComponent(agentId)}/evals`;
  const client = useQueryClient();
  const [params, setParams] = useSearchParams();
  const [editing, setEditing] = useState<{ id: string | null; value: EvalCaseInput } | null>(null);
  const [openBatch, setOpenBatch] = useState<string | null>(null);
  const [error, setError] = useState("");

  const q = useQuery({
    queryKey: ["agents", agentId, "evals"],
    queryFn: () => api<EvalOverview>(base),
    refetchInterval: (query) => (query.state.data?.batches.some((b) => b.status === "running") ? POLL_MS : false),
  });
  const refresh = () => client.invalidateQueries({ queryKey: ["agents", agentId, "evals"] });

  async function attempt(work: () => Promise<unknown>) {
    setError("");
    try {
      await work();
    } catch (e) {
      setError((e as Error).message);
    }
  }

  const fromRun = (runId: string) =>
    attempt(async () => {
      const { case: value } = await api<{ case: EvalCaseInput }>(`${base}/from-run/${encodeURIComponent(runId)}`);
      setEditing({ id: null, value });
    });

  // A run's page links here with ?from=<run>: open it as a new case, once.
  const from = params.get("from");
  useEffect(() => {
    if (!from) return;
    setParams((p) => {
      p.delete("from");
      return p;
    }, { replace: true });
    void fromRun(from);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [from]);

  if (q.isError) return <div className="error">{(q.error as Error).message}</div>;
  if (!q.data) return <p className="dim" aria-busy="true">Reading the evaluations…</p>;

  const { cases, batches, limits, canExport } = q.data;
  const shown = openBatch ?? batches[0]?.id ?? null;
  const past = runs.filter((r) => r.status === "completed" && !r.dry_run);

  return (
    <div className="ev">
      {error && <div className="error" role="alert">{error}</div>}

      <section className="ab-card" aria-label="Evaluation cases">
        <div className="ab-card-head">
          <h2 className="ab-card-title">Cases</h2>
          <div className="ab-row">
            {past.length > 0 && (
              <select
                className="select-sm"
                aria-label="Make a case from a past run"
                value=""
                onChange={(e) => e.target.value && void fromRun(e.target.value)}
              >
                <option value="">From a past run…</option>
                {past.slice(0, 20).map((r) => (
                  <option key={r.id} value={r.id}>
                    {formatDateTime(r.started_at, timezone)} · {(r.input || "No input").replace(/\s+/g, " ").slice(0, 60)}
                  </option>
                ))}
              </select>
            )}
            <button className="btn btn-sm" onClick={() => setEditing({ id: null, value: emptyCase() })}>
              New case
            </button>
          </div>
        </div>
        {cases.length === 0 ? (
          <div className="ab-empty">
            <b>No cases yet</b>
            A case is something to ask this agent, and what a good run looks like. Write one, or start from a past run.
          </div>
        ) : (
          <ul className="ev-list">
            {cases.map((c) => (
              <CaseRow
                key={c.id}
                c={c}
                canExport={canExport}
                onEdit={() => setEditing({ id: c.id, value: c })}
                onToggle={() =>
                  attempt(async () => {
                    await api(`${base}/cases/${c.id}`, { method: "PATCH", body: JSON.stringify({ enabled: !c.enabled }) });
                    await refresh();
                  })
                }
                onDelete={() => {
                  if (!window.confirm(`Delete the case “${c.name}” and its recordings? Past evaluations keep their results.`)) return;
                  void attempt(async () => {
                    await api(`${base}/cases/${c.id}`, { method: "DELETE" });
                    await refresh();
                  });
                }}
                onExport={(version) => attempt(() => download(`${base}/cases/${c.id}/export`, version, c.name))}
                onOpen={setOpenBatch}
              />
            ))}
          </ul>
        )}
      </section>

      {cases.length > 0 && (
        <RunPanel
          base={base}
          spec={spec}
          cases={cases}
          versions={versions.map((v) => v.version)}
          publishedVer={publishedVer}
          limits={limits}
          adkEnabled={adkEnabled}
          blocked={
            retired
              ? "This agent is retired. Restore it to evaluate it."
              : batches.some((b) => b.status === "running")
                ? "An evaluation is running. Wait for it, or stop it below."
                : ""
          }
          onStarted={(id) => {
            setOpenBatch(id);
            void refresh();
          }}
        />
      )}

      {shown && <BatchView key={shown} base={base} id={shown} timezone={timezone} onEnded={refresh} />}

      {batches.length > 1 && (
        <section className="ab-card" aria-label="Past evaluations">
          <h2 className="ab-card-title">Past evaluations</h2>
          <ul className="ev-list">
            {batches.map((b) => (
              <li key={b.id} className="ev-hist">
                <button className="ab-edit" onClick={() => setOpenBatch(b.id)} aria-current={b.id === shown}>
                  {formatDateTime(b.started_at, timezone)}
                </button>
                <span className="grow">{b.variants.map((v) => v.label).join(" compared with ")}</span>
                <span className="sub-line">
                  {b.mode === "live" ? `Live · ${money(b.spent_usd)} spent` : "Recorded"}
                  {b.started_by ? ` · ${b.started_by}` : ""}
                </span>
                <State of={b.status} map={BATCH_STATE} />
              </li>
            ))}
          </ul>
        </section>
      )}

      {editing && (
        <EvalCaseEditor
          value={editing.value}
          isNew={!editing.id}
          inputs={normaliseInputs(spec.inputs)}
          spec={spec}
          tools={tools}
          onClose={() => setEditing(null)}
          onSave={async (value) => {
            await api(editing.id ? `${base}/cases/${editing.id}` : `${base}/cases`, {
              method: editing.id ? "PATCH" : "POST",
              body: JSON.stringify(value),
            });
            setEditing(null);
            await refresh();
          }}
        />
      )}
    </div>
  );
}

async function download(path: string, version: number | null, name: string) {
  const body = await api<unknown>(`${path}${version == null ? "" : `?version=${version}`}`);
  const url = URL.createObjectURL(new Blob([JSON.stringify(body, null, 1) + "\n"], { type: "application/json" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = `${name.replace(/[^\w]+/g, "-").toLowerCase() || "eval-case"}.json`;
  link.click();
  URL.revokeObjectURL(url);
}

/* ── one case ─────────────────────────────────────────────── */

function CaseRow({
  c,
  canExport,
  onEdit,
  onToggle,
  onDelete,
  onExport,
  onOpen,
}: {
  c: EvalCase;
  canExport: boolean;
  onEdit: () => void;
  onToggle: () => void;
  onDelete: () => void;
  onExport: (version: number | null) => void;
  onOpen: (batch: string) => void;
}) {
  const newest = c.recorded.length ? c.recorded[c.recorded.length - 1]! : undefined;
  return (
    <li className={`ev-case ${c.enabled ? "" : "off"}`}>
      <div className="grow">
        <div className="ab-row">
          <b>{c.name}</b>
          {c.last && (
            <button className="ev-plain" onClick={() => onOpen(c.last!.batch_id)} title="Open the evaluation">
              <State of={c.last.status} map={RESULT_STATE} />
            </button>
          )}
          {!c.enabled && <span className="ab-mode">Turned off</span>}
        </div>
        <div className="sub-line">
          {c.checks.length === 1 ? "1 check" : `${c.checks.length} checks`} · approvals are{" "}
          {c.on_approval === "reject" ? "refused" : "given"} ·{" "}
          {c.recorded.length ? `recorded for ${c.recorded.map((v) => versionName(v).toLowerCase()).join(", ")}` : "no recording yet"}
        </div>
        {c.last && c.last.status !== "passed" && c.last.reason && <div className="ev-reason">{c.last.reason}</div>}
      </div>
      <div className="ab-row">
        {canExport && newest !== undefined && (
          <button
            className="ab-edit"
            onClick={() => onExport(newest)}
            title="Download the case with its recording, to replay it in CI. The file holds the data the recorded run read."
          >
            Export
          </button>
        )}
        <button className="ab-edit" onClick={onToggle}>{c.enabled ? "Turn off" : "Turn on"}</button>
        <button className="ab-edit" onClick={onEdit}>Edit</button>
        <button className="ab-edit" onClick={onDelete}>Delete</button>
      </div>
    </li>
  );
}

/* ── starting an evaluation ───────────────────────────────── */

type Compare = "none" | "runtime" | `v:${string}`;

function RunPanel({
  base,
  spec,
  cases,
  versions,
  publishedVer,
  limits,
  adkEnabled,
  blocked,
  onStarted,
}: {
  base: string;
  spec: AgentSpec;
  cases: EvalCase[];
  versions: number[];
  publishedVer: number | null;
  limits: EvalOverview["limits"];
  adkEnabled: boolean;
  blocked: string;
  onStarted: (batchId: string) => void;
}) {
  const [mode, setMode] = useState<"recorded" | "live">(cases.some((c) => c.recorded.length) ? "recorded" : "live");
  const [version, setVersion] = useState<number | null>(null);
  const [compare, setCompare] = useState<Compare>("none");
  const [runtime, setRuntime] = useState<"" | "classic" | "adk">("");
  const [usd, setUsd] = useState("1.00");
  const [only, setOnly] = useState("");
  const isTeam = !!spec.swarm?.enabled;
  const offerAdk = adkEnabled && !isTeam;

  const options: (number | null)[] = [null, ...[...versions].sort((a, b) => b - a)];
  const chosen = cases.filter((c) => (only ? c.id === only : c.enabled));
  const other: number | null | undefined = compare.startsWith("v:")
    ? compare === "v:draft"
      ? null
      : Number(compare.slice(2))
    : undefined;

  // The baseline goes first, so "got worse" reads from it to the version being evaluated.
  const variants =
    compare === "runtime"
      ? [{ version, runtime: "classic" }, { version, runtime: "adk" }]
      : other !== undefined
        ? [{ version: other }, { version }]
        : [{ version, ...(runtime ? { runtime } : {}) }];

  const missing = [...new Set(variants.map((v) => v.version))]
    .map((v) => ({ v, n: chosen.filter((c) => !c.recorded.includes(v)).length }))
    .filter((m) => m.n > 0);
  const left = Math.max(0, limits.dailyUsd - limits.spentToday - limits.setAside);

  const start = useMutation({
    mutationFn: () =>
      api<{ batchId: string }>(`${base}/run`, {
        method: "POST",
        body: JSON.stringify({
          mode,
          variants,
          caseIds: chosen.map((c) => c.id),
          ...(mode === "live" ? { maxUsd: Number(usd) } : {}),
        }),
      }),
    onSuccess: (r) => onStarted(r.batchId),
  });

  return (
    <section className="ab-card" aria-label="Run an evaluation">
      <div className="ab-card-head">
        <h2 className="ab-card-title">Run an evaluation</h2>
        <div className="seg" role="radiogroup" aria-label="How to evaluate">
          {(["recorded", "live"] as const).map((m) => (
            <button
              key={m}
              type="button"
              role="radio"
              aria-checked={mode === m}
              className={`seg-opt ${mode === m ? "on" : ""}`}
              onClick={() => setMode(m)}
            >
              {m === "recorded" ? "Recorded" : "Live"}
            </button>
          ))}
        </div>
      </div>
      <p className="sub-line">
        {mode === "recorded"
          ? "Replays what the model answered last time. Free, and it checks that the platform still behaves the same. A changed agent or case needs a live run first."
          : "Asks the model for real, which costs money, and keeps a recording. Approvals are answered as each case says, and messages, tickets and other outside changes are only pretended."}
      </p>

      <div className="ev-form">
        <label className="ab-field">
          <span className="ab-label">Evaluate</span>
          <select
            className="input"
            value={version ?? "draft"}
            onChange={(e) => {
              const next = e.target.value === "draft" ? null : Number(e.target.value);
              setVersion(next);
              if (compare === `v:${next ?? "draft"}`) setCompare("none");
            }}
          >
            {options.map((v) => (
              <option key={v ?? "draft"} value={v ?? "draft"}>
                {versionName(v)}
                {v != null && v === publishedVer ? " (live)" : ""}
              </option>
            ))}
          </select>
        </label>
        <label className="ab-field">
          <span className="ab-label">Compare with</span>
          <select className="input" value={compare} onChange={(e) => setCompare(e.target.value as Compare)}>
            <option value="none">Nothing</option>
            {options
              .filter((v) => v !== version)
              .map((v) => (
                <option key={v ?? "draft"} value={`v:${v ?? "draft"}`}>
                  {versionName(v)}
                  {v != null && v === publishedVer ? " (live)" : ""}
                </option>
              ))}
            {offerAdk && <option value="runtime">Classic and ADK, side by side</option>}
          </select>
        </label>
        {offerAdk && compare === "none" && (
          <label className="ab-field">
            <span className="ab-label">Runtime</span>
            <select className="input" value={runtime} onChange={(e) => setRuntime(e.target.value as typeof runtime)}>
              <option value="">As saved{version == null ? ` (${runtimeOf(spec) === "adk" ? "ADK" : "Classic"})` : ""}</option>
              <option value="classic">Classic</option>
              <option value="adk">ADK</option>
            </select>
          </label>
        )}
        <label className="ab-field">
          <span className="ab-label">Cases</span>
          <select className="input" value={only} onChange={(e) => setOnly(e.target.value)}>
            <option value="">All that are turned on ({cases.filter((c) => c.enabled).length})</option>
            {cases.map((c) => (
              <option key={c.id} value={c.id}>
                Only: {c.name}
              </option>
            ))}
          </select>
        </label>
        {mode === "live" && (
          <label className="ab-field">
            <span className="ab-label">Spend at most (US$)</span>
            <input
              className="input"
              type="number"
              min="0.01"
              step="0.01"
              max={limits.maxUsd}
              value={usd}
              onChange={(e) => setUsd(e.target.value)}
            />
          </label>
        )}
      </div>

      {mode === "live" ? (
        <p className="ab-field-note">
          Stops before a model call that might pass this limit. At most ${limits.maxUsd.toFixed(2)} for one evaluation; $
          {left.toFixed(2)} of today&apos;s ${limits.dailyUsd.toFixed(2)} is left for this workspace. A retried model call can go
          slightly over.
        </p>
      ) : (
        missing.map((m) => (
          <p key={m.v ?? "draft"} className="ab-field-note warn">
            {m.n} of {chosen.length} {chosen.length === 1 ? "case has" : "cases have"} no up-to-date recording for{" "}
            {versionName(m.v).toLowerCase()}. Run live once to make one.
          </p>
        ))
      )}
      {start.isError && <div className="error" role="alert">{(start.error as Error).message}</div>}
      <div className="ab-row ev-go">
        <button className="btn btn-primary" onClick={() => start.mutate()} disabled={!!blocked || start.isPending || chosen.length === 0}>
          {start.isPending && <span className="spin" />}
          {mode === "live" ? "Run live" : "Run recorded"} ({chosen.length * variants.length}{" "}
          {chosen.length * variants.length === 1 ? "run" : "runs"})
        </button>
        {(blocked || chosen.length === 0) && <span className="sub-line">{blocked || "Turn on a case, or choose one."}</span>}
      </div>
    </section>
  );
}

/* ── one evaluation ───────────────────────────────────────── */

function BatchView({ base, id, timezone, onEnded }: { base: string; id: string; timezone: string; onEnded: () => void }) {
  const q = useQuery({
    queryKey: ["evals", id],
    queryFn: () => api<BatchDetail>(`${base}/batches/${id}`),
    refetchInterval: (query) => (query.state.data?.status === "running" ? POLL_MS : false),
  });
  const stop = useMutation({
    mutationFn: () => api(`${base}/batches/${id}/cancel`, { method: "POST" }),
    onSettled: () => q.refetch(),
  });
  const status = q.data?.status;
  const [wasRunning, setWasRunning] = useState(false);
  useEffect(() => {
    if (status === "running") setWasRunning(true);
    else if (status && wasRunning) {
      setWasRunning(false);
      onEnded();
    }
  }, [status, wasRunning, onEnded]);
  const rows = useMemo(() => byCase(q.data?.results ?? []), [q.data]);

  if (q.isError) return <div className="error">{(q.error as Error).message}</div>;
  if (!q.data) return <p className="dim" aria-busy="true">Reading the results…</p>;
  const b = q.data;
  const two = b.variants.length === 2;
  const done = b.results.filter((r) => !["pending", "running"].includes(r.status)).length;
  const changes = rows.map((r) => changeOf(r.a, r.b));
  const count = (c: string) => changes.filter((x) => x === c).length;

  return (
    <section className="ab-card" aria-label="Results">
      <div className="ab-card-head">
        <div className="ab-row">
          <h2 className="ab-card-title">Results</h2>
          <State of={b.status} map={BATCH_STATE} />
          <span className="sub-line">
            {formatDateTime(b.started_at, timezone)} · {b.mode === "live" ? "Live" : "Recorded"}
            {b.mode === "live" && ` · ${money(b.spent_usd)} spent of $${(b.max_usd ?? 0).toFixed(2)}`}
          </span>
        </div>
        {b.status === "running" && (
          <button className="btn btn-sm" onClick={() => stop.mutate()} disabled={stop.isPending || stop.isSuccess}>
            {stop.isSuccess ? "Stopping…" : "Stop"}
          </button>
        )}
      </div>
      {b.status === "running" && (
        <p className="sub-line" role="status">
          {done} of {b.results.length} done
        </p>
      )}
      {stop.isError && <div className="error" role="alert">{(stop.error as Error).message}</div>}
      {b.error && <p className="ab-field-note warn">{b.error}</p>}

      <div className="ev-sides">
        {b.variants.map((v) => {
          const t = totals(b.results, v.key);
          return (
            <div key={v.key} className="ab-stat">
              <div className="l">
                {v.label}
                {two && v.key === "a" ? " (baseline)" : ""}
              </div>
              <div className="v">
                {t.passed} of {t.cases} passed
              </div>
              <div className="l">
                {money(t.cost)} to run live · {tokensText(t.tokens)} tokens · {t.steps} steps · {Math.round(t.seconds)}s
              </div>
            </div>
          );
        })}
      </div>
      {two && b.status !== "running" && (
        <p className="ev-verdict" data-worse={count("worse") > 0}>
          {count("worse") > 0
            ? `${count("worse")} got worse from ${b.variants[0]!.label} to ${b.variants[1]!.label}.`
            : count("unknown") === rows.length
              ? "Nothing could be compared."
              : "Nothing got worse."}
          {count("better") > 0 && ` ${count("better")} got better.`}
          {count("unknown") > 0 && count("unknown") < rows.length && ` ${count("unknown")} could not be compared.`}
        </p>
      )}

      <ul className="ev-list">
        {rows.map((r, i) => (
          <li key={r.key} className="ev-result">
            <div className="ab-row">
              <b>{r.name}</b>
              {two && b.status !== "running" && <span className={`ab-state ${CHANGE[changes[i]!].cls}`}>{CHANGE[changes[i]!].label}</span>}
            </div>
            <div className={two ? "ev-pair" : ""}>
              {b.variants.map((v) => (
                <ResultSide key={v.key} label={two ? v.label : ""} r={r[v.key]} />
              ))}
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}

function ResultSide({ r, label }: { r?: EvalResult; label: string }) {
  if (!r) return null;
  const checks = r.checks ?? [];
  const failed = checks.filter((c) => !c.passed && c.level !== "note");
  const rest = checks.filter((c) => !failed.includes(c));
  // The reason is usually the failed checks' own words, listed just below it.
  const told = failed.some((c) => c.detail && r.reason?.includes(c.detail));
  return (
    <div className="ev-side">
      <div className="ab-row">
        {label && <span className="ab-mode">{label}</span>}
        <State of={r.status} map={RESULT_STATE} />
        {r.run_id && <Link to={`/runs/${r.run_id}`}>Open the run</Link>}
      </div>
      {r.reason && r.status !== "passed" && !told && <p className="ev-reason">{r.reason}</p>}
      {failed.length > 0 && (
        <ul className="ev-checks">
          {failed.map((c, i) => (
            <li key={i} className="bad">
              <b>{c.label}</b>
              {c.detail && <span>{c.detail}</span>}
            </li>
          ))}
        </ul>
      )}
      {(rest.length > 0 || r.answer) && (
        <details>
          <summary>{rest.length > 0 ? `${rest.length} more ${rest.length === 1 ? "check" : "checks"} and the answer` : "The answer"}</summary>
          <ul className="ev-checks">
            {rest.map((c, i) => (
              <li key={i} className={c.level === "note" ? "note" : "ok"}>
                <b>{c.label}</b>
                {c.detail && <span>{c.detail}</span>}
              </li>
            ))}
          </ul>
          {r.answer && <pre className="ev-answer">{r.answer}</pre>}
        </details>
      )}
    </div>
  );
}
