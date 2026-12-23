import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import type { Approval } from "@/api/client";
import { useApprovals, useDecideApproval, useSkillDownloads } from "@/api/queries";
import { useCurrentUser } from "@/app/RequireAuth";
import { ApprovalImpact, approvalTitle } from "@/components/ApprovalImpact";
import { AlertIcon, BookIcon, CheckIcon, ClockIcon, CrossIcon, ShieldIcon } from "@/components/icons";
import { OutcomeCheckCard, checkTitle, decisionLabel, isOutcomeCheck, isWithdrawn } from "@/components/OutcomeCheck";
import { OutsideTextWarning } from "@/components/OutsideTextWarning";
import { Pagination } from "@/components/Pagination";
import SkillFromCorrectionModal, { type CorrectionModalContext } from "@/components/SkillFromCorrectionModal";
import { SkillDownloadRequests } from "@/components/SkillDownloadRequests";

/**
 * Approvals: actions agents have paused on until a person decides, what each would
 * do, and the decisions already made. The Next.js app's ApprovalsInbox.
 *
 * A rejection can be turned into a skill ("teach"), here or from the decided list.
 *
 * Outcome checks ("Did this happen?") wait here too, listed first: a run stopped mid-action
 * and asks whether it took effect. They are answered, never approved (OutcomeCheck.tsx).
 */

const RISK: Record<string, { label: string; cls: string }> = {
  high: { label: "High risk", cls: "high" },
  medium: { label: "Medium risk", cls: "medium" },
  low: { label: "Low risk", cls: "low" },
};

