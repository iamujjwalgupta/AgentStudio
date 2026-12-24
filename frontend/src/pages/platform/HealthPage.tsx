import { usePlatformGet, type PlatformHealth } from "@/api/platform";
import { Problem, Skeleton } from "@/components/bits";

const WORKERS: { id: keyof PlatformHealth["workers"]; name: string; does: string }[] = [
  { id: "schedules", name: "Schedules", does: "Starts agents on their schedules" },
  { id: "recovery", name: "Recovery", does: "Carries on runs that were interrupted" },
  { id: "reminders", name: "Reminders", does: "Reminds people of outcome checks nobody has answered" },
  { id: "alerts", name: "Alerts", does: "Tells workspaces what needs their attention" },
  { id: "tracing", name: "Traces", does: "Sends a technical trace of each run, without its content" },
];

/** Whether work is moving across every workspace. Counts only: what is in a run stays with its workspace. */
export function HealthPage() {
  const health = usePlatformGet<PlatformHealth>("/health");
  const h = health.data;
  const n = (v: number) => v.toLocaleString("en-US");
  return (
    <div className="page mb">
      <header className="page-head">
        <div>
          <div className="eyebrow">Administration</div>
          <h1>Health</h1>
          <p className="sub" style={{ maxWidth: 780 }}>
            Whether work is moving, across all workspaces together. These are counts: what is in a run stays with its workspace.
          </p>
        </div>
        <button className="btn" disabled={health.isFetching} onClick={() => health.refetch()}>
          {health.isFetching ? "Checking…" : "Check again"}
        </button>
      </header>
      <Problem>{health.error?.message}</Problem>
      {!h ? (
        !health.isError && <Skeleton />
      ) : (
        <div className="pf-stack">
          <section className="mb-card" aria-label="Now">
            <h2>Now</h2>
            <ul className="id-list">
              <Line title="Runs at work" value={n(h.now.running)} />
              <Line title="Runs that stopped responding" value={n(h.now.stuck)} bad={h.now.stuck > 0} />
              <Line
                title="Interrupted runs waiting to be carried on"
                value={n(h.now.interrupted)}
                bad={h.now.interrupted > 0}
                note={h.workers.recovery ? "Recovery takes them up within a minute or so." : "Recovery is off, so nothing carries them on."}
              />
              <Line title="Runs waiting for an approval" value={n(h.now.awaitingApproval)} />
              <Line title="Runs waiting for an outcome check" value={n(h.now.awaitingCheck)} />
              <Line
                title="Schedules more than five minutes late"
                value={n(h.now.lateSchedules)}
                bad={h.now.lateSchedules > 0}
                note={h.workers.schedules ? undefined : "This app does not start schedules itself; something outside may."}
              />
              <Line title="Open alerts nobody has said they know about" value={n(h.now.openAlerts)} />
            </ul>
          </section>
          <section className="mb-card" aria-label="Last 24 hours">
            <h2>Last 24 hours</h2>
            <ul className="id-list">
              <Line title="Runs started" value={n(h.lastDay.started)} note={`In ${n(h.lastDay.workspaces)} ${h.lastDay.workspaces === 1 ? "workspace" : "workspaces"}`} />
              <Line title="Completed" value={n(h.lastDay.completed)} />
              <Line
                title="Failed"
                value={n(h.lastDay.failed)}
                note={h.lastDay.failed ? `In ${n(h.lastDay.failedIn)} ${h.lastDay.failedIn === 1 ? "workspace" : "workspaces"}` : undefined}
              />
              <Line title="Messages that could not be delivered" value={n(h.lastDay.notDelivered)} bad={h.lastDay.notDelivered > 0} />
            </ul>
          </section>
          <section className="mb-card" aria-label="Background work">
            <h2>Background work</h2>
            <ul className="id-list">
              {WORKERS.map((w) => (
                <li key={w.id}>
                  <span className="grow">
                    <b>{w.name}</b>
                    <span>{w.does}</span>
                  </span>
                  <span className={`id-chip ${h.workers[w.id] ? "ok" : ""}`}>{h.workers[w.id] ? "On" : "Off"}</span>
                </li>
              ))}
            </ul>
            <p className="pf-foot">Set where the app is installed. Version {h.build}.</p>
          </section>
        </div>
      )}
    </div>
  );
}

function Line({ title, value, note, bad }: { title: string; value: string; note?: string; bad?: boolean }) {
  return (
    <li>
      <span className="grow">
        <b>{title}</b>
        {note && <span>{note}</span>}
      </span>
      <span className={`id-chip ${bad ? "bad" : ""}`}>{value}</span>
    </li>
  );
}
