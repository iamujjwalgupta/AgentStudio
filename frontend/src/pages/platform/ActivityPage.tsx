import { useEffect, useState } from "react";
import { useDownloadTrail, usePlatformGet, type PlatformEvent } from "@/api/platform";
import { Problem, Skeleton } from "@/components/bits";
import { ExportIcon } from "@/components/icons";
import { formatWhen } from "@/lib/format";
import { HERE } from "./format";

const LABEL: Record<string, string> = {
  why: "reason", runsStopped: "runs stopped", member: "account", reason: "reason", owner: "owner", name: "name", for: "for",
  hours: "hours", agent: "agent", runId: "run", signUps: "sign-ups", signUpDomains: "sign-up domains", creators: "who creates workspaces",
  monthlyUsd: "monthly limit in dollars", providers: "AI providers", models: "models", mcp: "MCP servers", a2a: "outside agents",
};
const word = (v: unknown): string =>
  v === null || v === undefined || v === ""
    ? "none"
    : Array.isArray(v)
      ? v.length ? v.map(word).join(", ") : "none"
      : typeof v === "object"
        ? Object.entries(v as object).map(([k, x]) => `${k} ${word(x)}`).join(", ")
        : String(v);

/** What an event's detail says, as a sentence: "monthly limit in dollars: none → 500". */
export function detailText(detail: Record<string, unknown> | null): string {
  if (!detail) return "";
  if ("from" in detail && "to" in detail) return `${word(detail.from)} → ${word(detail.to)}`;
  return Object.entries(detail)
    .map(([k, v]) => {
      const change = v && typeof v === "object" && "from" in v && "to" in v ? (v as { from: unknown; to: unknown }) : null;
      return `${LABEL[k] ?? k}: ${change ? `${word(change.from)} → ${word(change.to)}` : word(v)}`;
    })
    .join(" · ");
}

/** What platform administrators did, newest first. */
export function ActivityPage() {
  const [q, setQ] = useState("");
  const [days, setDays] = useState(30);
  // The pages before this one, so that Newer can go back to them.
  const [before, setBefore] = useState<string[]>([]);
  useEffect(() => setBefore([]), [q, days]);
  const query = new URLSearchParams({ q, days: String(days) }).toString();
  const at = before[before.length - 1];
  const trail = usePlatformGet<{ events: PlatformEvent[]; next: string | null }>(`/audit?${query}${at ? `&before=${at}` : ""}`);
  const download = useDownloadTrail();
  const d = trail.data;
  return (
    <div className="page mb">
      <header className="page-head">
        <div>
          <div className="eyebrow">Administration</div>
          <h1>Activity</h1>
          <p className="sub" style={{ maxWidth: 780 }}>
            Everything administrators did, with what it was before. It cannot be changed or deleted here. What is done to a
            workspace is in that workspace&rsquo;s own audit trail too.
          </p>
        </div>
        <button className="btn" disabled={download.isPending} onClick={() => download.mutate(query)}>
          <ExportIcon size={13} /> {download.isPending ? "Preparing…" : "Download CSV"}
        </button>
      </header>
      <div className="pf-bar">
        <input className="input" type="search" aria-label="Search activity" placeholder="Search by action, person or workspace" value={q} onChange={(e) => setQ(e.target.value)} />
        <select className="input" aria-label="Period" value={days} onChange={(e) => setDays(Number(e.target.value))}>
          <option value={7}>Last 7 days</option>
          <option value={30}>Last 30 days</option>
          <option value={90}>Last 90 days</option>
          <option value={0}>All time</option>
        </select>
      </div>
      <Problem>{trail.error?.message || download.error?.message}</Problem>
      {!d && trail.isPending && <Skeleton />}
      {d && !d.events.length && <div className="mb-empty-invites">Nothing in this period.</div>}
      {d && d.events.length > 0 && (
        <div className="al-table pf-table pf-trail" role="table" aria-label="Activity">
          <div className="al-row al-head" role="row">
            {["When", "Who", "What", "Details"].map((h) => (
              <div key={h} role="columnheader">{h}</div>
            ))}
          </div>
          {d.events.map((e) => (
            <div key={e.id} className="al-row" role="row">
              <div className="al-small" role="cell">{formatWhen(e.at, HERE)}</div>
              <div className="al-small" role="cell">{e.actor}</div>
              <div role="cell" style={{ fontSize: 13 }}>
                {e.action}
                {e.workspace && <div className="al-small dim">{e.workspace.name}</div>}
              </div>
              <div className="al-small dim" role="cell">{detailText(e.detail)}</div>
            </div>
          ))}
        </div>
      )}
      {d && (before.length > 0 || d.next) && (
        <div className="pf-foot">
          <button className="btn btn-sm" disabled={!before.length} onClick={() => setBefore((b) => b.slice(0, -1))}>
            Newer
          </button>
          <button className="btn btn-sm" disabled={!d.next} onClick={() => d.next && setBefore((b) => [...b, d.next!])}>
            Older
          </button>
        </div>
      )}
    </div>
  );
}
