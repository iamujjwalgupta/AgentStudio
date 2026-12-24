import { useState } from "react";
import { ActionPreview } from "@/components/ActionPreview";
import { useTimeZone } from "@/components/Time";
import { formatCalendarDay, formatDateTime, offsetText } from "@/lib/time";

/**
 * What approving a held action would do, as the person deciding needs to see it: the
 * change in business terms first, worked out by the platform from the data (how many
 * records, which, each value before and after, their total), the agent's reason, and
 * the statement itself only under "Technical details". Styles live in approvals.css (aim-*).
 */

export type Impact = {
  kind: "update" | "delete" | "insert";
  table: string;
  count: number;
  key: string[];
  identify: string[];
  changes: { column: string; from: string[]; to: string[] }[];
  rows: { fields: Record<string, unknown>; before?: Record<string, unknown>; after?: Record<string, unknown> }[];
  truncated: boolean;
  total: { column: string; value: string } | null;
  summary: string;
  connection?: string;
  /** On an outcome check: what is asked (app/engine/outcome_checks.py). Alone when the action had no preview. */
  outcomeCheck?: OutcomeCheck;
};

export type OutcomeCheck = {
  key: string;
  label: string;
  attemptedAt?: string;
  verifyHint?: string;
  attempt?: number;
  approvedBy?: string;
  answer?: "happened" | "did_not_happen" | "stop";
};

/** A database change worked out before approval: an impact can also carry only an outcome check. */
const changeOf = (impact?: Impact | null) =>
  impact && Array.isArray(impact.rows) && Array.isArray(impact.changes) && Array.isArray(impact.identify) ? impact : null;

const ROWS_SHOWN = 10;
const ISO = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/;
const MIDNIGHT = /T00:00:00(\.000)?Z$/;
/** Columns stamped with when the change happens: a consequence, not part of the decision. */
const STAMP = /(_at|_on|_time|updated|modified)$/i;
const empty = (v: unknown) => v === null || v === undefined || v === "";
const MONEY = /amount|total|value|price/i;

export const humanize = (s: string) => s.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());

/** The heading for a held action: what it does, else what the action is called. */
export const approvalTitle = (a: { impact?: Impact | null; label?: string; tool_label?: string; tool?: string }) =>
  a.impact?.summary ?? a.tool_label ?? a.label ?? a.tool ?? "Action";

function shown(v: unknown, tz: string): string {
  if (v === true) return "Yes";
  if (v === false) return "No";
  if (v === null || v === undefined || v === "") return "—";
  if (typeof v === "string" && ISO.test(v))
    return MIDNIGHT.test(v) ? formatCalendarDay(v) : `${formatDateTime(v, tz)} (${offsetText(tz, new Date(v))})`;
  return typeof v === "object" ? JSON.stringify(v) : String(v);
}

function amount(v: string) {
  const n = Number(v);
  return Number.isFinite(n) ? n.toLocaleString("en-IN", { style: "currency", currency: "INR" }) : v;
}

function Change({ c }: { c: Impact["changes"][number] }) {
  // A value that differs record by record (a reason per invoice) is read in the table.
  const perRecord = c.to.length > 1 || c.to.some((v) => v.length > 40);
  return (
    <span className="aim-chip">
      <b>{humanize(c.column)}</b>{" "}
      {STAMP.test(c.column) ? (
        <span className="aim-dim">set to the time it runs</span>
      ) : perRecord ? (
        <span className="aim-dim">set per record</span>
      ) : (
        <>
          {c.from.length ? c.from.join(", ") : "—"} <span className="aim-arrow">→</span> {c.to.join(", ")}
        </>
      )}
    </span>
  );
}

export function ApprovalImpact({
  tool,
  payload,
  impact: given,
  toolLabel,
}: {
  tool: string;
  payload: unknown;
  impact?: Impact | null;
  toolLabel: string;
}) {
  const [all, setAll] = useState(false);
  const tz = useTimeZone();
  const impact = changeOf(given);
  const purpose = payload && typeof payload === "object" ? (payload as Record<string, unknown>).purpose : undefined;
  const why = typeof purpose === "string" && purpose.trim() ? (
    <p className="aim-why">
      <b>Why</b> {purpose}
    </p>
  ) : null;

  if (!impact) {
    return (
      <div className="aim">
        {why}
        <ActionPreview tool={tool} p={payload} />
      </div>
    );
  }

  const changed = impact.changes.map((c) => c.column).filter((c) => !STAMP.test(c));
  const records = all ? impact.rows : impact.rows.slice(0, ROWS_SHOWN);
  const noun = impact.count === 1 ? impact.table.replace(/_/g, " ").replace(/s$/, "") : impact.table.replace(/_/g, " ");
  return (
    <div className="aim">
      {why}
      <dl className="aim-facts">
        <div>
          <dt>Records</dt>
          <dd>
            {impact.count} {noun}
          </dd>
        </div>
        {impact.total && (
          <div>
            <dt>Total {humanize(impact.total.column).toLowerCase()}</dt>
            <dd>{amount(impact.total.value)}</dd>
          </div>
        )}
        {impact.connection && (
          <div>
            <dt>In</dt>
            <dd>{impact.connection}</dd>
          </div>
        )}
      </dl>

      {impact.changes.length > 0 && (
        <div className="aim-changes" aria-label="What changes">
          {impact.changes.map((c) => (
            <Change key={c.column} c={c} />
          ))}
        </div>
      )}

      <div className="aim-table-wrap">
        <table className="aim-table">
          <thead>
            <tr>
              {impact.identify.map((f) => (
                <th key={f}>{humanize(f)}</th>
              ))}
              {changed.map((f) => (
                <th key={f}>{humanize(f)}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {records.map((r, i) => (
              <tr key={i}>
                {impact.identify.map((f) => (
                  <td key={f} className={MONEY.test(f) ? "aim-num" : undefined}>
                    {MONEY.test(f) && !empty(r.fields[f]) ? amount(String(r.fields[f])) : shown(r.fields[f], tz)}
                  </td>
                ))}
                {changed.map((f) => (
                  <td key={f} className="aim-change">
                    {!empty(r.before?.[f]) && (
                      <>
                        <span className="aim-before">{shown(r.before?.[f], tz)}</span>
                        <span className="aim-arrow"> → </span>
                      </>
                    )}
                    <span className="aim-after">{shown(r.after?.[f], tz)}</span>
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {(impact.rows.length > ROWS_SHOWN || impact.truncated) && (
        <button className="aim-more" onClick={() => setAll(!all)}>
          {all ? "Show fewer" : `Show all ${impact.truncated ? `${impact.rows.length} of ${impact.count}` : impact.rows.length}`}
        </button>
      )}

      <details className="aim-tech">
        <summary>Technical details</summary>
        <p className="aim-dim">
          Action: {toolLabel} ({tool}). Worked out by running the change and undoing it, before you were asked; if
          the records change before it runs, nothing is changed.
        </p>
        <ActionPreview tool={tool} p={payload} />
      </details>
    </div>
  );
}
