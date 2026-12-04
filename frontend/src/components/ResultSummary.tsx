import { useState, type ReactNode } from "react";
import { TableCard } from "@/components/deliverable/DeliverableView";
import { formatValue, type Deliverable } from "@/lib/deliverable";

/**
 * A run's result as a short card, shown first beside its files (the default since
 * Phase 0): a one-line headline, up to four figures, what was done (from the approval
 * records, never the model's words), what comes next, and buttons that open the
 * result's tables. Everything comes from the stored result: opening a table or the
 * dashboard never asks the model again. Styles: results.css (rs-*).
 */

const NEXT_SHOWN = 3;

export type Decision = { title: string; status: string; decidedBy?: string | null; comment?: string | null };

export function ResultSummary({
  d,
  decisions,
  answer,
  dashboard,
  onDashboard,
}: {
  d: Deliverable;
  decisions: Decision[];
  /** The agent's own final message, shown on request. */
  answer?: ReactNode;
  dashboard: boolean;
  onDashboard: () => void;
}) {
  const [open, setOpen] = useState<number | null>(null);
  const [full, setFull] = useState(false);
  const [allNext, setAllNext] = useState(false);
  const figures = d.kpis.slice(0, 4);
  const done = decisions.filter((x) => x.status === "approved" || x.status === "rejected");
  return (
    <section className="rs" aria-label="Result summary">
      <p className="rs-head">{d.summary || d.title}</p>
      {figures.length > 0 && (
        <div className="rs-figs">
          {figures.map((k) => (
            <div key={k.label} className={`rs-fig ${k.tone ?? ""}`}>
              <span>{k.label}</span>
              <b>{formatValue(k.value, k.format, d.currency)}</b>
              {k.note && <i>{k.note}</i>}
            </div>
          ))}
        </div>
      )}
      {done.map((x, i) => (
        <div key={i} className="rs-line">
          <span className="rs-k">{x.status === "approved" ? "Done" : "Not done"}</span>
          <span>
            {x.status === "approved" ? <span className="rs-ok">✓</span> : <span className="rs-no">✕</span>} {x.title}
            {x.decidedBy ? ` — ${x.status} by ${x.decidedBy}` : ` — ${x.status}`}
            {x.status === "rejected" && x.comment ? `: “${x.comment}”` : ""}
          </span>
        </div>
      ))}
      {d.actions.length > 0 && (
        <div className="rs-line">
          <span className="rs-k">Next</span>
          <div style={{ display: "grid", gap: 4 }}>
            <ul className="rs-next">
              {(allNext ? d.actions : d.actions.slice(0, NEXT_SHOWN)).map((a, i) => (
                <li key={i}>
                  {a.text}
                  {a.owner ? ` (${a.owner})` : ""}
                </li>
              ))}
            </ul>
            {d.actions.length > NEXT_SHOWN && (
              <button className="rs-more" onClick={() => setAllNext(!allNext)}>
                {allNext ? "Show fewer" : `+${d.actions.length - NEXT_SHOWN} more`}
              </button>
            )}
          </div>
        </div>
      )}
      <div className="rs-chips" role="group" aria-label="More detail">
        {d.tables.map((t, i) => (
          <button key={i} className={`rs-chip${open === i ? " on" : ""}`} onClick={() => setOpen(open === i ? null : i)} aria-expanded={open === i}>
            {t.title} ({t.truncated ?? t.rows.length})
          </button>
        ))}
        <button className={`rs-chip dim${dashboard ? " on" : ""}`} onClick={onDashboard} aria-expanded={dashboard}>
          {dashboard ? "Hide dashboard" : "Show as dashboard"}
        </button>
        {answer && (
          <button className={`rs-chip dim${full ? " on" : ""}`} onClick={() => setFull(!full)} aria-expanded={full}>
            Full answer
          </button>
        )}
      </div>
      {open !== null && d.tables[open] && (
        <div className="rs-table">
          <TableCard t={d.tables[open]} currency={d.currency} compact />
        </div>
      )}
      {full && answer && <div className="rs-answer">{answer}</div>}
    </section>
  );
}
