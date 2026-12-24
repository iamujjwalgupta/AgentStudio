import { Navigate, Outlet, useLocation, useOutletContext } from "react-router-dom";
import type { Me } from "@/api/client";
import { useMe } from "@/api/queries";
import { TimeZoneProvider } from "@/components/Time";
import { BlockedScreen, blockedBy } from "./BlockedScreen";

/** Renders the signed-in part of the app, or sends the visitor to sign in first. */
export function RequireAuth() {
  const me = useMe();
  const location = useLocation();

  if (me.isPending) {
    return (
      <div className="auth-wait" aria-live="polite">
        Loading…
      </div>
    );
  }
  const blocked = blockedBy(me.error);
  if (blocked) return <BlockedScreen why={blocked} />;
  if (me.isError) {
    return (
      <div className="page">
        <div className="empty">
          <h3>Agent Studio can&rsquo;t be reached</h3>
          <p>{me.error.message} Check that the API is running, then try again.</p>
          <button className="btn btn-primary" onClick={() => me.refetch()}>
            Try again
          </button>
        </div>
      </div>
    );
  }
  if (!me.data) {
    return <Navigate to="/login" replace state={{ from: location.pathname + location.search }} />;
  }
  return (
    <TimeZoneProvider value={me.data.timezone}>
      <Outlet context={me.data} />
    </TimeZoneProvider>
  );
}

/** The signed-in person, for any page inside RequireAuth. */
export function useCurrentUser(): Me {
  return useOutletContext<Me>();
}
