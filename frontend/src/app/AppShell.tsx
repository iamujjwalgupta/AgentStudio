import { useState, type ReactNode } from "react";
import { Link, NavLink, Outlet, useNavigate } from "react-router-dom";
import { useLogout, useNavCounts } from "@/api/queries";
import { GuidedTour, TourLauncher } from "@/components/GuidedTour";
import { InviteBanner } from "@/components/InviteBanner";
import { SupportBanner } from "@/components/SupportBanner";
import { NavIcon } from "./NavIcon";
import { useCurrentUser } from "./RequireAuth";
import { WorkspaceSwitcher } from "./WorkspaceSwitcher";
import { zoneText } from "@/lib/time";

const initials = (name: string) =>
  name
    .replace(/@.*/, "")
    .split(/[\s._-]+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((p) => p[0]!.toUpperCase())
    .join("") || "?";

/** A link of the rail. Its title names it when the rail is only icons. */
function Item({ to, icon, label, title, children }: { to: string; icon: string; label: string; title?: string; children?: ReactNode }) {
  return (
    <NavLink to={to} title={title ?? label} className={({ isActive }) => `nav-item${isActive ? " active" : ""}`}>
      <span className="nav-ico">
        <NavIcon name={icon} />
      </span>
      <span className="nav-label">{label}</span>
      {children}
    </NavLink>
  );
}

const RAIL = "as_rail"; // "collapsed", or nothing

/** The rail and the page area, in Agent Studio's existing design (styles/rail.css). */
export function AppShell() {
  const me = useCurrentUser();
  const logout = useLogout();
  const counts = useNavCounts();
  const navigate = useNavigate();
  const role = me.is_owner ? "Owner" : me.role[0]!.toUpperCase() + me.role.slice(1);
  const c = counts.data;
  const [narrow, setNarrow] = useState(() => localStorage.getItem(RAIL) === "collapsed");
  const resize = () => {
    localStorage.setItem(RAIL, narrow ? "open" : "collapsed");
    setNarrow(!narrow);
  };
  const resizing = narrow ? "Expand menu" : "Collapse menu";

  return (
    <div className={`shell${narrow ? " rail-collapsed" : ""}`}>
      <aside className="rail">
        <div className="brand rl-brand">
          <div className="rail-top">
            <Link to="/agents" className="rl-home" aria-label="Agent Studio home">
              <span className="rl-logo" aria-hidden="true">
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round">
                  <path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9L12 3z" />
                </svg>
              </span>
              <span className="brand-name">Agent Studio</span>
            </Link>
            <button type="button" className="rail-toggle" onClick={resize} aria-label={resizing} aria-expanded={!narrow} title={resizing}>
              <NavIcon name="collapse" />
            </button>
          </div>
          <WorkspaceSwitcher me={me} />
        </div>

        <nav className="nav rl-nav" aria-label="Main">
          <div className="rl-group" role="group" aria-label="Studio">
            <div className="eyebrow nav-head bare">Studio</div>
            <Item to="/agents" icon="agents" label="Agents" />
            <Item to="/skills" icon="skills" label="Skills" />
            <Item to="/connections" icon="connections" label="Connections" />
            <Item to="/sandbox" icon="sandbox" label="Sandbox" />
          </div>
          <div className="rl-group" role="group" aria-label="Work">
            <div className="eyebrow nav-head bare">Work</div>
            <Item to="/apps" icon="apps" label="Apps" />
            <Item to="/approvals" icon="approvals" label="Approvals" title={c?.approvals ? `Approvals — ${c.approvals} waiting for a decision` : "Approvals"}>
              {c?.approvals ? <span className="nav-badge">{c.approvals}</span> : null}
            </Item>
            <Item to="/runs" icon="runs" label="Runs" title={c?.running ? `Runs — ${c.running} running now` : "Runs"}>
              {c?.running ? <span className="rl-live" aria-label={`${c.running} running`} /> : null}
            </Item>
          </div>
          <div className="rl-group" role="group" aria-label="Oversee">
            <div className="eyebrow nav-head bare">Oversee</div>
            <Item to="/operations" icon="operations" label="Operations" />
            <Item to="/usage" icon="spend" label="Usage & limits" />
            <Item to="/audit" icon="audit" label="Audit trail" />
          </div>
          <div className="rl-group" role="group" aria-label="Workspace">
            <div className="eyebrow nav-head bare">Workspace</div>
            {me.can_manage_members && (
              <>
                <Item to="/members" icon="members" label="Members" />
                <Item to="/api-keys" icon="key" label="API keys" title="API keys — Let other applications call your agents" />
                <Item to="/security" icon="security" label="Security" />
                <Item to="/runtime" icon="runtime" label="Agent runtime" />
                <Item to="/timezone" icon="clock" label="Time zone" />
                <Item to="/notifications" icon="notifications" label="Notifications" />
                {me.is_owner && (
                  <Item to="/identity" icon="identity" label="Company sign-in" />
                )}
              </>
            )}
            <Item to="/shares" icon="shares" label="Shares" title={c?.shares ? `Shares — ${c.shares} shared with you` : "Shares"}>
              {c?.shares ? <span className="nav-badge">{c.shares}</span> : null}
            </Item>
          </div>
          <div className="rl-group" role="group" aria-label="Platform">
            <div className="eyebrow nav-head bare">Platform</div>
            <Item to="/status" icon="status" label="System status" />
            {me.platform_admin && (
              <Link to="/platform" className="nav-item" title="Administration">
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
          {me.can_manage_members ? (
            <Link className="rl-zone" to="/timezone" title="Change the workspace's time zone">
              Times in {zoneText(me.timezone)}
            </Link>
          ) : (
            <span className="rl-zone">Times in {zoneText(me.timezone)}</span>
          )}
          <div className="rl-foot-actions">
            <TourLauncher />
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
      <GuidedTour />
    </div>
  );
}
