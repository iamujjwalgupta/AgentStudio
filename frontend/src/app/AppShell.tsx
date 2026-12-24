import { Link, NavLink, Outlet, useNavigate } from "react-router-dom";
import { useLogout, useNavCounts } from "@/api/queries";
import { InviteBanner } from "@/components/InviteBanner";
import { SupportBanner } from "@/components/SupportBanner";
import { NavIcon } from "./NavIcon";
import { useCurrentUser } from "./RequireAuth";
import { WorkspaceSwitcher } from "./WorkspaceSwitcher";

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
            <NavLink to="/skills" className={({ isActive }) => `nav-item${isActive ? " active" : ""}`}>
              <span className="nav-ico">
                <NavIcon name="skills" />
              </span>
              <span className="nav-label">Skills</span>
            </NavLink>
            <NavLink to="/connections" className={({ isActive }) => `nav-item${isActive ? " active" : ""}`}>
              <span className="nav-ico">
                <NavIcon name="connections" />
              </span>
              <span className="nav-label">Connections</span>
            </NavLink>
            <NavLink to="/sandbox" className={({ isActive }) => `nav-item${isActive ? " active" : ""}`}>
              <span className="nav-ico">
                <NavIcon name="sandbox" />
              </span>
              <span className="nav-label">Sandbox</span>
            </NavLink>
          </div>
          <div className="rl-group" role="group" aria-label="Work">
            <div className="eyebrow nav-head bare">Work</div>
            <NavLink to="/apps" className={({ isActive }) => `nav-item${isActive ? " active" : ""}`}>
              <span className="nav-ico">
                <NavIcon name="apps" />
              </span>
              <span className="nav-label">Apps</span>
            </NavLink>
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
            <NavLink
              to="/runs"
              className={({ isActive }) => `nav-item${isActive ? " active" : ""}`}
              title={c?.running ? `Runs — ${c.running} running now` : "Runs"}
            >
              <span className="nav-ico">
                <NavIcon name="runs" />
              </span>
              <span className="nav-label">Runs</span>
              {c?.running ? <span className="rl-live" aria-label={`${c.running} running`} /> : null}
            </NavLink>
          </div>
          <div className="rl-group" role="group" aria-label="Oversee">
            <div className="eyebrow nav-head bare">Oversee</div>
            <NavLink to="/operations" className={({ isActive }) => `nav-item${isActive ? " active" : ""}`}>
              <span className="nav-ico">
                <NavIcon name="operations" />
              </span>
              <span className="nav-label">Operations</span>
            </NavLink>
            <NavLink to="/usage" className={({ isActive }) => `nav-item${isActive ? " active" : ""}`}>
              <span className="nav-ico">
                <NavIcon name="spend" />
              </span>
              <span className="nav-label">Usage &amp; limits</span>
            </NavLink>
            <NavLink to="/audit" className={({ isActive }) => `nav-item${isActive ? " active" : ""}`}>
              <span className="nav-ico">
                <NavIcon name="audit" />
              </span>
              <span className="nav-label">Audit trail</span>
            </NavLink>
          </div>
          <div className="rl-group" role="group" aria-label="Workspace">
            <div className="eyebrow nav-head bare">Workspace</div>
            {me.can_manage_members && (
              <>
                <NavLink to="/members" className={({ isActive }) => `nav-item${isActive ? " active" : ""}`}>
                  <span className="nav-ico">
                    <NavIcon name="members" />
                  </span>
                  <span className="nav-label">Members</span>
                </NavLink>
                <NavLink
                  to="/api-keys"
                  className={({ isActive }) => `nav-item${isActive ? " active" : ""}`}
                  title="API keys — Let other applications call your agents"
                >
                  <span className="nav-ico">
                    <NavIcon name="key" />
                  </span>
                  <span className="nav-label">API keys</span>
                </NavLink>
                <NavLink to="/security" className={({ isActive }) => `nav-item${isActive ? " active" : ""}`}>
                  <span className="nav-ico">
                    <NavIcon name="security" />
                  </span>
                  <span className="nav-label">Security</span>
                </NavLink>
                {me.is_owner && (
                  <NavLink to="/identity" className={({ isActive }) => `nav-item${isActive ? " active" : ""}`}>
                    <span className="nav-ico">
                      <NavIcon name="identity" />
                    </span>
                    <span className="nav-label">Company sign-in</span>
                  </NavLink>
                )}
              </>
            )}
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
            {me.platform_admin && (
              <Link to="/platform" className="nav-item">
                <span className="nav-ico">
                  <NavIcon name="platform" />
                </span>
                <span className="nav-label">Administration</span>
              </Link>
            )}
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
            <Link className="sign-out rl-acct" to="/account">
              Your sign-ins
            </Link>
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
        <InviteBanner />
        <SupportBanner owner={me.is_owner} />
        <Outlet context={me} />
      </main>
    </div>
  );
}
