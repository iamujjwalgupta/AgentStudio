import { useState } from "react";
import { Navigate, useLocation, useNavigate } from "react-router-dom";
import { useLogin, useMe } from "@/api/queries";

/**
 * Sign in with an existing Agent Studio account. Same accounts and same session as
 * the current app: signing in here signs you in there too. Creating an account and
 * accepting invitations still happen in the current app.
 */
export function LoginPage() {
  const me = useMe();
  const login = useLogin();
  const navigate = useNavigate();
  const location = useLocation();
  const from = (location.state as { from?: string } | null)?.from || "/";
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [missing, setMissing] = useState("");

  if (me.data) return <Navigate to={from} replace />;

  return (
    <div className="auth-page">
      <form
        className="panel auth-card"
        noValidate
        onSubmit={(e) => {
          e.preventDefault();
          if (!email.trim() || !password) {
            setMissing("Enter your email address and password.");
            return;
          }
          setMissing("");
          login.mutate({ email: email.trim(), password }, { onSuccess: () => navigate(from, { replace: true }) });
        }}
      >
        <div className="eyebrow">Agent Studio</div>
        <h1 className="auth-title">Sign in</h1>
        <p className="help">Use the same email and password as in the current Agent Studio.</p>

        <label className="field">
          <span className="eyebrow bare">Email</span>
          <input
            className="input"
            type="email"
            autoComplete="username"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            autoFocus
          />
        </label>
        <label className="field">
          <span className="eyebrow bare">Password</span>
          <input
            className="input"
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
        </label>

        {(missing || login.isError) && (
          <p className="error" role="alert">
            {missing || login.error?.message}
          </p>
        )}

        <button className="btn btn-primary auth-submit" type="submit" disabled={login.isPending}>
          {login.isPending ? "Signing in…" : "Sign in"}
        </button>
      </form>
    </div>
  );
}
