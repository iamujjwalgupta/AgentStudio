import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { useEndSessions, useMySessions, type SignInSession } from "@/api/identity";
import { useLogout } from "@/api/queries";
import { useCurrentUser } from "@/app/RequireAuth";
import { Dialog, Notice, Problem, Skeleton } from "@/components/bits";
import { formatWhen } from "@/lib/format";

/** "Chrome on Windows", as near as the browser's own description says. */
export function deviceName(agent: string): string {
  const browser = /Edg\//.test(agent) ? "Edge" : /OPR\//.test(agent) ? "Opera" : /Firefox\//.test(agent) ? "Firefox"
    : /Chrome\//.test(agent) ? "Chrome" : /Safari\//.test(agent) ? "Safari" : "";
  const system = /Windows/.test(agent) ? "Windows" : /iPhone|iPad/.test(agent) ? "iOS" : /Android/.test(agent) ? "Android"
    : /Mac OS X/.test(agent) ? "macOS" : /Linux/.test(agent) ? "Linux" : "";
  return browser && system ? `${browser} on ${system}` : browser || system || "Unknown device";
}

/** Where you are signed in, and signing out of any of it. */
export function AccountPage() {
  const me = useCurrentUser();
  const mine = useMySessions();
  const end = useEndSessions();
  const logout = useLogout();
  const navigate = useNavigate();
  const [ending, setEnding] = useState<SignInSession | "others" | null>(null);
  const [said, setSaid] = useState("");
  const sessions = mine.data?.sessions ?? [];
  const others = sessions.filter((s) => !s.current).length;
  const when = (iso: string) => formatWhen(iso, me.timezone);

  return (
    <div className="page mb">
      <header className="page-head">
        <div>
          <div className="eyebrow">Your account</div>
          <h1>Your sign-ins</h1>
          <p className="sub" style={{ maxWidth: 780 }}>
            {me.limited
              ? `You came in through ${me.org_name}'s own sign-in. It opens this workspace only.`
              : "Every browser you are signed in with. End any you do not recognise, then change your password."}
          </p>
        </div>
        {others > 0 && !me.limited && (
          <button className="btn btn-danger" onClick={() => setEnding("others")}>
            Sign out everywhere else
          </button>
        )}
      </header>
      {said && <Notice onClose={() => setSaid("")}>{said}</Notice>}
      {mine.isError && <Problem>{mine.error.message}</Problem>}
      {mine.isPending && <Skeleton />}
      {mine.data && (
        <section className="mb-card" style={{ maxWidth: 920 }} aria-label="Your sign-ins">
          <ul className="id-list">
            {sessions.map((s) => (
              <li key={s.id}>
                <div className="grow">
                  <b>
                    {deviceName(s.userAgent)} {s.current && <span className="id-chip ok">This browser</span>}
                  </b>
                  <span>
                    {s.method === "sso" ? "Company sign-in" : "Password"} · signed in {when(s.createdAt)} · last used{" "}
                    {when(s.lastSeenAt)}
                    {s.ip ? ` · ${s.ip}` : ""}
                  </span>
                </div>
                {s.current ? (
                  <button
                    className="btn btn-sm"
                    disabled={logout.isPending}
                    onClick={() => logout.mutate(undefined, { onSuccess: () => navigate("/login", { replace: true }) })}
                  >
                    Sign out
                  </button>
                ) : (
                  <button className="btn btn-sm btn-ghost btn-danger" onClick={() => setEnding(s)}>
                    End
                  </button>
                )}
              </li>
            ))}
          </ul>
          {!sessions.length && <p className="mb-small">This sign-in is from before they were listed. It appears here the next time you sign in.</p>}
        </section>
      )}
      {ending && (
        <Dialog
          kicker="Your sign-ins"
          title={ending === "others" ? "Sign out everywhere else?" : `End the sign-in on ${deviceName(ending.userAgent)}?`}
          send={ending === "others" ? "Sign out everywhere else" : "End sign-in"}
          danger
          busy={end.isPending}
          error={end.error?.message}
          onClose={() => {
            setEnding(null);
            end.reset();
          }}
          onSend={() =>
            end.mutate(ending === "others" ? null : ending.id, {
              onSuccess: () => {
                setSaid(ending === "others" ? "You are now signed in here only." : "That sign-in has ended.");
                setEnding(null);
              },
            })
          }
        >
          <p className="help">It stops working at once. Whoever uses it has to sign in again.</p>
        </Dialog>
      )}
    </div>
  );
}
