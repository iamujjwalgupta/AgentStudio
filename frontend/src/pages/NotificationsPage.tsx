import { useState } from "react";
import { Link } from "react-router-dom";
import { useNotifications, useSetNotification, type NotifyChannel, type NotifyEvent } from "@/api/notifications";
import { useCurrentUser } from "@/app/RequireAuth";
import { Notice, Problem, Skeleton } from "@/components/bits";
import { ago } from "@/lib/runs";

/**
 * Notifications: which messages the workspace sends, by its own email and Slack connections, and
 * what became of the recent ones, so a message that never arrived can be explained.
 */

const CHANNELS: { id: NotifyChannel; title: string; connection: string }[] = [
  { id: "email", title: "Email", connection: "an email (SMTP) connection" },
  { id: "slack", title: "Slack", connection: "a Slack connection" },
];
const STATE = { sent: "Sent", failed: "Failed", skipped: "Not sent" };

export function NotificationsPage() {
  const me = useCurrentUser();
  const page = useNotifications(me.can_manage_members);
  const save = useSetNotification();
  const [saved, setSaved] = useState("");
  const [problemsOnly, setProblemsOnly] = useState(false);
  const p = page.data;

  const choose = (event: NotifyEvent, channel: NotifyChannel, on: boolean) => {
    setSaved("");
    const channels = CHANNELS.map((c) => c.id).filter((c) => (c === channel ? on : event.channels.includes(c)));
    const by = CHANNELS.filter((c) => channels.includes(c.id)).map((c) => c.title);
    save.mutate(
      { event: event.id, channels },
      { onSuccess: () => setSaved(`${event.label}: ${by.length ? `sent by ${by.join(" and ")}` : "not sent"}.`) },
    );
  };
  const missing = p ? CHANNELS.filter((c) => !p.available[c.id]) : [];
  const recent = p?.recent.filter((d) => !problemsOnly || d.status !== "sent") ?? [];

  return (
    <div className="page mb">
      <header className="page-head">
        <div>
          <div className="eyebrow">Workspace</div>
          <h1>Notifications</h1>
          <p className="sub" style={{ maxWidth: 780 }}>
            Which messages this workspace sends. They go through its own email and Slack connections.
          </p>
        </div>
      </header>

      {!me.can_manage_members ? (
        <div className="mb-empty-invites">Only the workspace owner and admins can see or change notifications.</div>
      ) : (
        <>
          {saved && <Notice onClose={() => setSaved("")}>{saved}</Notice>}
          <Problem>{save.error?.message || (page.isError && !p && "The notification settings could not be loaded.")}</Problem>
          {!p && !page.isError && <Skeleton />}
          {p && (
            <div className="sec-cards">
              <section className="mb-card" aria-labelledby="nt-events">
                <h2 id="nt-events">What is sent</h2>
                {missing.map((c) => (
                  <p key={c.id} className="mb-small" style={{ margin: "0 0 12px" }}>
                    Nothing goes by {c.title} until the workspace has {c.connection}. <Link to="/connections">Open Connections</Link>
                  </p>
                ))}
                <table className="nt-grid">
                  <thead>
                    <tr>
                      <th scope="col">Message</th>
                      {CHANNELS.map((c) => (
                        <th key={c.id} scope="col">
                          {c.title}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {p.events.map((e) => (
                      <tr key={e.id}>
                        <th scope="row">
                          <b>{e.label}</b>
                          <span>Email goes to: {e.to[0]!.toLowerCase() + e.to.slice(1)}</span>
                        </th>
                        {CHANNELS.map((c) => (
                          <td key={c.id}>
                            <input
                              type="checkbox"
                              aria-label={`${e.label}: ${c.title}`}
                              checked={e.channels.includes(c.id)}
                              disabled={save.isPending}
                              onChange={(ev) => choose(e, c.id, ev.target.checked)}
                            />
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
                <p className="mb-small">Slack messages go to the channel set in the Slack connection.</p>
              </section>

              <section className="mb-card" aria-labelledby="nt-recent">
                <h2 id="nt-recent">Recent messages</h2>
                {p.recent.length === 0 ? (
                  <p className="mb-small">None yet.</p>
                ) : (
                  <>
                    <label className="mb-small" style={{ display: "flex", gap: 8, alignItems: "center", margin: "0 0 12px" }}>
                      <input type="checkbox" checked={problemsOnly} onChange={(e) => setProblemsOnly(e.target.checked)} />
                      Only those that did not arrive
                    </label>
                    {recent.length === 0 && <p className="mb-small">All the recent messages were sent.</p>}
                    <ul className="nt-sent">
                      {recent.map((d) => (
                        <li key={d.id}>
                          <span className={`nt-state ${d.status}`}>{STATE[d.status]}</span>
                          <span className="grow">
                            <b>{d.subject || d.label}</b>
                            {d.channel === "email" ? "Email" : "Slack"}
                            {d.recipient && ` to ${d.recipient}`}
                            {d.status !== "sent" && d.detail && `. ${d.detail}`}
                          </span>
                          <time dateTime={d.at}>{ago(d.at)}</time>
                        </li>
                      ))}
                    </ul>
                  </>
                )}
              </section>
            </div>
          )}
        </>
      )}
    </div>
  );
}
