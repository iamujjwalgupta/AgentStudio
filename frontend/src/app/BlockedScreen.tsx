import { Link, useLocation, useNavigate } from "react-router-dom";
import { ApiError } from "@/api/client";
import { startSso } from "@/api/identity";
import { usePlatformMe } from "@/api/platform";
import { useLogout } from "@/api/queries";

type Blocked = { code: "suspended" | "sso"; workspace: string; sso?: string | null; detail: string };

/** Why none of the person's workspaces can be opened, when that is what the error says. */
export function blockedBy(e: unknown): Blocked | null {
  if (!(e instanceof ApiError) || e.status !== 403) return null;
  const b = e.body as Partial<Blocked> | null;
  return b?.code === "suspended" || b?.code === "sso" ? (b as Blocked) : null;
}

/** Signed in, but nothing to open: the workspace is suspended, or asks for its own sign-in. */
export function BlockedScreen({ why }: { why: Blocked }) {
  const logout = useLogout();
  const navigate = useNavigate();
  const location = useLocation();
  // Its people may run the platform: suspending their own workspace must not shut them out of that.
  const platform = usePlatformMe();
  const sso = why.code === "sso";
  return (
    <main className="auth-page">
      <div className="panel auth-card">
        <div className="eyebrow">{why.workspace}</div>
        <h1 style={{ margin: 0, fontSize: 22 }}>{sso ? "Use your company's sign-in" : "This workspace is suspended"}</h1>
        <p className="help">{why.detail}</p>
        {!sso && <p className="help">Nothing in it has been deleted. Ask the workspace owner or your platform administrator.</p>}
        {sso && why.sso && (
          <button
            className="btn btn-primary auth-submit"
            onClick={() => startSso(why.sso!, location.pathname + location.search)}
          >
            Continue to {why.workspace}&rsquo;s sign-in
          </button>
        )}
        {platform.data && (
          <Link className="btn auth-submit" to="/platform">
            Platform administration
          </Link>
        )}
        <button
          className="btn auth-submit"
          disabled={logout.isPending}
          onClick={() => logout.mutate(undefined, { onSuccess: () => navigate("/login", { replace: true }) })}
        >
          {logout.isPending ? "Signing out…" : "Sign out"}
        </button>
      </div>
    </main>
  );
}
