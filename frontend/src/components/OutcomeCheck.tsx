import { useState, type ReactNode } from "react";
import type { ApprovalKind, OutcomeAnswer, OutcomeResult } from "@/api/client";
import { useAnswerCheck } from "@/api/queries";
import { ApprovalImpact, type Impact, type OutcomeCheck } from "@/components/ApprovalImpact";
import { AlertIcon, CheckIcon, CrossIcon, ShieldIcon } from "@/components/icons";

/**
 * "Did this happen?": a run stopped after it started an action that cannot safely be
 * repeated, and before it recorded the result (app/engine/outcome_checks.py). A person who
 * may decide approvals answers with what they find in the target system. It is a statement
 * of fact, so there is no Approve or Reject: "it happened" carries on without repeating it,
 * "it did not happen" carries it out once more (after a confirmation, and with a note for a
 * high-risk action), and "stop" ends the run. Styles live in approvals.css (ocx-*).
 */

type Checkable = {
  id: string;
  kind?: ApprovalKind;
  tool: string;
  tool_label: string;
  tool_risk: "low" | "medium" | "high";
  payload: unknown;
  impact?: Impact | null;
  status: "pending" | "approved" | "rejected";
  canDecide: boolean;
  blocked: string | null;
};

export const isOutcomeCheck = (a: { kind?: ApprovalKind }) => a.kind === "outcome_check";

export const checkOf = (a: { impact?: Impact | null }): OutcomeCheck =>
  (a.impact && typeof a.impact === "object" && a.impact.outcomeCheck) || ({ key: "", label: "" } as OutcomeCheck);

/** The heading for a check: the question. */
export const checkTitle = (a: { impact?: Impact | null; tool_label?: string; tool?: string }) =>
  `Did “${checkOf(a).label || a.tool_label || a.tool || "the action"}” happen?`;

export const ANSWERED: Record<OutcomeAnswer, { label: string; cls: string }> = {
  happened: { label: "Happened", cls: "green" },
  did_not_happen: { label: "Did not happen — run again", cls: "amber" },
  stop: { label: "Run stopped", cls: "red" },
};

/** How a decided row reads: an answer for a check, the decision otherwise. */
/** Withdrawn because its run was cancelled (ADR-005 §2.7): nobody decided it. */
export function isWithdrawn(a: { status: string; comment?: string | null; decided_by?: string | null }) {
  return a.status === "rejected" && a.comment === "cancelled" && !a.decided_by;
}

export function decisionLabel(a: {
  kind?: ApprovalKind;
  status: string;
  impact?: Impact | null;
  comment?: string | null;
  decided_by?: string | null;
}) {
  if (isWithdrawn(a)) return { label: "Withdrawn — run cancelled", cls: "grey" };
  if (isOutcomeCheck(a)) {
    const answer = checkOf(a).answer;
    return answer ? ANSWERED[answer] : { label: a.status === "approved" ? "Happened" : "Answered", cls: "grey" };
  }
  return a.status === "approved" ? { label: "Approved", cls: "green" } : { label: "Rejected", cls: "red" };
}

const when = (iso?: string) =>
  iso ? new Date(iso).toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "";

function answeredText(r: OutcomeResult, agent: string, label: string) {
  if (r.resumeError) return `Recorded, but the run could not carry on: ${r.resumeError}`;
  if (r.outcome === "happened") return `Recorded: “${label}” happened. ${agent} carried on without repeating it.`;
  if (r.outcome === "did_not_happen") return `Recorded: “${label}” did not happen. ${agent} carried it out once more.`;
  return "The run was stopped. Nothing was repeated.";
}