function ago(iso: string) {
  const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min`;
  if (s < 86400) return `${Math.floor(s / 3600)} h`;
  return `${Math.floor(s / 86400)} d`;
}

const when = (iso?: string | null) =>
  iso ? new Date(iso).toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "—";

type Tab = "pending" | "decided" | "downloads";
type Notice = { text: string; href?: string; link?: string };

export function ApprovalsPage() {
  const me = useCurrentUser();
  const pendingQ = useApprovals("pending");
  const decidedQ = useApprovals("decided");
  const decide = useDecideApproval();
  const [tab, setTab] = useState<Tab>("pending");
  const [notice, setNotice] = useState<Notice | null>(null);
  const [error, setError] = useState("");
  // The correction being turned into a skill, while its dialog is open.
  const [teachFor, setTeachFor] = useState<CorrectionModalContext | null>(null);
  const [notes, setNotes] = useState<Record<string, string>>({});
  const [selected, setSelected] = useState<string | null>(null);
  // Whose exact data is open: another selection shows its own preview, closed.
  const [rawFor, setRawFor] = useState<string | null>(null);

  // The decided list's own search, outcome filter and paging.
  const [term, setTerm] = useState("");
  const [outcome, setOutcome] = useState<"" | "approved" | "rejected">("");
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(25);

  const pending = pendingQ.data?.approvals ?? [];
  const decided = decidedQ.data?.approvals ?? [];

  // Keep a selection while there is something to select.
  useEffect(() => {
    if (!pending.length) setSelected(null);
    else if (!selected || !pending.some((a) => a.id === selected)) setSelected(pending[0]!.id);
  }, [pending, selected]);
  useEffect(() => setPage(1), [term, outcome, pageSize]);

  const current = pending.find((a) => a.id === selected) ?? null;
  const checks = pending.filter(isOutcomeCheck);
  const titleOf = (a: Approval) => (isOutcomeCheck(a) ? checkTitle(a) : approvalTitle(a));
  const showRaw = !!current && rawFor === current.id;
  const mineToDecide = pending.filter((a) => a.canDecide).length;
  const oldest = pending.length
    ? pending.reduce((o, a) => (new Date(a.created_at) < new Date(o.created_at) ? a : o))
    : null;
  const weekAgo = Date.now() - 7 * 864e5;
  const decidedWeek = decided.filter((a) => a.decided_at && new Date(a.decided_at).getTime() > weekAgo);

  const run = (a: Approval, decision: "approved" | "rejected", teach = false) => {
    const note = (notes[a.id] ?? "").trim();
    if (teach && !note) {
      setError("Write what the agent got wrong in the note first — that is what the skill is made from.");
      return;
    }
    setError("");
    setNotice(null);
    decide.mutate(
      { id: a.id, decision, comment: note },
      {
        onSuccess: (r) => {
          const text = r.resumeError
            ? `Recorded, but the run could not carry on: ${r.resumeError}`
            : decision === "approved"
              ? `Approved. ${a.agent_name} carried out “${approvalTitle(a)}” and carried on.`
              : `Rejected. ${a.agent_name} was told why and carried on without it.`;
          setNotice({ text });
          if (teach) {
            setTeachFor({ approvalId: a.id, agentId: a.agent_id, agentName: a.agent_name, tool: a.tool, payload: a.payload, comment: note });
          }
        },
        onError: (e) => setError(e.message || "The decision could not be recorded."),
      },
    );
  };

  const shownDecided = useMemo(() => {
    const n = term.trim().toLowerCase();
    return decided.filter(
      (a) =>
        (!outcome || a.status === outcome) &&
        (!n ||
          [a.agent_name, a.tool_label, a.tool, a.decided_by_name, a.comment, decisionLabel(a).label].some((v) =>
            (v || "").toLowerCase().includes(n),
          )),
    );
  }, [decided, term, outcome]);
  const pageRows = shownDecided.slice((page - 1) * pageSize, page * pageSize);

  // Skill download requests: for the owner and admins, who decide them.
  const downloadsQ = useSkillDownloads("pending", me.can_publish);
  const downloadCount = downloadsQ.data?.length ?? 0;

  const stats: { key: Tab; label: string; value: string | number; tone?: string; hint?: string }[] = [
    {
      key: "pending",
      label: "Waiting for a decision",
      value: pending.length,
      tone: pending.length ? "warn" : "",
      hint: pending.length && mineToDecide < pending.length ? `${mineToDecide} you can decide` : undefined,
    },
    ...(checks.length
      ? [{ key: "pending" as Tab, label: "Need a check", value: checks.length, tone: "warn", hint: "a run stopped mid-action" }]
      : []),
    { key: "pending", label: "Waiting longest", value: oldest ? ago(oldest.created_at) : "—" },
    { key: "decided", label: "Decided in the last 7 days", value: decidedWeek.length },
    { key: "decided", label: "Rejected in the last 7 days", value: decidedWeek.filter((a) => a.status === "rejected").length },
    ...(me.can_publish
      ? [{ key: "downloads" as Tab, label: "Skill downloads waiting", value: downloadCount, tone: downloadCount ? "warn" : "" }]
      : []),
  ];
  const busy = decide.isPending ? decide.variables?.id : null;
  const loadError = pendingQ.error;

  return (
    <div className="page apx">
      <header className="page-head">
        <div>
          <div className="eyebrow">Agent Studio</div>
          <h1>Approvals</h1>
          <p className="sub" style={{ maxWidth: 820 }}>
            Actions agents have paused on until a person decides. You see exactly what would be sent or changed; approve to
            let it happen, or reject to have the agent carry on without it.
          </p>
        </div>
      </header>

      <div className="al-summary" role="group" aria-label="Approvals summary">
        {stats.map((s) => (
          <button
            key={s.label}
            className={`al-stat ${s.tone ?? ""} ${tab === s.key && s.label === stats.find((x) => x.key === tab)?.label ? "on" : ""}`}
            onClick={() => setTab(s.key)}
          >
            <span className="v">{s.value}</span>
            <span className="l">
              {s.label}
              {s.hint ? ` · ${s.hint}` : ""}
            </span>
          </button>
        ))}
      </div>

      <div className="apx-tabs" role="tablist">
        <button role="tab" aria-selected={tab === "pending"} className={tab === "pending" ? "on" : ""} onClick={() => setTab("pending")}>
          Waiting {pending.length > 0 && <span className="warn">{pending.length}</span>}
        </button>
        <button role="tab" aria-selected={tab === "decided"} className={tab === "decided" ? "on" : ""} onClick={() => setTab("decided")}>
          Decided <span>{decided.length}</span>
        </button>
        {me.can_publish && (
          <button role="tab" aria-selected={tab === "downloads"} className={tab === "downloads" ? "on" : ""} onClick={() => setTab("downloads")}>
            Skill downloads {downloadCount > 0 && <span className="warn">{downloadCount}</span>}
          </button>
        )}
      </div>

      {notice && (
        <div className="apx-notice" role="status">
          <CheckIcon size={13} />
          <span className="grow">{notice.text}</span>
          {notice.href && (
            <a href={notice.href} className="btn btn-sm">
              {notice.link}
            </a>
          )}
          <button onClick={() => setNotice(null)} aria-label="Dismiss">
            <CrossIcon size={11} />
          </button>
        </div>
      )}
      {(error || loadError) && (
        <div className="error" role="alert" style={{ marginBottom: 12 }}>
          {error || `The approval queue could not be loaded: ${loadError?.message}`}
        </div>
      )}

      {tab === "downloads" ? (
        <SkillDownloadRequests />
      ) : pendingQ.isPending ? (
        <div className="apx-skel" aria-busy="true">
          <span />
          <span />
          <span />
        </div>
      ) : tab === "pending" ? (
        !pending.length ? (
          <div className="apx-empty">
            <span className="apx-empty-ic">
              <ShieldIcon size={22} />
            </span>
            <h3>Nothing is waiting</h3>
            <p>
              When an agent reaches an action set to need approval — sending an email, changing data, posting a message — it
              stops here and waits until someone decides.
            </p>
          </div>
        ) : (
          <div className="apx-inbox">
            <ul className="apx-list" aria-label="Waiting for a decision">
              {pending.map((a) => (
                <li key={a.id}>
                  <button className={a.id === selected ? "on" : ""} onClick={() => setSelected(a.id)} aria-pressed={a.id === selected}>
                    <span className={`apx-risk-dot ${a.tool_risk}`} title={RISK[a.tool_risk]?.label} />
                    <span className="grow">
                      <b>{titleOf(a)}</b>
                      <span>{a.agent_name}</span>
                    </span>
                    {isOutcomeCheck(a) && <span className="apx-kind">Check</span>}
                    <span className="apx-age">
                      <ClockIcon size={11} /> {ago(a.created_at)}
                    </span>
                    {!a.canDecide && (
                      <span className="apx-cant" title={a.blocked ?? ""}>
                        view only
                      </span>
                    )}
                  </button>
                </li>
              ))}
            </ul>

            {current && isOutcomeCheck(current) && (
              <section className="apx-detail" aria-label="Selected outcome check">
                <OutcomeCheckCard
                  key={current.id}
                  a={current}
                  agentName={current.agent_name}
                  meta={
                    <>
                      <Link to={`/agents/${current.agent_id}`}>{current.agent_name}</Link>
                      <span>·</span>
                      <Link to={`/runs/${current.run_id}`}>Open the run</Link>
                      {current.started_by_name && (
                        <>
                          <span>·</span>
                          <span>started by {current.started_by_name}</span>
                        </>
                      )}
                      <span>·</span>
                      <span>waiting {ago(current.created_at)}</span>
                    </>
                  }
                  onAnswered={(text) => {
                    setError("");
                    setNotice({ text });
                  }}
                />
              </section>
            )}
            {current && !isOutcomeCheck(current) && (
              <section className="apx-detail" aria-label="Selected approval">
                <div className="apx-detail-head">
                  <div className="grow">
                    <div className="apx-kicker">
                      <span className={`apx-risk ${current.tool_risk}`}>{RISK[current.tool_risk]?.label}</span>
                      <span>
                        waiting {ago(current.created_at)} · since {when(current.created_at)}
                      </span>
                    </div>
                    <h2>{approvalTitle(current)}</h2>
                    <div className="apx-meta">
                      <Link to={`/agents/${current.agent_id}`}>{current.agent_name}</Link>
                      <span>·</span>
                      <Link to={`/runs/${current.run_id}`}>Open the run</Link>
                      {current.started_by_name && (
                        <>
                          <span>·</span>
                          <span>started by {current.started_by_name}</span>
                        </>
                      )}
                      {current.parent_agent_name && (
                        <>
                          <span>·</span>
                          <span>
                            delegated by <Link to={`/runs/${current.parent_run_id}`}>{current.parent_agent_name}</Link>
                          </span>
                        </>
                      )}
                    </div>
                  </div>
                </div>

                {current.run_input?.trim() && (
                  <div className="apx-block">
                    <span className="apx-label">What the agent was asked to do</span>
                    <p className="apx-task">
                      {current.run_input.length > 600 ? `${current.run_input.slice(0, 600)}…` : current.run_input}
                    </p>
                  </div>
                )}

                <div className="apx-block">
                  <span className="apx-label">What would happen if you approve</span>
                  <OutsideTextWarning warnings={current.warnings} />
                  <div className="apx-preview">
                    <ApprovalImpact tool={current.tool} payload={current.payload} impact={current.impact} toolLabel={current.tool_label} />
                  </div>
                  {/* With an impact, the statement is already under Technical details. */}
                  {!current.impact && (
                    <>
                      <button className="apx-raw-toggle" onClick={() => setRawFor(showRaw ? null : current.id)}>
                        {showRaw ? "Hide" : "Show"} the exact data
                      </button>
                      {showRaw && <pre className="apv-code">{JSON.stringify(current.payload, null, 2)}</pre>}
                    </>
                  )}
                </div>

                {current.blocked ? (
                  <div className="apx-blocked">
                    <ShieldIcon size={14} /> {current.blocked}
                  </div>
                ) : (
                  <div className="apx-decide">
                    {current.selfWouldApprove && (
                      <div className="apx-self">
                        <AlertIcon size={13} /> You started this run and nobody else here can decide it, so this is recorded
                        as a self-approval. Give someone the approver role to keep the two duties apart.
                      </div>
                    )}
                    <label className="apx-label" htmlFor="apx-note">
                      Note <em>— optional when approving; when rejecting, the agent is told this as the reason</em>
                    </label>
                    <textarea
                      id="apx-note"
                      className="textarea"
                      rows={2}
                      value={notes[current.id] ?? ""}
                      placeholder="e.g. Use the finance distribution list, not the whole company."
                      onChange={(e) => setNotes({ ...notes, [current.id]: e.target.value })}
                    />
                    <div className="apx-go">
                      <button
                        className="btn btn-ghost apx-teach"
                        onClick={() => run(current, "rejected", true)}
                        disabled={busy === current.id}
                        title="Reject, then turn your note into a skill so the agent does it right next time"
                      >
                        <BookIcon size={13} /> Reject and teach
                      </button>
                      <span className="grow" />
                      <button className="btn btn-danger" onClick={() => run(current, "rejected")} disabled={busy === current.id}>
                        <CrossIcon size={11} /> Reject
                      </button>
                      <button className="btn btn-primary" onClick={() => run(current, "approved")} disabled={busy === current.id}>
                        <CheckIcon size={13} /> {busy === current.id ? "Working…" : "Approve and continue"}
                      </button>
                    </div>
                  </div>
                )}
              </section>
            )}
          </div>
        )
      ) : (
        /* ---- decided ---- */
        <>
          <div className="al-toolbar">
            <div className="al-toolbar-row">
              <input
                className="input search al-search"
                value={term}
                onChange={(e) => setTerm(e.target.value)}
                placeholder="Search by agent, action, person or note"
                aria-label="Search decisions"
              />
              <select
                className="select-sm"
                value={outcome}
                onChange={(e) => setOutcome(e.target.value as "" | "approved" | "rejected")}
                aria-label="Outcome"
              >
                <option value="">All decisions</option>
                <option value="approved">Approved</option>
                <option value="rejected">Rejected</option>
              </select>
              <span className="al-count">
                {shownDecided.length} {shownDecided.length === 1 ? "decision" : "decisions"}
              </span>
            </div>
          </div>
          {!shownDecided.length ? (
            <div className="apx-empty">
              <h3>{decided.length ? "Nothing matches" : "No decisions yet"}</h3>
              <p>{decided.length ? "Try another search or outcome." : "Decided approvals are kept here with who decided and why."}</p>
            </div>
          ) : (
            <div className="al-table apx-table" role="table" aria-label="Decisions">
              <div className="al-row al-head" role="row">
                <div>Action</div>
                <div>Decision</div>
                <div>By</div>
                <div>When</div>
                <div>Note</div>
                <div />
              </div>
              {pageRows.map((a) => (
                <div key={a.id} className="al-row" role="row" style={{ cursor: "default" }}>
                  <div className="al-main">
                    <span className="al-name" style={{ cursor: "default" }}>
                      {titleOf(a)}
                    </span>
                    <div className="al-desc">
                      <Link to={`/agents/${a.agent_id}`}>{a.agent_name}</Link>
                    </div>
                  </div>
                  <div>
                    <span className={`pill ${decisionLabel(a).cls}`}>{decisionLabel(a).label}</span>
                    {a.self_approved && <div className="al-small dim">self-approved</div>}
                  </div>
                  <div className="al-small">{a.decided_by_name || "—"}</div>
                  <div className="al-small">{when(a.decided_at || a.created_at)}</div>
                  <div className="al-small apx-note-cell" title={a.comment || undefined}>
                    {a.comment || <span className="dim">—</span>}
                  </div>
                  <div className="al-actions">
                    <Link className="btn sm al-run" to={`/runs/${a.run_id}`}>
                      Run
                    </Link>
                    {a.status === "rejected" && !isOutcomeCheck(a) && !isWithdrawn(a) && (
                      <button
                        className="icon-act"
                        title="Turn this rejection into a skill"
                        aria-label="Turn into a skill"
                        onClick={() =>
                          setTeachFor({ approvalId: a.id, agentId: a.agent_id, agentName: a.agent_name, tool: a.tool, payload: a.payload, comment: a.comment || "The reviewer rejected this action." })
                        }
                      >
                        <BookIcon size={14} />
                      </button>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}
          {shownDecided.length > pageSize && (
            <Pagination
              currentPage={page}
              totalItems={shownDecided.length}
              pageSize={pageSize}
              onPageChange={setPage}
              onPageSizeChange={setPageSize}
              pageSizeOptions={[10, 25, 50]}
              itemLabel="decision"
              itemLabelPlural="decisions"
            />
          )}
          <p className="apx-foot-note">
            The last 50 decisions are shown. Every decision is also in the <Link to="/audit">Audit trail</Link>.
          </p>
        </>
      )}
      <SkillFromCorrectionModal
        isOpen={teachFor !== null}
        onClose={() => setTeachFor(null)}
        context={teachFor}
        onSaved={(skill, attached) => setNotice({ text: `Skill “${skill.label}” created${attached ? " and attached to the agent for future runs" : ""}.` })}
      />
    </div>
  );
}
