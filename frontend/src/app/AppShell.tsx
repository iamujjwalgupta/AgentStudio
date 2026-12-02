import { NavLink, Outlet, useNavigate } from "react-router-dom";
import { useLogout } from "@/api/queries";
import { useCurrentUser } from "./RequireAuth";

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
  const navigate = useNavigate();
  const role = me.is_owner ? "Owner" : me.role[0]!.toUpperCase() + me.role.slice(1);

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
          <div className="rl-ws-static" title={me.org_name}>
            <span className="rl-ws-name">{me.org_name}</span>
            <span className="rl-ws-meta">
              {role} · {me.memberships.length} workspace{me.memberships.length === 1 ? "" : "s"}
            </span>
          </div>
        </div>
        <nav className="nav rl-nav" aria-label="Main">
          <div className="rl-group" role="group" aria-label="Platform">
            <div className="eyebrow nav-head bare">Platform</div>
            <NavLink to="/" end className={({ isActive }) => `nav-item${isActive ? " active" : ""}`}>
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
