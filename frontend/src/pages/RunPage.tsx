import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { ApiError, type RunApproval, type RunDetail, type RunStep } from "@/api/client";
import { runKey, useCancelRun, useDecideApproval, useRun } from "@/api/queries";
import { ApprovalImpact, approvalTitle } from "@/components/ApprovalImpact";
import { OutcomeCheckCard, checkTitle, decisionLabel, isOutcomeCheck, isWithdrawn } from "@/components/OutcomeCheck";
import { DeliverableView } from "@/components/deliverable/DeliverableView";
import { OutsideTextWarning } from "@/components/OutsideTextWarning";
import { ResultSummary } from "@/components/ResultSummary";
import { RunFiles } from "@/components/RunFiles";
import { declaredExt } from "@/lib/builder/output";
import { runtimeOf } from "@/lib/builder/types";
import {
  AlertIcon,
  BookIcon,
  ChatIcon,
  CheckIcon,
  CopyIcon,
  CrossIcon,
  DocIcon,
  RunIcon,
  ShieldIcon,
  SparkIcon,
  WrenchIcon,
} from "@/components/icons";
import SkillFromCorrectionModal, { type CorrectionModalContext } from "@/components/SkillFromCorrectionModal";
import { SkillMarkdown } from "@/components/SkillMarkdown";
import { normalizeDeliverable } from "@/lib/deliverable";
import { CANCEL_CONFIRM, duration, money, statusOf, tokensText, TRIGGER, triggerKind } from "@/lib/runs";

/**
 * One run: what it was asked, each step as it happens, the actions it holds for a
 * person (decided here), its result and its written answer. A port of the Next.js
 * app's run page (src/components/RunView.tsx). It stays live from the run's feed,
 * and reads the run again every few seconds if the feed drops.
 */

// A run that has not ended, so can still be cancelled.
const OPEN = new Set(["running", "awaiting_approval", "awaiting_outcome_check"]);

const RISK: Record<string, string> = { high: "High risk", medium: "Medium risk", low: "Low risk" };
const when = (iso?: string | null) =>
  iso
    ? new Date(iso).toLocaleString("en-GB", {
        day: "numeric",
        month: "short",
        year: "numeric",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
      })
    : "—";

function StepIcon({ s }: { s: RunStep }) {
  if (s.status === "error") return <AlertIcon size={13} />;
  if (s.kind === "model") return <SparkIcon size={13} />;
  if (s.kind === "approval") return <ShieldIcon size={13} />;
  if (s.kind === "output") return <DocIcon size={13} />;
  return <WrenchIcon size={13} />;
}

function Fields({ obj }: { obj: unknown }) {
  if (obj == null) return null;
  if (typeof obj !== "object") return <p className="rv-plain">{String(obj)}</p>;
  const entries = Object.entries(obj).filter(([, v]) => v !== undefined && v !== null && v !== "");
  if (!entries.length) return null;
  return (
    <dl className="rv-fields">
      {entries.slice(0, 12).map(([k, v]) => (
        <div key={k}>
          <dt>{k}</dt>
          <dd>{typeof v === "object" ? <code>{JSON.stringify(v).slice(0, 300)}</code> : String(v).slice(0, 600)}</dd>
        </div>
      ))}
    </dl>
  );
}

/** Keeps the run live: new steps from the feed, a fresh read when approvals change or it ends. */
function useRunFeed(id: string, refetch: () => void) {
  const qc = useQueryClient();
  const [polling, setPolling] = useState(false);
  useEffect(() => {
    if (typeof EventSource === "undefined") {
      setPolling(true);
      return;
    }
    const sse = new EventSource(`/api/runs/${encodeURIComponent(id)}/stream`);
    sse.addEventListener("step", (e) => {
      try {
        const step = JSON.parse((e as MessageEvent).data) as RunStep;
        qc.setQueryData<RunDetail>(runKey(id), (prev) => {
          if (!prev || prev.steps.some((s) => s.id === step.id || s.idx === step.idx)) return prev;
          return { ...prev, steps: [...prev.steps, step].sort((a, b) => a.idx - b.idx) };
        });
      } catch {
        /* a step that cannot be read is picked up by the next full read */
      }
    });
    // Approvals and the end of the run carry fields only the full read has (labels, who may decide).
    sse.addEventListener("approvals", () => refetch());
    sse.addEventListener("done", () => {
      refetch();
      sse.close();
    });
    sse.onerror = () => {
      sse.close();
      setPolling(true);
    };
    return () => sse.close();
  }, [id, qc, refetch]);
  return polling;
}

