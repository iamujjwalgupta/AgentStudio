import { NavLink, Outlet } from "react-router-dom";

/** The rail and the page area, in Agent Studio's existing design (styles/rail.css). */
export function AppShell() {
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
        </div>
        <nav className="nav rl-nav" aria-label="Main">
          <div className="rl-group" role="group" aria-label="Platform">
            <div className="eyebrow nav-head bare">Platform</div>
            <NavLink to="/" end className={({ isActive }) => `nav-item${isActive ? " active" : ""}`}>
              <span className="nav-label">System status</span>
            </NavLink>
          </div>
        </nav>
      </aside>
      <main className="main">
        <Outlet />
      </main>
    </div>
  );
}
