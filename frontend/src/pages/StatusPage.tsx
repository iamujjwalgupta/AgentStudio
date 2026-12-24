import type { Permission } from "@/api/client";
import { useHealth } from "@/api/queries";
import { useCurrentUser } from "@/app/RequireAuth";

const PERMISSION_LABEL: Record<Permission, string> = {
  manage_members: "Manage members",
  publish_agents: "Publish agents",
  create_workspace: "Create workspaces",
  decide_approvals: "Decide approvals",
  manage_connections: "Add and change connections",
  manage_apps: "Add and change apps",
};

/** Proves the new stack end to end: React -> FastAPI -> PostgreSQL, and sign-in. */
export function StatusPage() {
  const me = useCurrentUser();
  const health = useHealth();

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
      </div>
    </div>
  );
}