export function RunPage() {
  const { id = "" } = useParams();
  const q = useRun(id);
  const polling = useRunFeed(id, q.refetch);
  const decide = useDecideApproval();
  const cancel = useCancelRun();
  const [notes, setNotes] = useState<Record<string, string>>({});
  const [notice, setNotice] = useState<{ text: string; href?: string; link?: string } | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  // A summary result opens as its card; its dashboard on request, from what was stored.
  const [showDashboard, setShowDashboard] = useState(false);
  // The correction being turned into a skill, while its dialog is open.
  const [teachFor, setTeachFor] = useState<CorrectionModalContext | null>(null);
  const [open, setOpen] = useState<Record<string, boolean>>({});
  const [copied, setCopied] = useState(false);
  const [, tick] = useState(0);
  const running = q.data?.run.status === "running" && !q.data.run.stuck;
  const unended = OPEN.has(q.data?.run.status ?? "");
  const cancelling = unended && !!q.data?.run.cancel_requested_at;

  // Read again every few seconds when the feed is not available, or while a cancel lands.
  useEffect(() => {
    if (!((polling && running) || cancelling)) return;
    const t = setInterval(() => q.refetch(), 4000);
    return () => clearInterval(t);
  }, [polling, running, cancelling, q]);

  // A running clock for "so far".
  useEffect(() => {
    if (!running) return;
    const t = setInterval(() => tick((n) => n + 1), 1000);
    return () => clearInterval(t);
  }, [running]);

  const steps = q.data?.steps ?? [];
  const toolsUsed = useMemo(
    () => Array.from(new Set(steps.filter((s) => s.kind === "tool" && s.tool).map((s) => s.title || s.tool))),
    [steps],
  );

  if (q.isError) {
    const missing = q.error instanceof ApiError && q.error.status === 404;
    return (
      <div className="page">
        <div className="error">
          {missing ? "This run was not found. It may have been deleted with its agent." : "This run could not be loaded."}
        </div>
        <p>
          <Link to="/runs">← All runs</Link>
        </p>
      </div>
    );
  }
  if (!q.data) {
    return (
      <div className="page rv" aria-busy="true">
        <div className="rv-skel">
          <span />
          <span />
          <span />
        </div>
      </div>
    );
  }

  const { run, approvals, parentRun, childRuns, deliverable } = q.data;
  const outputs = q.data.outputs ?? [];
  const waitingOn = childRuns.filter((c) => run.status === "awaiting_approval" && q.data.waitingOn?.includes(c.id));
  const teamFiles = childRuns.filter((c) => c.outputs?.length);
  const result = deliverable ? normalizeDeliverable(deliverable.spec) : null;
  const s = statusOf(run.status, run.stuck, run.review?.status);
  const kind = triggerKind(run);
  const pending = approvals.filter((a) => a.status === "pending");
  const decided = approvals.filter((a) => a.status !== "pending");
  const tokens =
    (run.input_tokens || 0) + (run.output_tokens || 0) + (run.cache_read_tokens || 0) + (run.cache_write_tokens || 0);
  const inputs =
    run.inputs && typeof run.inputs === "object" ? Object.entries(run.inputs).filter(([, v]) => v !== "" && v != null) : [];

  function onDecide(a: RunApproval, decision: "approved" | "rejected", teach = false) {
    const note = (notes[a.id] ?? "").trim();
    if (teach && !note) {
      setActionError("Write what the agent got wrong in the note first — that is what the skill is made from.");
      return;
    }
    setActionError(null);
    setNotice(null);
    decide.mutate(
      { id: a.id, decision, comment: note },
      {
        onSuccess: (r) => {
          const text = r.resumeError
            ? `Recorded, but the run could not carry on: ${r.resumeError}`
            : decision === "approved"
              ? "Approved. The run is carrying on."
              : "Rejected. The agent was told why and is carrying on without it.";
          setNotice({ text });
          if (teach) {
            setTeachFor({ approvalId: a.id, agentId: run.agent_id, agentName: run.agent_name, tool: a.tool, payload: a.payload, comment: note, runInput: run.input });
          }
          q.refetch();
        },
        onError: (e) => setActionError(e.message || "The decision could not be recorded."),
      },
    );
  }

  function onCancel() {
    if (!window.confirm(CANCEL_CONFIRM)) return;
    setActionError(null);
    setNotice(null);
    // The page's own banner says what became of it (cancelled, or stopping at its next step).
    cancel.mutate(run.id, {
      onSuccess: () => q.refetch(),
      onError: (e) => setActionError(e.message || "The run could not be cancelled."),
    });
  }

  function download() {
    const url = URL.createObjectURL(new Blob([run.output ?? ""], { type: "text/markdown" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = `${run.agent_name.replace(/[^\w]+/g, "-").toLowerCase()}-${run.started_at.slice(0, 10)}.md`;
    link.click();
    URL.revokeObjectURL(url);
  }

  return (
    <div className="page rv">
      <nav className="rv-crumbs">
        <Link to="/runs">Runs</Link>
        <span>›</span>
        <Link to={`/agents/${run.agent_id}`}>{run.agent_name}</Link>
      </nav>
      <header className="rv-head">
        <div className="grow">
          <h1>{run.agent_name}</h1>
          <div className="rv-head-meta">
            <span className={`rv-status ${s.cls}`}>
              <span className={`al-dot ${s.dot}`} /> {s.label}
            </span>
            <span>
              {TRIGGER[kind] ?? run.trigger}
              {kind === "manual" && run.started_by_name ? ` · started by ${run.started_by_name}` : ""}
            </span>
            <span>·</span>
            <span>{when(run.started_at)}</span>
            {running ? (
              <>
                <span>·</span>
                <span>{duration(run.started_at)} so far</span>
              </>
            ) : run.ended_at ? (
              <>
                <span>·</span>
                <span>took {duration(run.started_at, run.ended_at)}</span>
              </>
            ) : null}
          </div>
          {parentRun && (
            <div className="rv-parent">
              Part of a team run by <Link to={`/runs/${parentRun.id}`}>{parentRun.agent_name}</Link>
            </div>
          )}
        </div>
        <div className="rv-head-actions">
          {unended && (
            <button
              type="button"
              className="btn btn-danger"
              onClick={onCancel}
              disabled={(cancelling && !run.stuck) || cancel.isPending}
              title="Stop this run. What it has already done is not undone."
            >
              <CrossIcon size={13} /> {cancelling ? "Cancelling…" : "Cancel run"}
            </button>
          )}
          <Link to={`/agents/${run.agent_id}`} className="btn btn-ghost">
            Open agent
          </Link>
          {run.status === "completed" && kind !== "evaluation" && !run.dry_run && !run.parent_run_id && !run.chat_id && (
            <Link
              to={`/agents/${run.agent_id}?tab=evals&from=${run.id}`}
              className="btn"
              title="Check that the agent keeps doing this: opens a new evaluation case filled in from this run"
            >
              Save as evaluation case
            </Link>
          )}
          {kind === "evaluation" ? (
            <Link to={`/agents/${run.agent_id}?tab=evals`} className="btn btn-primary">
              Back to the evaluations
            </Link>
          ) : run.chat_id ? (
            <Link to={`/agents/${run.agent_id}/chat?c=${run.chat_id}`} className="btn btn-primary">
              <ChatIcon size={13} /> Back to the conversation
            </Link>
          ) : (
            <Link to={`/agents/${run.agent_id}/run`} className="btn btn-primary">
              <RunIcon /> Run again
            </Link>
          )}
        </div>
      </header>

      {run.review?.status === "needs_review" && (
        <section className="rv-review" role="alert" aria-label="Needs review">
          <div className="rv-review-head">
            <AlertIcon size={14} />
            <span>
              <b>Completed – needs review.</b> What this run produced disagrees with what it did. Check these before
              relying on its results or files:
            </span>
          </div>
          <ul>
            {run.review.issues.map((i, n) => (
              <li key={n}>{i.message}</li>
            ))}
          </ul>
        </section>
      )}
      {kind === "evaluation" && (
        <div className="rv-banner info" role="note">
          This was an evaluation. Messages, tickets and other outside changes in the steps below were only pretended;
          nothing outside was changed.
        </div>
      )}
      {cancelling && (
        <div className="rv-banner wait" role="status">
          <span className="al-dot wait" /> Cancelling — the run stops before its next step. Anything it has already
          carried out is not undone.
        </div>
      )}
      {run.status === "cancelled" && (
        <div className="rv-banner bad" role="status">
          <CrossIcon size={14} /> {run.error || "This run was cancelled. Anything it had already carried out was not undone."}{" "}
          The steps below show what it did before it stopped.
        </div>
      )}
      {running && !cancelling && (
        <div className="rv-banner live">
          <span className="al-dot live" /> Working — this page updates as each step finishes.
        </div>
      )}
      {waitingOn.length > 0 && !cancelling && (
        <div className="rv-banner wait" role="status">
          <span className="al-dot wait" />
          <span>
            Waiting for{" "}
            {waitingOn.map((c, i) => (
              <span key={c.id}>
                {i > 0 && (i === waitingOn.length - 1 ? " and " : ", ")}
                <Link to={`/runs/${c.id}`}>{c.agent_name}</Link>
                {c.status === "awaiting_approval" ? " (needs a decision)" : c.status === "awaiting_outcome_check" ? " (needs an answer)" : ""}
              </span>
            ))}
            . This run carries on by itself once {waitingOn.length === 1 ? "that one has" : "they have"} finished.
          </span>
        </div>
      )}
      {run.stuck && (
        <div className="rv-banner bad">
          <AlertIcon size={14} /> This run started {duration(run.started_at)} ago and never finished. It most likely
          stopped when the server restarted or hit an error; it will not resume on its own. Cancel it, then run the
          agent again if you still need the result.
        </div>
      )}
      {run.dry_run && (
        <div className="rv-banner info">
          <ShieldIcon size={14} /> Dry run — actions that need approval were described, not carried out.
        </div>
      )}
      {run.error && run.status !== "cancelled" && (
        <div className="rv-banner bad">
          <AlertIcon size={14} /> {run.error}
        </div>
      )}
      {notice && (
        <div className="rv-banner ok">
          <CheckIcon size={13} />{" "}
          <span className="grow">
            {notice.text}
            {notice.href && (
              <>
                {" "}
                <a href={notice.href}>{notice.link}</a>
              </>
            )}
          </span>
          <button onClick={() => setNotice(null)} aria-label="Dismiss">
            <CrossIcon size={11} />
          </button>
        </div>
      )}
      {actionError && (
        <div className="error" style={{ marginBottom: 12 }}>
          {actionError}
        </div>
      )}

      {/* File first: the run's files, then its summary; the dashboard only when it is one, or asked for. */}
      {outputs.length > 0 && (
        <section className="rv-card rv-files" aria-label="Deliverables">
          <h2 className="rv-label">Deliverables</h2>
          <RunFiles files={outputs} declared={declaredExt(q.data.contract)} />
        </section>
      )}
      {teamFiles.map((c) => (
        <section key={c.id} className="rv-card rv-files" aria-label={`Files from ${c.agent_name}`}>
          <h2 className="rv-label">
            Files from <Link to={`/runs/${c.id}`}>{c.agent_name}</Link>
          </h2>
          <RunFiles files={c.outputs ?? []} />
        </section>
      ))}
      {result && result.view === "summary" && (
        <div className="rv-summary">
          <ResultSummary
            d={result}
            decisions={decided
              .filter((a) => !isOutcomeCheck(a))
              .map((a) => ({ title: approvalTitle(a), status: a.status, decidedBy: a.decided_by_name, comment: a.comment }))}
            dashboard={showDashboard}
            onDashboard={() => setShowDashboard(!showDashboard)}
          />
        </div>
      )}
      {deliverable && result && (result.view !== "summary" || showDashboard) && (
        <div className="rv-result">
          <DeliverableView d={result} id={deliverable.id} compact fullHref={`/deliverables/${deliverable.id}`} />
        </div>
      )}

      <div className="rv-grid">
        <div className="rv-main">
          {pending.filter(isOutcomeCheck).map((a) => (
            <section key={a.id} className="rv-card rv-waiting">
              <OutcomeCheckCard
                a={a}
                agentName={run.agent_name}
                onAnswered={(text) => {
                  setActionError(null);
                  setNotice({ text });
                  q.refetch();
                }}
              />
            </section>
          ))}
          {pending.filter((a) => !isOutcomeCheck(a)).map((a) => {
            const busy = decide.isPending && decide.variables?.id === a.id;
            return (
              <section key={a.id} className="rv-card rv-waiting">
                <div className="rv-card-head">
                  <div>
                    <span className="rv-kicker">
                      <ShieldIcon size={12} /> Waiting for approval ·{" "}
                      <span className={`apx-risk ${a.tool_risk}`}>{RISK[a.tool_risk] ?? "Needs approval"}</span>
                    </span>
                    <h2>{approvalTitle(a)}</h2>
                  </div>
                </div>
                <OutsideTextWarning warnings={steps.filter((s) => s.flags?.length).map((s) => ({ title: s.title, flags: s.flags! }))} />
                <div className="apx-preview">
                  <ApprovalImpact tool={a.tool} payload={a.payload} impact={a.impact} toolLabel={a.tool_label} />
                </div>
                {a.blocked ? (
                  <div className="apx-blocked">
                    <ShieldIcon size={14} /> {a.blocked}
                  </div>
                ) : (
                  <div className="apx-decide">
                    {a.selfWouldApprove && (
                      <div className="apx-self">
                        <AlertIcon size={13} /> You started this run and nobody else here can decide it, so this is
                        recorded as a self-approval.
                      </div>
                    )}
                    <label className="apx-label" htmlFor={`note-${a.id}`}>
                      Note <em>— optional when approving; when rejecting, the agent is told this as the reason</em>
                    </label>
                    <textarea
                      id={`note-${a.id}`}
                      className="textarea"
                      rows={2}
                      value={notes[a.id] ?? ""}
                      onChange={(e) => setNotes({ ...notes, [a.id]: e.target.value })}
                    />
                    <div className="apx-go">
                      <button className="btn btn-ghost apx-teach" onClick={() => onDecide(a, "rejected", true)} disabled={busy}>
                        <BookIcon size={13} /> Reject and teach
                      </button>
                      <span className="grow" />
                      <button className="btn btn-danger" onClick={() => onDecide(a, "rejected")} disabled={busy}>
                        <CrossIcon size={11} /> Reject
                      </button>
                      <button className="btn btn-primary" onClick={() => onDecide(a, "approved")} disabled={busy}>
                        <CheckIcon size={13} /> {busy ? "Working…" : "Approve and continue"}
                      </button>
                    </div>
                  </div>
                )}
              </section>
            );
          })}

          <section className="rv-card">
            <div className="rv-card-head">
              <h2>What it was asked</h2>
            </div>
            {run.input?.trim() ? (
              <p className="rv-task">{run.input}</p>
            ) : (
              <p className="dim" style={{ margin: 0 }}>
                No task text — it ran from its standing instructions.
              </p>
            )}
            {inputs.length > 0 && (
              <dl className="rv-fields" style={{ marginTop: 10 }}>
                {inputs.map(([k, v]) => (
                  <div key={k}>
                    <dt>{k}</dt>
                    <dd>{typeof v === "object" ? JSON.stringify(v) : String(v)}</dd>
                  </div>
                ))}
              </dl>
            )}
          </section>

          <section className="rv-card">
            <div className="rv-card-head">
              <h2>What it did</h2>
              <span className="dim">
                {steps.length} {steps.length === 1 ? "step" : "steps"}
              </span>
            </div>
            {!steps.length ? (
              <p className="dim" style={{ margin: 0 }}>
                {running ? "Starting…" : "No steps were recorded."}
              </p>
            ) : (
              <ol className="rv-steps">
                {steps.map((st, i) => {
                  const isErr = st.status === "error";
                  const expanded = open[st.id];
                  const raw = st.kind === "model" ? String(st.output?.text || "") : "";
                  // The final answer is shown in full below; it is not repeated here.
                  const isAnswer = !!raw && !!run.output && raw.trim() === String(run.output).trim();
                  const text = isAnswer ? "" : raw;
                  const long = text.length > 420;
                  const title =
                    st.kind === "model"
                      ? st.title && st.title !== "Deliverable"
                        ? st.title
                        : i === steps.length - 1 && run.output
                          ? "Wrote the deliverable"
                          : "Thought about the next step"
                      : st.title || st.tool || st.kind;
                  return (
                    <li key={st.id} className={`rv-step ${st.kind} ${isErr ? "err" : ""}`}>
                      <span className="rv-step-ic">
                        <StepIcon s={st} />
                      </span>
                      <div className="rv-step-body">
                        <div className="rv-step-top">
                          <b>{title}</b>
                          {st.tool && st.kind === "tool" && <code>{st.tool}</code>}
                          <span className="grow" />
                          {st.duration_ms ? <span className="rv-dur">{(st.duration_ms / 1000).toFixed(1)}s</span> : null}
                        </div>
                        {isAnswer && <div className="rv-thought">The finished answer — see Deliverable below.</div>}
                        {text && <div className={`rv-thought ${long && !expanded ? "clamp" : ""}`}>{text}</div>}
                        {st.kind !== "model" && isErr && st.output?.error && (
                          <div className="rv-err">{String(st.output.error)}</div>
                        )}
                        {!!st.flags?.length && (
                          <div className="rv-err">Reads like instructions to the agent: {st.flags.join(", ")}. It was treated as data.</div>
                        )}
                        {st.kind === "tool" && !isErr && st.input && <Fields obj={st.input} />}
                        {(long || (st.kind !== "model" && (st.input || st.output))) && (
                          <button className="rv-more" onClick={() => setOpen((o) => ({ ...o, [st.id]: !o[st.id] }))}>
                            {expanded ? "Show less" : long ? "Show all" : "Show details"}
                          </button>
                        )}
                        {expanded && st.kind !== "model" && (
                          <div className="rv-detail">
                            {st.input != null && (
                              <>
                                <span className="apx-label">Sent</span>
                                <pre className="apv-code">{JSON.stringify(st.input, null, 2)}</pre>
                              </>
                            )}
                            {st.output != null && (
                              <>
                                <span className="apx-label">Got back</span>
                                <pre className="apv-code">{JSON.stringify(st.output, null, 2).slice(0, 8000)}</pre>
                              </>
                            )}
                          </div>
                        )}
                      </div>
                    </li>
                  );
                })}
                {running && (
                  <li className="rv-step pending">
                    <span className="rv-step-ic">
                      <span className="rv-spin" />
                    </span>
                    <div className="rv-step-body">
                      <b className="dim">Working on the next step…</b>
                    </div>
                  </li>
                )}
              </ol>
            )}
          </section>

          {run.output && (
            <section className="rv-card rv-deliverable">
              <div className="rv-card-head">
                <h2>{deliverable ? "Written answer" : "Deliverable"}</h2>
                <div className="rv-card-tools">
                  <button
                    className="btn btn-sm"
                    onClick={() =>
                      navigator.clipboard?.writeText(run.output ?? "").then(() => {
                        setCopied(true);
                        setTimeout(() => setCopied(false), 1400);
                      })
                    }
                  >
                    {copied ? (
                      <>
                        <CheckIcon size={12} /> Copied
                      </>
                    ) : (
                      <>
                        <CopyIcon size={12} /> Copy
                      </>
                    )}
                  </button>
                  <button className="btn btn-sm" onClick={download}>
                    <DocIcon size={12} /> Download .md
                  </button>
                </div>
              </div>
              <SkillMarkdown source={run.output} className="rv-md" />
            </section>
          )}
        </div>

        <aside className="rv-side">
          <section className="rv-card">
            <div className="rv-card-head">
              <h2>Summary</h2>
            </div>
            <dl className="rv-facts">
              <dt>Status</dt>
              <dd>{s.label}</dd>
              <dt>Started</dt>
              <dd>{when(run.started_at)}</dd>
              <dt>Finished</dt>
              <dd>{run.ended_at ? when(run.ended_at) : "—"}</dd>
              <dt>Version</dt>
              <dd>{run.version ? `v${run.version}` : "Draft"}</dd>
              <dt>Runtime</dt>
              <dd>{run.spec?.runtimeFallback ? "Classic, because ADK is switched off here" : runtimeOf(run.spec) === "adk" ? "ADK" : "Classic"}</dd>
              <dt>Model</dt>
              <dd>{run.model || "—"}</dd>
              <dt>Tokens</dt>
              <dd>
                {tokens
                  ? `${tokensText(tokens)} (${tokensText(run.input_tokens)} in · ${tokensText(run.output_tokens)} out)`
                  : "—"}
              </dd>
              <dt>Cost</dt>
              <dd>{money(Number(run.cost_usd))}</dd>
              <dt>Tools used</dt>
              <dd>{toolsUsed.length ? toolsUsed.join(", ") : "None"}</dd>
              {q.data.traceId && (
                <>
                  <dt>Trace</dt>
                  <dd>
                    <code style={{ overflowWrap: "anywhere" }}>{q.data.traceId}</code>
                  </dd>
                </>
              )}
            </dl>
          </section>

          {decided.length > 0 && (
            <section className="rv-card">
              <div className="rv-card-head">
                <h2>Decisions</h2>
              </div>
              <ul className="rv-list">
                {decided.map((d) => (
                  <li key={d.id}>
                    <span className={`pill ${decisionLabel(d).cls}`}>{decisionLabel(d).label}</span>
                    <div className="grow">
                      <b>{isOutcomeCheck(d) ? checkTitle(d) : approvalTitle(d)}</b>
                      <span>
                        {d.decided_by_name ? `by ${d.decided_by_name}` : ""}
                        {d.decided_at ? ` · ${when(d.decided_at)}` : ""}
                      </span>
                      {d.comment && <em>“{d.comment}”</em>}
                    </div>
                    {d.status === "rejected" && !isOutcomeCheck(d) && !isWithdrawn(d) && (
                      <button
                        className="icon-act"
                        title="Turn this rejection into a skill"
                        aria-label="Turn into a skill"
                        onClick={() =>
                          setTeachFor({ approvalId: d.id, agentId: run.agent_id, agentName: run.agent_name, tool: d.tool, payload: d.payload, comment: d.comment || "Rejected by a reviewer.", runInput: run.input })
                        }
                      >
                        <BookIcon size={14} />
                      </button>
                    )}
                  </li>
                ))}
              </ul>
            </section>
          )}

          {childRuns.length > 0 && (
            <section className="rv-card">
              <div className="rv-card-head">
                <h2>Team members&apos; runs</h2>
              </div>
              <ul className="rv-list">
                {childRuns.map((c) => {
                  const cs = statusOf(c.status);
                  return (
                    <li key={c.id}>
                      <span className={`al-dot ${cs.dot}`} />
                      <Link to={`/runs/${c.id}`} className="grow">
                        <b>{c.agent_name}</b>
                        <span>
                          {cs.label}
                          {c.ended_at ? ` · ${duration(c.started_at, c.ended_at)}` : ""}
                        </span>
                        {c.input && <em>{String(c.input).slice(0, 120)}</em>}
                      </Link>
                    </li>
                  );
                })}
              </ul>
            </section>
          )}
        </aside>
      </div>
      <SkillFromCorrectionModal
        isOpen={teachFor !== null}
        onClose={() => setTeachFor(null)}
        context={teachFor}
        onSaved={(skill, attached) => setNotice({ text: `Skill “${skill.label}” created${attached ? " and attached to the agent for future runs" : ""}.` })}
      />
    </div>
  );
}
