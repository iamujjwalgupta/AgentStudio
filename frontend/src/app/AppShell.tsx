import { NavLink, Outlet, useNavigate } from "react-router-dom";
import { useLogout, useNavCounts } from "@/api/queries";
import { NavIcon } from "./NavIcon";
import { useCurrentUser } from "./RequireAuth";
import { WorkspaceSwitcher } from "./WorkspaceSwitcher";

/**
 * Pages not yet moved to this app open in the current (Next.js) app. The session
 * cookie is shared, so people arrive there already signed in.
 */
export const LEGACY_APP_URL = (import.meta.env.VITE_LEGACY_APP_URL as string | undefined) ?? "http://localhost:3000";

const initials = (name: string) =>
  name
    .replace(/@.*/, "")
    .split(/[\s._-]+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((p) => p[0]!.toUpperCase())
    .join("") || "?";

/** The rail and the page area, in Agent Studio's existing design (styles/rail.css). */
export function AppShell() {
  const me = useCurrentUser();
  const logout = useLogout();
  const counts = useNavCounts();
  const navigate = useNavigate();
  const role = me.is_owner ? "Owner" : me.role[0]!.toUpperCase() + me.role.slice(1);
  const c = counts.data;

  return (
    <div className="shell">
      <aside className="rail">
        <div className="brand rl-brand">
          <div className="rail-top">
            <span className="rl-home">
              <span className="rl-logo" aria-hidden="true">
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round">
                  <path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9L12 3z" />
                </svg>
              </span>
              <span className="brand-name">Agent Studio</span>
            </span>
          </div>
          <WorkspaceSwitcher me={me} />
        </div>

        <nav className="nav rl-nav" aria-label="Main">
          <div className="rl-group" role="group" aria-label="Studio">
            <div className="eyebrow nav-head bare">Studio</div>
            <NavLink to="/agents" className={({ isActive }) => `nav-item${isActive ? " active" : ""}`}>
              <span className="nav-ico">
                <NavIcon name="agents" />
              </span>
              <span className="nav-label">Agents</span>
            </NavLink>
          </div>
          <div className="rl-group" role="group" aria-label="Work">
            <div className="eyebrow nav-head bare">Work</div>
            <NavLink
              to="/approvals"
              className={({ isActive }) => `nav-item${isActive ? " active" : ""}`}
              title={c?.approvals ? `Approvals — ${c.approvals} waiting for a decision` : "Approvals"}
            >
              <span className="nav-ico">
                <NavIcon name="approvals" />
              </span>
              <span className="nav-label">Approvals</span>
              {c?.approvals ? <span className="nav-badge">{c.approvals}</span> : null}
            </NavLink>
            <LegacyLink path="/runs" icon="runs" label="Runs" live={c?.running} hint={c?.running ? `${c.running} running now` : undefined} />
            <NavLink
              to="/shares"
              className={({ isActive }) => `nav-item${isActive ? " active" : ""}`}
              title={c?.shares ? `Shares — ${c.shares} shared with you` : "Shares"}
            >
              <span className="nav-ico">
                <NavIcon name="shares" />
              </span>
              <span className="nav-label">Shares</span>
              {c?.shares ? <span className="nav-badge">{c.shares}</span> : null}
            </NavLink>
          </div>
          <div className="rl-group" role="group" aria-label="Platform">
            <div className="eyebrow nav-head bare">Platform</div>
            <NavLink to="/status" className={({ isActive }) => `nav-item${isActive ? " active" : ""}`}>
              <span className="nav-ico">
                <NavIcon name="status" />
              </span>
              <span className="nav-label">System status</span>
            </NavLink>
          </div>
        </nav>

        <div className="rail-foot rl-foot">
          <div className="rl-user" title={`${me.name} · ${role}`}>
            <span className="rl-avatar" aria-hidden="true">
              {initials(me.name || me.email)}
            </span>
            <span className="rail-user rl-user-text">
              <b>{me.name}</b>
              <span>
                {role} · {me.email}
              </span>
            </span>
          </div>
          <div className="rl-foot-actions">
            <button
              className="sign-out"
              disabled={logout.isPending}
              onClick={() => logout.mutate(undefined, { onSuccess: () => navigate("/login", { replace: true }) })}
            >
              {logout.isPending ? "Signing out…" : "Sign out"}
            </button>
          </div>
        </div>
      </aside>
      <main className="main">
        <Outlet context={me} />
      </main>
    </div>
  );
}

/** A rail item for a page that still lives in the current app, with its count. */
function LegacyLink(props: { path: string; icon: string; label: string; badge?: number; live?: number; hint?: string }) {
  const { path, icon, label, badge, live, hint } = props;
  return (
    <a
      className="nav-item"
      href={`${LEGACY_APP_URL}${path}`}
      title={`${label}${hint ? ` — ${hint}` : ""} (opens in the current app)`}
    >
      <span className="nav-ico">
        <NavIcon name={icon} />
      </span>
      <span className="nav-label">{label}</span>
      {badge ? (
        <span className="nav-badge">{badge}</span>
      ) : live ? (
        <span className="rl-live" aria-label={`${live} running`} />
      ) : null}
    </a>
  );
}
