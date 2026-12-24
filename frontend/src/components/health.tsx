import { useState } from "react";
import { Link } from "react-router-dom";
import type { Attention, Figures, Health, HealthDay } from "@/api/operations";
import { PERIODS } from "@/api/operations";
import { fmtUsd } from "@/pages/UsagePage";
import { AlertIcon, CheckIcon } from "./icons";
import { ago } from "@/lib/runs";

// The parts the Operations page and an agent's Health tab share.

export const PERIOD_NAME: Record<number, string> = { 1: "24 hours", 7: "7 days", 30: "30 days", 90: "90 days" };

/** "1.4 s", "3 min", "2.5 h": how long something took. */
export function took(seconds: number | null | undefined) {
  if (seconds == null) return "—";
  const one = (n: number) => (n < 10 ? String(Number(n.toFixed(1))) : String(Math.round(n)));
  if (seconds < 0.1) return "under 0.1 s";
  if (seconds < 60) return `${one(seconds)} s`;
  if (seconds < 3600) return `${one(seconds / 60)} min`;
  if (seconds < 172_800) return `${one(seconds / 3600)} h`;
  return `${one(seconds / 86_400)} days`;
}

export const percent = (share: number | null | undefined) =>
  share == null ? "—" : `${share > 0.99 && share < 1 ? "over 99" : Math.round(share * 100)}%`;

export function Period({ days, onChange }: { days: number; onChange: (days: number) => void }) {
  return (
    <span className="seg" role="group" aria-label="Period">
      {PERIODS.map((d) => (
        <button key={d} className={`seg-opt ${days === d ? "on" : ""}`} aria-pressed={days === d} onClick={() => onChange(d)}>
          {PERIOD_NAME[d]}
        </button>
      ))}
    </span>
  );
}

/** What changed from the period before: words as well as colour, and nothing when there is nothing to compare. */
function Change({ now, before, upIsGood, points }: { now: number | null; before: number | null; upIsGood?: boolean; points?: boolean }) {
  if (now == null || before == null || (!points && before === 0)) return <small>No earlier runs to compare</small>;
  const by = points ? Math.round((now - before) * 100) : Math.round(((now - before) / before) * 100);
  if (by === 0) return <small>Same as the period before</small>;
  const tone = upIsGood == null ? "" : by > 0 === upIsGood ? "good" : "bad";
  return (
    <small className={tone}>
      {by > 0 ? "▲" : "▼"} {Math.abs(by)}
      {points ? (Math.abs(by) === 1 ? " point" : " points") : "%"} on the period before
    </small>
  );
}

export function Tiles({ now, before }: { now: Figures; before: Figures }) {
  return (
    <div className="op-tiles" role="group" aria-label="At a glance">
      <div className="op-tile">
        <span>Runs</span>
        <b>{now.runs.toLocaleString("en-US")}</b>
        <Change now={now.runs} before={before.runs} />
      </div>
      <div className="op-tile">
        <span>Success rate</span>
        <b>{percent(now.successRate)}</b>
        <Change now={now.successRate} before={before.successRate} upIsGood points />
      </div>
      <div className="op-tile">
        <span>Typical working time</span>
        <b>{took(now.seconds)}</b>
        <small>{now.secondsP95 == null ? "No completed runs" : `95 in 100 within ${took(now.secondsP95)}`}</small>
      </div>
      <div className="op-tile">
        <span>Model cost</span>
        <b>{fmtUsd(now.costUsd)}</b>
        <Change now={now.costUsd} before={before.costUsd} />
      </div>
      <div className="op-tile">
        <span>Approvals</span>
        <b>{now.approvals.asked.toLocaleString("en-US")}</b>
        <small>
          {now.approvals.asked
            ? [
                `${now.approvals.rejected} rejected`,
                now.approvals.waiting ? `${now.approvals.waiting} waiting` : "",
                now.approvals.waitSeconds == null ? "" : `typical wait ${took(now.approvals.waitSeconds)}`,
              ]
                .filter(Boolean)
                .join(" · ")
            : "None asked for"}
        </small>
      </div>
    </div>
  );
}

const PARTS = [
  { key: "succeeded", name: "Succeeded" },
  { key: "review", name: "Needs review" },
  { key: "failed", name: "Failed" },
  { key: "other", name: "Stopped or still open" },
] as const;

const dayName = (iso: string, long = false) =>
  new Intl.DateTimeFormat("en-GB", { timeZone: "UTC", day: "numeric", month: "short", ...(long ? { weekday: "short" } : {}) }).format(
    new Date(`${iso}T00:00:00Z`),
  );

