import { useQueryClient } from "@tanstack/react-query";
import { Navigate, useLocation, useNavigate } from "react-router-dom";
import { ME_KEY, useMe } from "@/api/queries";
import LoginScreen from "@/components/login/LoginScreen";

/**
 * Signing in, signing up, and joining a workspace through an invitation link. A port of
 * src/app/login/page.tsx: someone already signed in goes straight on, unless they
 * followed an invitation link (they may be joining with another account).
 */
export function LoginPage() {
  const me = useMe();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const location = useLocation();
  const from = (location.state as { from?: string } | null)?.from || "/agents";
  const asked = new URLSearchParams(location.search);
  const invite = asked.get("invite");
  const sso = asked.get("sso");
  const ssoError = asked.get("sso_error");

  // A link to a workspace's own sign-in is followed even when signed in: it may be asked for.
  if (me.data && !invite && !sso && !ssoError) return <Navigate to={from} replace />;

  return (
    <LoginScreen
      invite={invite}
      sso={sso}
      ssoError={ssoError}
      next={from}
      onSignedIn={() => {
        // The new session: who is signed in, and every workspace they may now see.
        qc.removeQueries();
        void qc.invalidateQueries({ queryKey: ME_KEY });
        navigate(from, { replace: true });
      }}
    />
  );
}