export function OutcomeCheckCard({
  a,
  agentName,
  meta,
  onAnswered,
}: {
  a: Checkable;
  agentName?: string;
  /** Links under the heading (the agent, the run). */
  meta?: ReactNode;
  onAnswered?: (text: string) => void;
}) {
  const answer = useAnswerCheck();
  const [note, setNote] = useState("");
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState("");
  const check = checkOf(a);
  const label = check.label || a.tool_label;
  const agent = agentName || "The agent";
  const high = a.tool_risk === "high";
  const noteMissing = high && !note.trim();
  const busy = answer.isPending;

  // Awaited rather than per-call callbacks: once answered, the lists are read again and this
  // card can be gone before those would run; the page that shows the notice is still there.
  const send = async (outcome: OutcomeAnswer) => {
    setError("");
    try {
      const r = await answer.mutateAsync({ id: a.id, outcome, comment: note.trim() });
      setConfirming(false);
      onAnswered?.(answeredText(r, agent, label));
    } catch (e) {
      setError((e as Error).message || "The answer could not be recorded.");
    }
  };

  return (
    <div className="ocx" data-testid="outcome-check">
      <div className="apx-kicker">
        <span className="ocx-tag">
          <AlertIcon size={12} /> Did this happen?
        </span>
        {(check.attempt ?? 1) > 1 && <span className="ocx-tag again">Asked a second time</span>}
        <span className={`apx-risk ${a.tool_risk}`}>{a.tool_risk === "high" ? "High risk" : a.tool_risk === "medium" ? "Medium risk" : "Low risk"}</span>
      </div>
      <h2>{checkTitle(a)}</h2>
      {meta && <div className="apx-meta">{meta}</div>}

      <p className="ocx-why">
        {agent} started this action{check.attemptedAt ? ` at ${when(check.attemptedAt)}` : ""} and stopped before it could
        record the result, so nobody can tell from here whether it took effect. Nothing is repeated or assumed until someone
        answers.
        {(check.attempt ?? 1) > 1 &&
          " It was answered once already as not having happened; carrying it out again was cut short too."}
        {check.approvedBy && ` It was approved by ${check.approvedBy} before it ran.`}
      </p>

      <div className="apx-block">
        <span className="apx-label">How to check</span>
        <p className="ocx-hint">{check.verifyHint || "Check the target system for this action before answering."}</p>
      </div>

      <div className="apx-block">
        <span className="apx-label">The action</span>
        <div className="apx-preview">
          <ApprovalImpact tool={a.tool} payload={a.payload} impact={a.impact} toolLabel={a.tool_label} />
        </div>
      </div>

      {a.status !== "pending" ? null : a.blocked ? (
        <div className="apx-blocked">
          <ShieldIcon size={14} /> {a.blocked}
        </div>
      ) : (
        <div className="apx-decide">
          <label className="apx-label" htmlFor={`ocx-note-${a.id}`}>
            Note{" "}
            <em>
              — say how you checked
              {high ? "; needed before a high-risk action is carried out again" : " (optional)"}
            </em>
          </label>
          <textarea
            id={`ocx-note-${a.id}`}
            className="textarea"
            rows={2}
            value={note}
            placeholder="e.g. Looked at the ledger: invoices 1041 and 1042 are already marked paid."
            onChange={(e) => setNote(e.target.value)}
          />
          {error && (
            <div className="error" role="alert" style={{ marginTop: 8 }}>
              {error}
            </div>
          )}
          {confirming ? (
            <div className="ocx-confirm" role="alertdialog" aria-label="Carry it out again?">
              <AlertIcon size={14} />
              <div className="grow">
                <b>“{label}” will be carried out once more.</b> If it did in fact happen, it will have happened twice.
                {noteMissing && <div className="ocx-need">Write how you checked in the note first.</div>}
              </div>
              <button className="btn btn-ghost" onClick={() => setConfirming(false)} disabled={busy}>
                Back
              </button>
              <button className="btn btn-primary" onClick={() => send("did_not_happen")} disabled={busy || noteMissing}>
                {busy ? "Working…" : "Carry it out again"}
              </button>
            </div>
          ) : (
            <div className="apx-go">
              <button className="btn btn-ghost ocx-stop" onClick={() => send("stop")} disabled={busy}>
                <CrossIcon size={11} /> Stop the run instead
              </button>
              <span className="grow" />
              <button className="btn" onClick={() => setConfirming(true)} disabled={busy}>
                No, it did not happen
              </button>
              <button className="btn btn-primary" onClick={() => send("happened")} disabled={busy}>
                <CheckIcon size={13} /> {busy ? "Working…" : "Yes, it happened"}
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
