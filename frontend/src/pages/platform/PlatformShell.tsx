import { useCallback, useEffect, useMemo, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Link, Navigate, NavLink, Outlet, useLocation } from "react-router-dom";
import { enterPlatform, PLATFORM_KEY, PlatformContext, usePlatformMe, type Opened, type PlatformMe } from "@/api/platform";
import { useMe } from "@/api/queries";
import { NavIcon } from "@/app/NavIcon";
import { Field, Problem } from "@/components/bits";
import { TimeZoneProvider } from "@/components/Time";
import { HERE, zoneText } from "@/lib/time";

const PAGES = [
  { to: "/platform/workspaces", icon: "platform", label: "Workspaces" },
  { to: "/platform/people", icon: "members", label: "People" },
  { to: "/platform/policies", icon: "security", label: "Policies" },
  { to: "/platform/admins", icon: "key", label: "Administrators" },
  { to: "/platform/activity", icon: "audit", label: "Activity" },
  { to: "/platform/health", icon: "status", label: "Health" },
];

/**
 * The platform's administration: every workspace here and what holds for all of them. It opens
 * for half an hour when an administrator types their password again. What opens it is kept in this
 * page's memory alone, so reloading or leaving closes it.
 */
export function PlatformShell() {
  const admin = usePlatformMe();
  const me = useMe();
  const location = useLocation();
  const qc = useQueryClient();
  const [opened, setOpened] = useState<Opened | null>(null);

  const close = useCallback(() => {
    setOpened(null);
    qc.removeQueries({ queryKey: [PLATFORM_KEY] });
  }, [qc]);
  useEffect(() => () => void qc.removeQueries({ queryKey: [PLATFORM_KEY] }), [qc]);
  useEffect(() => {
    if (!opened) return;
    const left = new Date(opened.until).getTime() - Date.now();
    const id = setTimeout(close, Math.max(0, left));
    return () => clearTimeout(id);
  }, [opened, close]);

  const context = useMemo(
    () => (admin.data && opened ? { me: admin.data, token: opened.token, close } : null),
    [admin.data, opened, close],
  );

  if (admin.isPending || (admin.data === null && me.isPending)) {
    return (
      <div className="auth-wait" aria-live="polite">
        Loading…
      </div>
    );
  }
  if (admin.isError) {
    return (
      <main className="auth-page">
        <div className="panel auth-card">
          <Problem>{admin.error.message}</Problem>
          <button className="btn btn-primary auth-submit" onClick={() => admin.refetch()}>
            Try again
          </button>
        </div>
      </main>
    );
  }
  if (!admin.data) {
    // Nobody signed in (useMe answers null), or somebody who does not run the platform.
    if (me.data === null) return <Navigate to="/login" replace state={{ from: location.pathname }} />;
    return (
      <main className="auth-page">
        <div className="panel auth-card">
          <h1 style={{ margin: 0, fontSize: 20 }}>For platform administrators</h1>
          <p className="help">
            These pages manage every workspace here. If you are an administrator and came in through a company sign-in, sign in
            with your password instead.
          </p>
          <Link className="btn btn-primary auth-submit" to="/">
            Back to your workspace
          </Link>
        </div>
      </main>
    );
  }
  if (!context) return <Unlock me={admin.data} onOpen={setOpened} />;

  return (
    <PlatformContext.Provider value={context}>
      <div className="shell">
        <aside className="rail">
          <div className="brand rl-brand">
            <div className="rail-top">
              <span className="rl-home">
                <span className="rl-logo" aria-hidden="true">
                  <NavIcon name="platform" />
                </span>
                <span className="brand-name">Administration</span>
              </span>
            </div>
          </div>
          <nav className="nav rl-nav" aria-label="Administration">
            <div className="rl-group" role="group" aria-label="Platform">
              <div className="eyebrow nav-head bare">All workspaces</div>
              {PAGES.map((p) => (
                <NavLink key={p.to} to={p.to} className={({ isActive }) => `nav-item${isActive ? " active" : ""}`}>
                  <span className="nav-ico">
                    <NavIcon name={p.icon} />
                  </span>
                  <span className="nav-label">{p.label}</span>
                </NavLink>
              ))}
            </div>
          </nav>
          <div className="rail-foot rl-foot">
            <div className="rl-user">
              <span className="rail-user rl-user-text">
                <b>{admin.data.name}</b>
                <span>Platform administrator</span>
              </span>
            </div>
            <span className="rl-zone">Times in your own zone, {zoneText(HERE)}</span>
            <div className="rl-foot-actions">
              {admin.data.hasWorkspace && (
                <Link className="sign-out rl-acct" to="/">
                  Back to workspace
                </Link>
              )}
              <button className="sign-out rl-acct" onClick={close}>
                Lock
              </button>
            </div>
          </div>
        </aside>
        <main className="main">
          {/* These pages belong to no workspace, so their times are in the reader's own zone. */}
          <TimeZoneProvider value={HERE}>
            <Outlet />
          </TimeZoneProvider>
        </main>
      </div>
    </PlatformContext.Provider>
  );
}

function Unlock({ me, onOpen }: { me: PlatformMe; onOpen: (o: Opened) => void }) {
  const [password, setPassword] = useState("");
  const enter = useMutation({ mutationFn: enterPlatform, onSuccess: onOpen });
  return (
    <main className="auth-page">
      <form
        className="panel auth-card"
        onSubmit={(e) => {
          e.preventDefault();
          if (password) enter.mutate(password);
        }}
      >
        <div className="eyebrow">Platform administration</div>
        <h1 style={{ margin: 0, fontSize: 22 }}>Confirm it is you</h1>
        <p className="help">
          Signed in as {me.email}. Type your password to open these pages for 30 minutes. Everything done in them is recorded.
        </p>
        <Field label="Password">
          <input
            className="input"
            type="password"
            autoFocus
            autoComplete="current-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
        </Field>
        <Problem>{enter.error?.message}</Problem>
        <button className="btn btn-primary auth-submit" disabled={!password || enter.isPending}>
          {enter.isPending ? "Checking…" : "Open administration"}
        </button>
        {me.hasWorkspace && (
          <Link className="btn auth-submit" to="/">
            Back to your workspace
          </Link>
        )}
      </form>
    </main>
  );
}