/** A round number at or above `n`, for the top of the scale. */
export function roundUp(n: number) {
  if (n <= 4) return 4;
  const size = 10 ** Math.floor(Math.log10(n));
  return ([1, 2, 4, 5, 10].find((m) => m * size >= n) ?? 10) * size;
}

export function DailyRuns({ days }: { days: HealthDay[] }) {
  const [table, setTable] = useState(false);
  const top = roundUp(Math.max(0, ...days.map((d) => d.runs)));
  const every = Math.ceil(days.length / 8);
  const none = days.every((d) => !d.runs);
  return (
    <section className="ux-card" aria-label="Runs each day">
      <div className="ux-card-head">
        <div>
          <h2>Runs each day</h2>
          <span>By the day each run started, and how it ended.</span>
        </div>
        <button className="btn btn-sm btn-ghost" onClick={() => setTable(!table)} aria-pressed={table} disabled={none}>
          {table ? "Show as a chart" : "Show as a table"}
        </button>
      </div>
      {none ? (
        <p className="dim op-none">No runs in this period.</p>
      ) : table ? (
        <div className="op-scroll">
          <table className="op-table">
            <thead>
              <tr>
                <th>Day</th>
                {PARTS.map((p) => (
                  <th key={p.key} className="num">
                    {p.name}
                  </th>
                ))}
                <th className="num">Cost</th>
              </tr>
            </thead>
            <tbody>
              {days.map((d) => (
                <tr key={d.day}>
                  <td>{dayName(d.day, true)}</td>
                  {PARTS.map((p) => (
                    <td key={p.key} className="num">
                      {d[p.key]}
                    </td>
                  ))}
                  <td className="num">{fmtUsd(d.cost)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <>
          <div className="op-chart">
            <div className="op-scale" aria-hidden="true">
              {[top, top / 2, 0].map((t) => (
                <span key={t}>{t.toLocaleString("en-US")}</span>
              ))}
            </div>
            <div className="op-days">
              {days.map((d, i) => {
                const said = PARTS.filter((p) => d[p.key]).map((p) => `${d[p.key]} ${p.name.toLowerCase()}`);
                return (
                  <div
                    key={d.day}
                    className={`op-day ${i > days.length / 2 ? "late" : ""}`}
                    tabIndex={0}
                    role="img"
                    aria-label={`${dayName(d.day, true)}: ${said.join(", ") || "no runs"}`}
                  >
                    <div className="op-stack" style={{ height: `${(d.runs / top) * 100}%` }}>
                      {PARTS.filter((p) => d[p.key]).map((p) => (
                        <i key={p.key} className={p.key} style={{ flexGrow: d[p.key] }} />
                      ))}
                    </div>
                    {i % every === 0 && <em className={(i / every) % 2 ? "odd" : undefined}>{dayName(d.day)}</em>}
                    <div className="op-tip" aria-hidden="true">
                      <b>{dayName(d.day, true)}</b>
                      {PARTS.filter((p) => d[p.key]).map((p) => (
                        <span key={p.key}>
                          <i className={p.key} /> {p.name} <strong>{d[p.key]}</strong>
                        </span>
                      ))}
                      <span>{d.runs ? `Cost ${fmtUsd(d.cost)}` : "No runs"}</span>
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
          <div className="op-legend">
            {PARTS.map((p) => (
              <span key={p.key}>
                <i className={p.key} /> {p.name}
              </span>
            ))}
          </div>
        </>
      )}
    </section>
  );
}

export function AttentionList({ items, canManage, busy, onKnown, oneAgent }: {
  items: Attention[];
  canManage?: boolean;
  busy?: boolean;
  onKnown?: (a: Attention) => void;
  oneAgent?: boolean;
}) {
  const open = items.filter((a) => !a.known);
  const known = items.filter((a) => a.known);
  if (!items.length)
    return (
      <p className="op-fine">
        <CheckIcon size={14} /> Nothing needs attention.
      </p>
    );
  const line = (a: Attention) => (
    <li key={`${a.kind} ${a.target}`} className={a.known ? "known" : ""}>
      <span className="op-mark" aria-hidden="true">
        <AlertIcon size={14} />
      </span>
      <span className="grow">
        <b>
          {a.title}
          {!oneAgent && (
            <>
              : <Link to={`/agents/${a.agentId}?tab=health`}>{a.agentName}</Link>
            </>
          )}
        </b>
        <span>
          {a.detail} <span className="dim">Since {ago(a.since)}.</span>
          {a.known && <span className="dim"> {a.known.by || "Someone"} knows about it.</span>}
        </span>
      </span>
      <span className="op-do">
        {a.kind === "approval_waiting" ? (
          <Link className="btn btn-sm" to="/approvals">
            Open approvals
          </Link>
        ) : a.kind === "not_started" ? (
          <Link className="btn btn-sm" to="/audit">
            Open audit trail
          </Link>
        ) : a.kind === "cost" ? (
          <Link className="btn btn-sm" to="/usage">
            Open usage
          </Link>
        ) : (
          a.runId && (
            <Link className="btn btn-sm" to={`/runs/${a.runId}`}>
              Open the run
            </Link>
          )
        )}
        {canManage && onKnown && !a.known && (
          <button className="btn btn-sm btn-ghost" disabled={busy} onClick={() => onKnown(a)} aria-label={`I know about this: ${a.title}, ${a.agentName}`}>
            I know about this
          </button>
        )}
      </span>
    </li>
  );
  return (
    <>
      {open.length ? <ul className="op-attention">{open.map(line)}</ul> : <p className="op-fine"><CheckIcon size={14} /> Nothing new.</p>}
      {known.length > 0 && (
        <details className="op-known">
          <summary>
            {known.length} already known about
          </summary>
          <ul className="op-attention">{known.map(line)}</ul>
        </details>
      )}
    </>
  );
}

/** Why runs failed, the actions they used and the skills they opened. */
export function Reasons({ health }: { health: Health }) {
  const unknown = health.unknownOutcomes.open + health.unknownOutcomes.settled;
  return (
    <>
      <section className="ux-card" aria-label="Why runs failed">
        <div className="ux-card-head">
          <div>
            <h2>Why runs failed</h2>
            <span>The most common reasons first. Each opens the latest run it stopped.</span>
          </div>
        </div>
        {health.failures.length ? (
          <ul className="op-reasons">
            {health.failures.map((f) => (
              <li key={f.reason}>
                <Link className="grow" to={`/runs/${f.runId}`}>
                  {f.reason}
                </Link>
                <span>
                  {f.runs} {f.runs === 1 ? "run" : "runs"} · {ago(f.lastAt)}
                </span>
              </li>
            ))}
          </ul>
        ) : (
          <p className="dim op-none">No run failed in this period.</p>
        )}
        {unknown > 0 && (
          <p className="dim op-none">
            {unknown} {unknown === 1 ? "action" : "actions"} may or may not have happened; {health.unknownOutcomes.settled} settled by a
            person since.
          </p>
        )}
      </section>
      <section className="ux-card" aria-label="Actions">
        <div className="ux-card-head">
          <div>
            <h2>Actions</h2>
            <span>What agents did, how often it went wrong, and how long it took. An agent can often recover from a failed action.</span>
          </div>
        </div>
        {health.tools.length ? (
          <div className="op-scroll">
            <table className="op-table">
              <thead>
                <tr>
                  <th>Action</th>
                  <th className="num">Times</th>
                  <th className="num">Failed</th>
                  <th className="num">Typical time</th>
                  <th className="num">95 in 100 within</th>
                </tr>
              </thead>
              <tbody>
                {health.tools.map((t) => (
                  <tr key={t.tool}>
                    <td>{t.label}</td>
                    <td className="num">{t.calls.toLocaleString("en-US")}</td>
                    <td className="num">{t.errors ? `${t.errors} (${percent(t.errors / t.calls)})` : "0"}</td>
                    <td className="num">{took(t.ms / 1000)}</td>
                    <td className="num">{took(t.msP95 / 1000)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="dim op-none">No actions in this period.</p>
        )}
      </section>
      {health.skills.length > 0 && (
        <section className="ux-card" aria-label="Skills opened">
          <div className="ux-card-head">
            <div>
              <h2>Skills opened</h2>
              <span>How many runs opened each skill, out of {health.now.runs.toLocaleString("en-US")}.</span>
            </div>
          </div>
          <ul className="op-reasons">
            {health.skills.map((s) => (
              <li key={s.skill}>
                <span className="grow">{s.skill}</span>
                <span>
                  {s.runs} {s.runs === 1 ? "run" : "runs"} ({percent(s.runs / Math.max(1, health.now.runs))})
                </span>
              </li>
            ))}
          </ul>
        </section>
      )}
    </>
  );
}
