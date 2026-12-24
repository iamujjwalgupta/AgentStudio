import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { PERIODS, useKnownAbout, useOperations, useSaveAlertRules } from "@/api/operations";
import type { AgentRow, AlertNumber, AlertRules, Operations } from "@/api/operations";
import { Dialog, Field, Notice, Problem, Skeleton, Toggle } from "@/components/bits";
import { AttentionList, DailyRuns, Period, PERIOD_NAME, percent, Reasons, Tiles, took } from "@/components/health";
import { fmtUsd } from "./UsagePage";
import { Time } from "@/components/Time";

/** Operations: what needs attention now, and how every agent in the workspace is doing. */
export function OperationsPage() {
  const [sp, setSp] = useSearchParams();
  const asked = Number(sp.get("days"));
  const days = (PERIODS as readonly number[]).includes(asked) ? asked : 7;
  const page = useOperations(days);
  const know = useKnownAbout();
  const [rules, setRules] = useState(false);
  const [said, setSaid] = useState("");
  const data = page.data;

  return (
    <div className="page ux">
      <header className="page-head">
        <div>
          <div className="eyebrow">Workspace</div>
          <h1>Operations</h1>
          <p className="sub">How your agents are doing, and what needs someone’s attention. Tests, dry runs and evaluations are left out.</p>
        </div>
        <div className="ux-head-actions">
          <Period days={days} onChange={(d) => setSp({ days: String(d) }, { replace: true })} />
        </div>
      </header>
      {said && <Notice onClose={() => setSaid("")}>{said}</Notice>}
      {page.isError && !data ? (
        <Problem>{page.error.message || "This could not be loaded."}</Problem>
      ) : !data ? (
        <Skeleton />
      ) : (
        <>
          <section className="ux-card" aria-label="Needs attention">
            <div className="ux-card-head">
              <div>
                <h2>Needs attention</h2>
                <span>
                  As it is now, whatever the period.{" "}
                  {!data.sending
                    ? "Shown here only: this installation does not send alerts."
                    : data.rules.notify
                      ? "The owner and admins are told once about each."
                      : "Shown here only: sending is switched off for this workspace."}{" "}
                  {data.sending && data.rules.notify && data.canManage && (
                    <Link to="/notifications" className="link">
                      By email or Slack
                    </Link>
                  )}
                </span>
              </div>
              {data.canManage && (
                <button className="btn btn-sm" onClick={() => setRules(true)}>
                  Alert settings
                </button>
              )}
            </div>
            <Problem>{know.error?.message}</Problem>
            <AttentionList items={data.attention} canManage={data.canManage} busy={know.isPending} onKnown={(a) => know.mutate(a)} />
          </section>
          <Tiles now={data.now} before={data.before} />
          <DailyRuns days={data.daily} />
          <Agents rows={data.agents} days={days} />
          <Reasons health={data} />
        </>
      )}
      {rules && data && (
        <RulesDialog
          data={data}
          onClose={() => setRules(false)}
          onSaved={() => {
            setRules(false);
            setSaid("Alert settings saved.");
          }}
        />
      )}
    </div>
  );
}

function Agents({ rows, days }: { rows: AgentRow[]; days: number }) {
  return (
    <section className="ux-card" aria-label="Agents">
      <div className="ux-card-head">
        <div>
          <h2>Agents</h2>
          <span>Every agent that ran in the last {PERIOD_NAME[days]}, busiest first.</span>
        </div>
      </div>
      {rows.length ? (
        <div className="op-scroll">
          <table className="op-table">
            <thead>
              <tr>
                <th>Agent</th>
                <th className="num">Runs</th>
                <th className="num">Success rate</th>
                <th className="num">Needs review</th>
                <th className="num">Failed</th>
                <th className="num">Typical time</th>
                <th className="num">Cost</th>
                <th className="num">Last run</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((a) => (
                <tr key={a.id}>
                  <td>
                    <Link to={`/agents/${a.id}?tab=health`}>{a.name}</Link>
                  </td>
                  <td className="num">{a.runs.toLocaleString("en-US")}</td>
                  <td className="num">
                    {percent(a.successRate)}
                    {a.successRateBefore != null && a.successRate != null && (
                      <span className="dim op-was"> was {percent(a.successRateBefore)}</span>
                    )}
                  </td>
                  <td className="num">{a.review}</td>
                  <td className="num">{a.failed}</td>
                  <td className="num">{took(a.seconds)}</td>
                  <td className="num">{fmtUsd(a.costUsd)}</td>
                  <td className="num"><Time at={a.lastRunAt} as="ago" /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="dim op-none">No agent ran in this period.</p>
      )}
    </section>
  );
}

const NUMBERS: { name: AlertNumber; label: string; hint: string }[] = [
  { name: "approvalHours", label: "Hours an approval may wait", hint: "After this, it needs attention." },
  { name: "failureRuns", label: "Failed runs in a day", hint: "An agent needs attention from this many…" },
  { name: "failurePercent", label: "Share that failed, %", hint: "…when they are at least this share of its runs." },
  { name: "costTimes", label: "Times the usual day’s cost", hint: "An agent’s day costs this many times its usual day…" },
  { name: "costUsd", label: "Smallest day’s cost, $", hint: "…and at least this much." },
];

function RulesDialog({ data, onClose, onSaved }: { data: Operations; onClose: () => void; onSaved: () => void }) {
  const save = useSaveAlertRules();
  const [notify, setNotify] = useState(data.rules.notify);
  const [off, setOff] = useState(data.rules.off);
  const [typed, setTyped] = useState(() => Object.fromEntries(NUMBERS.map((n) => [n.name, String(data.rules[n.name])])));
  const [wrong, setWrong] = useState("");

  function send() {
    setWrong("");
    const rules = { notify, off } as AlertRules;
    for (const n of NUMBERS) {
      const v = Number(typed[n.name]);
      const { least, most } = data.bounds[n.name];
      if (!typed[n.name].trim() || !Number.isFinite(v) || v < least || v > most)
        return setWrong(`${n.label}: enter a number from ${least} to ${most.toLocaleString("en-US")}.`);
      rules[n.name] = v;
    }
    save.mutate(rules, { onSuccess: onSaved });
  }

  return (
    <Dialog
      kicker="Operations"
      title="Alert settings"
      send="Save"
      busy={save.isPending}
      error={wrong || save.error?.message}
      onSend={send}
      onClose={onClose}
    >
      <Toggle
        title="Send alerts"
        note={
          data.sending
            ? "One message to the owner and admins when something new needs attention."
            : "This installation does not send alerts yet. Your choice is kept for when it does."
        }
        on={notify}
        onChange={setNotify}
      />
      <fieldset className="op-kinds">
        <legend className="eyebrow">What to look for</legend>
        {data.kinds.map((k) => (
          <label key={k.id}>
            <input
              type="checkbox"
              checked={!off.includes(k.id)}
              onChange={(e) => setOff(e.target.checked ? off.filter((x) => x !== k.id) : [...off, k.id])}
            />{" "}
            {k.label}
          </label>
        ))}
      </fieldset>
      <div className="op-numbers">
        {NUMBERS.map((n) => (
          <Field key={n.name} label={n.label} hint={n.hint}>
            <input
              className="input"
              inputMode="decimal"
              value={typed[n.name]}
              onChange={(e) => setTyped({ ...typed, [n.name]: e.target.value })}
            />
          </Field>
        ))}
      </div>
    </Dialog>
  );
}
