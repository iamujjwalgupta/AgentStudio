import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useChangeZone, useWorkspaceZone, useZonePreview } from "@/api/timezone";
import { useCurrentUser } from "@/app/RequireAuth";
import { Notice, Problem, Skeleton } from "@/components/bits";
import { ZoneSelect } from "@/components/ZoneSelect";
import { formatTime, formatWhen, offsetText, zoneText } from "@/lib/time";

/**
 * The workspace's time zone, for its owner and admins. It decides how every time is shown, when
 * scheduled agents run and when limits start again, so what a new one would move is shown before
 * it is chosen. Nothing recorded changes.
 */
export function TimeZonePage() {
  const me = useCurrentUser();
  const zone = useWorkspaceZone(me.can_manage_members);
  const change = useChangeZone();
  const [picked, setPicked] = useState<string | null>(null);
  const [said, setSaid] = useState("");
  const now = useNow();

  const z = zone.data;
  const to = picked && z && picked !== z.timezone ? picked : null;
  const preview = useZonePreview(to);
  const agents = preview.data?.agents;
  const mine = z?.mine && z.mine !== z.timezone && z.mine !== to ? z.mine : null;

  const save = () => {
    if (!to) return;
    setSaid("");
    change.mutate(to, {
      onSuccess: (d) => {
        setPicked(null);
        const n = d.agents.length;
        setSaid(`Times are now in ${zoneText(d.timezone)}.${n ? ` ${n} scheduled ${n === 1 ? "agent runs" : "agents run"} by its clock.` : ""}`);
      },
    });
  };

  return (
    <div className="page mb">
      <header className="page-head">
        <div>
          <div className="eyebrow">Workspace</div>
          <h1>Time zone</h1>
          <p className="sub" style={{ maxWidth: 780 }}>
            One clock for everyone in {me.org_name}, wherever they are.
          </p>
        </div>
      </header>

      {!me.can_manage_members ? (
        <div className="mb-empty-invites">
          Times are in {zoneText(me.timezone)}. Only the workspace owner and admins can change it.
        </div>
      ) : (
        <>
          {said && <Notice onClose={() => setSaid("")}>{said}</Notice>}
          <Problem>{change.error?.message || preview.error?.message || (zone.isError && !z && "The time zone could not be loaded.")}</Problem>
          {!z && !zone.isError && <Skeleton />}
          {z && (
            <div className="sec-cards">
              <section className="mb-card" aria-labelledby="tz-now">
                <h2 id="tz-now">{zoneText(z.timezone, now)}</h2>
                <p className="tz-clock">
                  It is {formatTime(now, z.timezone, "clock")} there, {formatTime(now, z.timezone, "longDate")}.
                </p>
                <ul className="tz-what">
                  <li>Every time in the app is shown in it, and reports are dated by it.</li>
                  <li>Scheduled agents run by its clock, and keep to it when the clocks change.</li>
                  <li>Daily and monthly limits start again at its midnight.</li>
                </ul>
              </section>

              <section className="mb-card" aria-labelledby="tz-change">
                <h2 id="tz-change">Change it</h2>
                <div className="tz-pick">
                  <ZoneSelect
                    zones={z.zones}
                    value={to ?? z.timezone}
                    disabled={change.isPending}
                    onChange={(tz) => {
                      setSaid("");
                      change.reset();
                      setPicked(tz);
                    }}
                  />
                  {mine && (
                    <button type="button" className="btn btn-sm" onClick={() => setPicked(mine)} disabled={change.isPending}>
                      Use this browser&apos;s: {mine.replace(/_/g, " ")}
                    </button>
                  )}
                </div>

                {to && (
                  <div className="tz-preview" aria-live="polite">
                    <p>
                      It is {formatTime(now, to, "clock")} in {zoneText(to, now)}. What has already happened keeps its moment; it is shown by the new
                      clock. Limits for today and this month are counted from the new midnight at once.
                    </p>
                    {!agents && !preview.isError && <p className="mb-small">Working out what this moves…</p>}
                    {agents?.length === 0 && <p>No agent has a scheduled run ahead, so no run moves.</p>}
                    {agents && agents.length > 0 && (
                      <>
                        <p>
                          <b>{agents.length === 1 ? "One scheduled agent moves" : `${agents.length} scheduled agents move`}:</b> each keeps the time of day
                          it was given, by the new clock.
                        </p>
                        <div className="tz-scroll">
                          <table className="tz-table">
                            <thead>
                              <tr>
                                <th>Agent</th>
                                <th>Next run now</th>
                                <th>Next run then</th>
                              </tr>
                            </thead>
                            <tbody>
                              {agents.map((a) => (
                                <tr key={a.id}>
                                  <th scope="row">
                                    <Link to={`/agents/${a.id}`}>{a.name}</Link>
                                  </th>
                                  <td>{at(a.before, z.timezone)}</td>
                                  <td>
                                    {a.after ? at(a.after, to) : "—"}
                                    {a.after && <span className="dim">{moved(a.before, a.after)}</span>}
                                  </td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        </div>
                      </>
                    )}
                    <div className="tz-actions">
                      <button type="button" className="btn btn-primary" onClick={save} disabled={change.isPending || !agents}>
                        {change.isPending ? "Changing…" : `Change to ${to.replace(/_/g, " ")}`}
                      </button>
                      <button type="button" className="btn" onClick={() => setPicked(null)} disabled={change.isPending}>
                        Cancel
                      </button>
                    </div>
                  </div>
                )}
                <p className="mb-small">The change is kept in the audit trail.</p>
              </section>
            </div>
          )}
        </>
      )}
    </div>
  );
}

const at = (iso: string, tz: string) => `${formatWhen(iso, tz)} ${offsetText(tz, new Date(iso))}`;

/** "5 h 30 min earlier": how far the run itself moves. */
function moved(before: string, after: string): string {
  const minutes = Math.round((Date.parse(after) - Date.parse(before)) / 60000);
  if (!minutes) return "the same moment";
  const n = Math.abs(minutes);
  const parts = [Math.floor(n / 1440) && `${Math.floor(n / 1440)} d`, Math.floor((n % 1440) / 60) && `${Math.floor((n % 1440) / 60)} h`, n % 60 && `${n % 60} min`];
  return `${parts.filter(Boolean).join(" ")} ${minutes < 0 ? "earlier" : "later"}`;
}

/** The time now, kept up to the minute. */
function useNow() {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const id = setInterval(() => setNow(new Date()), 15_000);
    return () => clearInterval(id);
  }, []);
  return now;
}
