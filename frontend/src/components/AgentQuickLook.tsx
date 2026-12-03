import { Link } from "react-router-dom";
import { useEffect, useRef } from "react";
import { useAgentSummary } from "@/api/queries";
import { ChatIcon, RunIcon } from "@/components/icons";
import { cap, legacy, RUN_STATE, statusOf } from "@/lib/agents";
import { formatWhen } from "@/lib/format";

/**
 * A side panel with what an agent does and how it has been running, without
 * leaving the list: the Next.js app's QuickLook. It shows the live version (the
 * draft for an agent never published), and each tool's gate as it really behaves.
 */
export function AgentQuickLook({ id, timezone, onClose }: { id: string; timezone: string; onClose: () => void }) {
  const q = useAgentSummary(id);
  const closeRef = useRef<HTMLButtonElement>(null);
  // Keyboard users land in the panel, not behind it.
  useEffect(() => closeRef.current?.focus(), [id]);

  const d = q.data;
  const a = d?.agent;
  const s = a ? statusOf(a) : null;
  return (
    <>
      <div className="al-peek-back" onClick={onClose} />
      <aside className="al-peek" role="dialog" aria-label="Agent quick look">
        <div className="al-peek-head">
          <div className="eyebrow">Quick look</div>
          <button ref={closeRef} className="icon-act" onClick={onClose} aria-label="Close quick look" title="Close">
            ✕
          </button>
        </div>
        {q.isError && <div className="error">{q.error.message || "This agent could not be loaded."}</div>}
        {q.isPending && <div className="note">Loading…</div>}
        {a && d && s && (
          <div className="al-peek-body">
            <h2 className="al-peek-title">{a.name}</h2>
            <div className="al-peek-line">
              <span className={`pill ${s.cls}`}>{s.label}</span>
              <span className="al-type">{cap(a.archetype)}</span>
              {a.domain && <span className="al-small dim">{a.domain}</span>}
            </div>
            {a.description && <p className="al-peek-desc">{a.description}</p>}

            <dl className="al-peek-facts">
              <dt>Trigger</dt>
              <dd>
                {a.trigger?.type === "schedule"
                  ? `${a.trigger.schedule || "On a schedule"}${a.next_run_at ? ` · next ${formatWhen(a.next_run_at, timezone)}` : ""}`
                  : a.trigger?.type === "event"
                    ? "On an event"
                    : "Run by hand"}
              </dd>
              <dt>Owner</dt>
              <dd>{a.owner_name ?? "—"}</dd>
              <dt>Updated</dt>
              <dd>{formatWhen(a.updated_at, timezone)}</dd>
              <dt>Steps</dt>
              <dd>{a.steps}</dd>
            </dl>
            {a.schedule_caveat && a.status === "published" && <p className="al-small dim">{a.schedule_caveat}</p>}

            <div className="eyebrow al-peek-h">Tools ({d.tools.length})</div>
            {d.tools.length ? (
              <ul className="al-peek-list">
                {d.tools.map((t) => (
                  <li key={t.id}>
                    {t.label}
                    <span className={`al-gate ${t.gate === "approval" ? "gated" : ""}`}>
                      {t.gate === "approval" ? "needs approval" : "automatic"}
                    </span>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="al-small dim">No tools granted.</p>
            )}

            <div className="eyebrow al-peek-h">Data &amp; skills</div>
            <p className="al-small">
              {d.sources.length ? d.sources.map((x) => x.name).join(", ") : "No connections"}
              {" · "}
              {d.skills.length
                ? d.skills.map((x) => `${x.label}${x.status === "retired" ? " (retired)" : ""}`).join(", ")
                : "no skills"}
            </p>
            {a.inputs.length > 0 && <p className="al-small dim">Asks for: {a.inputs.join(", ")}</p>}

            <div className="eyebrow al-peek-h">Recent runs ({d.runCount})</div>
            {d.runs.length ? (
              <ul className="al-peek-list">
                {d.runs.map((r) => {
                  const st = RUN_STATE[r.status] ?? { label: r.status, cls: "" };
                  return (
                    <li key={r.id}>
                      <Link to={`/runs/${r.id}`} className="al-peek-run">
                        <span className={`al-dot ${st.cls}`} /> {st.label}
                      </Link>
                      <span className="al-small dim">{formatWhen(r.started_at, timezone)}</span>
                    </li>
                  );
                })}
              </ul>
            ) : (
              <p className="al-small dim">It has not run yet.</p>
            )}

            <div className="al-peek-foot">
              <a href={legacy(`/agents/${a.id}`)} className="btn">
                Open builder
              </a>
              {a.status !== "retired" && (
                <>
                  <Link to={`/agents/${a.id}/run`} className="btn">
                    <RunIcon /> Run form
                  </Link>
                  <a href={legacy(`/agents/${a.id}/chat`)} className="btn btn-primary">
                    <ChatIcon /> Chat
                  </a>
                </>
              )}
            </div>
          </div>
        )}
      </aside>
    </>
  );
}
