import { useState } from "react";
import type { Permission } from "@/api/client";
import { useGraphSmoke, useHealth } from "@/api/queries";
import { useCurrentUser } from "@/app/RequireAuth";

const PERMISSION_LABEL: Record<Permission, string> = {
  manage_members: "Manage members",
  publish_agents: "Publish agents",
  create_workspace: "Create workspaces",
  decide_approvals: "Decide approvals",
  manage_connections: "Add and change connections",
  manage_apps: "Add and change apps",
};

/** Proves the new stack end to end: React -> FastAPI -> PostgreSQL, sign-in, and a LangGraph run. */
export function StatusPage() {
  const me = useCurrentUser();
  const health = useHealth();
  const smoke = useGraphSmoke();
  const [message, setMessage] = useState("Reconcile the September bank statement");

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <div className="eyebrow">Platform</div>
          <h1>System status</h1>
          <p className="sub">The Python API, its database, and the build that is running.</p>
        </div>
      </div>

      <div className="stack">
        <section className="panel" aria-labelledby="api-h">
          <h2 id="api-h">API and database</h2>
          {health.isPending ? (
            <p className="dim">Checking…</p>
          ) : health.isError ? (
            <p className="error" role="alert">
              The API is not reachable: {health.error.message} Start it with <code>uv run uvicorn app.main:create_app --factory --port 8010</code>.
            </p>
          ) : (
            <dl className="status-list">
              <dt>API</dt>
              <dd><span className="pill green">Up</span></dd>
              <dt>Database</dt>
              <dd>{health.data.db ? <span className="pill green">Connected</span> : <span className="pill grey">Not reachable</span>}</dd>
              <dt>Build</dt>
              <dd className="mono">{health.data.build}</dd>
            </dl>
          )}
        </section>

        <section className="panel" aria-labelledby="you-h">
          <h2 id="you-h">Your access</h2>
          <dl className="status-list">
            <dt>Signed in as</dt>
            <dd>
              {me.name} <span className="dim">({me.email})</span>
            </dd>
            <dt>Workspace</dt>
            <dd>
              {me.org_name} · {me.is_owner ? "owner" : me.role}
            </dd>
            <dt>You can</dt>
            <dd>
              {me.permissions.length ? (
                me.permissions.map((p) => (
                  <span key={p} className="tag static perm">
                    {PERMISSION_LABEL[p]}
                  </span>
                ))
              ) : (
                <span className="dim">Build and run agents</span>
              )}
            </dd>
            <dt>Workspaces</dt>
            <dd>{me.memberships.map((m) => m.org_name).join(", ")}</dd>
          </dl>
        </section>

        <section className="panel" aria-labelledby="graph-h">
          <h2 id="graph-h">Agent runtime (LangGraph)</h2>
          <p className="help">Runs a two-step test graph on the server. No model is called. With Langfuse keys set, the run appears as a trace.</p>
          <form
            className="row-form"
            onSubmit={(e) => {
              e.preventDefault();
              smoke.mutate(message);
            }}
          >
            <input className="input" value={message} onChange={(e) => setMessage(e.target.value)} aria-label="Message for the test graph" />
            <button className="btn btn-primary" type="submit" disabled={smoke.isPending}>
              {smoke.isPending ? "Running…" : "Run test graph"}
            </button>
          </form>
          {smoke.isError && (
            <p className="error" role="alert">
              The run failed: {smoke.error.message}
            </p>
          )}
          {smoke.data && (
            <dl className="status-list">
              <dt>Reply</dt>
              <dd>{smoke.data.reply}</dd>
              <dt>Steps</dt>
              <dd className="mono">{smoke.data.steps.join(" → ")}</dd>
              <dt>Trace</dt>
              <dd>
                {smoke.data.trace_url ? (
                  <a href={smoke.data.trace_url} target="_blank" rel="noreferrer">Open in Langfuse</a>
                ) : smoke.data.trace_id ? (
                  <span className="mono">{smoke.data.trace_id}</span>
                ) : (
                  <span className="dim">Tracing is off (no Langfuse keys)</span>
                )}
              </dd>
            </dl>
          )}
        </section>
      </div>
    </div>
  );
}
