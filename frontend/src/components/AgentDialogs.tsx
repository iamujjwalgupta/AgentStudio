import { useState } from "react";
import type { AgentRow } from "@/api/client";
import { useDeleteAgent, useShareAgent } from "@/api/queries";

/**
 * Sharing an agent and deleting one, as in the Next.js app's Agents list. Both
 * close on Escape (handled by the page) and on a click outside.
 */

export function ShareAgentDialog({ agent, onClose }: { agent: AgentRow; onClose: () => void }) {
  const share = useShareAgent();
  const [email, setEmail] = useState("");
  const [note, setNote] = useState("");
  const sent = share.data ? `Sent to ${share.data.to.name} at ${share.data.to.org}. It waits there until they accept it.` : "";
  const send = () => {
    if (!email.trim() || share.isPending) return;
    share.mutate({ agentId: agent.id, email, note });
  };

  return (
    <div className="modal-back" onMouseDown={onClose}>
      <div
        className="panel modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="share-title"
        onMouseDown={(e) => e.stopPropagation()}
      >
        <div className="eyebrow">Share agent</div>
        <h2 id="share-title" style={{ margin: "2px 0 6px", fontSize: 17 }}>
          Send “{agent.name}”
        </h2>
        <p className="help" style={{ marginTop: 0 }}>
          They must already have an account. It waits for them to accept, then lands in their workspace as a draft. Its
          connections are not sent — no credential leaves this workspace, and they grant their own before publishing.
        </p>
        {sent ? (
          <div className="ok-note" role="status" style={{ marginTop: 4 }}>
            {sent}
          </div>
        ) : (
          <>
            <label className="field">
              <span className="eyebrow">Their email address</span>
              <input
                className="input mono"
                type="email"
                autoFocus
                value={email}
                placeholder="colleague@example.com"
                onChange={(e) => setEmail(e.target.value)}
                onKeyDown={(e) => e.key === "Enter" && send()}
              />
            </label>
            <label className="field mt-s">
              <span className="eyebrow">Note (optional)</span>
              <input
                className="input"
                value={note}
                placeholder="Why you are sending it"
                onChange={(e) => setNote(e.target.value)}
                onKeyDown={(e) => e.key === "Enter" && send()}
              />
            </label>
          </>
        )}
        {share.isError && (
          <div className="error" style={{ marginTop: 12 }}>
            {share.error.message}
          </div>
        )}
        <div className="panel-foot">
          <button className="btn" onClick={onClose}>
            {sent ? "Done" : "Cancel"}
          </button>
          {!sent && (
            <button className="btn btn-primary" onClick={send} disabled={share.isPending || !email.trim()}>
              {share.isPending ? "Sending…" : "Send"}
            </button>
          )}
        </div>
      </div>
    </div>
  );
}

export function DeleteAgentDialog({
  agent,
  onClose,
  onDeleted,
}: {
  agent: AgentRow;
  onClose: () => void;
  onDeleted: (name: string) => void;
}) {
  const del = useDeleteAgent();
  const [password, setPassword] = useState("");
  const confirm = () => {
    if (!password || del.isPending) return;
    del.mutate({ id: agent.id, password }, { onSuccess: (r) => onDeleted(r.name) });
  };

  return (
    <div className="modal-back" onMouseDown={() => !del.isPending && onClose()}>
      <div
        className="panel modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="del-title"
        onMouseDown={(e) => e.stopPropagation()}
      >
        <div className="eyebrow">Confirm deletion</div>
        <h2 id="del-title" style={{ margin: "2px 0 6px", fontSize: 17 }}>
          Delete “{agent.name}”?
        </h2>
        <p className="help" style={{ marginTop: 0 }}>
          <strong>Retiring is almost always what you want.</strong> It stops the agent running and keeps everything it
          produced, and it can be undone. Deleting cannot.
          <br />
          <br />
          This removes the agent, its {agent.published_ver ? `${agent.published_ver} published ` : ""}
          version history and its {agent.run_count} {agent.run_count === 1 ? "run" : "runs"}, with the steps and approvals
          recorded against them. The audit trail keeps the record of the deletion itself. This cannot be undone.
        </p>
        <label className="field" style={{ marginTop: 14 }}>
          <span className="eyebrow">Your password</span>
          <input
            className="input mono"
            type="password"
            autoFocus
            value={password}
            placeholder="Re-enter your password to confirm"
            onChange={(e) => setPassword(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && confirm()}
          />
        </label>
        {del.isError && (
          <div className="error" style={{ marginTop: 12 }}>
            {del.error.message}
          </div>
        )}
        <div className="panel-foot">
          <button className="btn" onClick={onClose} disabled={del.isPending}>
            Cancel
          </button>
          <button className="btn btn-danger-solid" onClick={confirm} disabled={del.isPending || !password}>
            {del.isPending ? "Deleting…" : "Delete agent"}
          </button>
        </div>
      </div>
    </div>
  );
}
