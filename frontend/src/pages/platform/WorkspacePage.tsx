import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import {
  usePlatform,
  usePlatformChange,
  usePlatformGet,
  type PlatformChange,
  type PlatformWorkspaceDetail,
  type SupportRun,
  type SupportRunRow,
} from "@/api/platform";
import { Dialog, Field, Notice, Problem, Skeleton } from "@/components/bits";
import { formatWhen } from "@/lib/format";
import { SUPPORT_STATUS } from "@/pages/IdentityPage";
import { HERE, typedUsd, usd } from "./format";
import { Spend } from "./WorkspacesPage";

type Asking = "suspend" | "reactivate" | "name" | "limit" | "owner" | "support";
const SIGN_ON = { off: "Off", on: "On, beside passwords", required: "Required" };
const roleName = (r: string) => r[0]!.toUpperCase() + r.slice(1);

/** One workspace: whose it is, what it may spend, and closing or opening it. Never what is in it. */
export function WorkspacePage() {
  const { id = "" } = useParams();
  const { me } = usePlatform();
  const one = usePlatformGet<PlatformWorkspaceDetail>(`/workspaces/${id}`);
  const change = usePlatformChange();
  const [asking, setAsking] = useState<Asking | null>(null);
  const [text, setText] = useState("");
  const [said, setSaid] = useState("");
  const w = one.data?.id === id ? one.data : undefined;

  const ask = (what: Asking, start = "") => {
    change.reset();
    setText(start);
    setAsking(what);
  };
  const send = (c: PlatformChange, told: string) =>
    change.mutate(c, {
      onSuccess: () => {
        setAsking(null);
        setSaid(told);
      },
    });
  const path = `/workspaces/${id}`;
  const typed = typedUsd(text);
  const dialog = { kicker: w?.name ?? "", busy: change.isPending, error: change.error?.message, onClose: () => setAsking(null) };
  const mine = w?.support.find((r) => r.requestedBy === me.name && r.status === "requested");

  return (
    <div className="page mb">
      <Link className="pf-back" to="/platform/workspaces">
        ← All workspaces
      </Link>
      {one.isError && <Problem>{one.error.message}</Problem>}
      {!w && !one.isError && <Skeleton />}
      {w && (
        <>
          <header className="page-head">
            <div>
              <div className="eyebrow">Workspace</div>
              <h1>
                {w.name}{" "}
                <span className={`id-chip ${w.suspendedAt ? "bad" : "ok"}`} style={{ verticalAlign: "middle" }}>
                  {w.suspendedAt ? "Suspended" : "Active"}
                </span>
              </h1>
              <p className="sub">Created {formatWhen(w.createdAt, HERE)}</p>
            </div>
            <div className="id-actions">
              <button className="btn" onClick={() => ask("name", w.name)}>
                Rename
              </button>
              {w.suspendedAt ? (
                <button className="btn btn-primary" onClick={() => ask("reactivate")}>
                  Reactivate
                </button>
              ) : (
                <button className="btn btn-danger" onClick={() => ask("suspend")}>
                  Suspend
                </button>
              )}
            </div>
          </header>
          {said && <Notice onClose={() => setSaid("")}>{said}</Notice>}
          {w.suspendedAt && (
            <p className="id-warn" style={{ margin: "0 0 14px" }}>
              Suspended {formatWhen(w.suspendedAt, HERE)}: {w.suspendedWhy} Nobody can open it, and nothing in it runs. Nothing
              has been deleted.
            </p>
          )}
          <div className="pf-cols">
            <div className="pf-stack">
              <section className="mb-card" aria-labelledby="ws-people">
                <h2 id="ws-people">People ({w.members})</h2>
                <ul className="id-list">
                  {w.people.map((p) => (
                    <li key={p.id}>
                      <div className="grow">
                        <b>
                          {p.name} {p.disabled && <span className="id-chip bad">Account off</span>}
                        </b>
                        <span>{p.email}</span>
                      </div>
                      <span className={`mb-role ${p.id === w.owner?.id ? "owner" : p.role}`}>
                        {p.id === w.owner?.id ? "Owner" : roleName(p.role)}
                      </span>
                    </li>
                  ))}
                </ul>
                {!w.people.length && <p className="mb-small">Nobody has joined yet.</p>}
              </section>
              <section className="mb-card" aria-labelledby="ws-runs">
                <div className="id-card-head">
                  <h2 id="ws-runs">Runs</h2>
                  {!w.mayReadRuns && !mine && (
                    <button className="btn btn-sm" onClick={() => ask("support")}>
                      Ask to read runs
                    </button>
                  )}
                </div>
                {w.mayReadRuns ? (
                  <>
                    <p className="mb-small" style={{ margin: "0 0 10px" }}>
                      The owner lets you read runs until {formatWhen(w.mayReadRuns.expiresAt, HERE)}. Each one you open is
                      recorded here and in the workspace&rsquo;s own audit trail.
                    </p>
                    <Runs workspace={id} />
                  </>
                ) : (
                  <p className="mb-small" style={{ margin: 0 }}>
                    {mine
                      ? "You asked to read runs. The owner has not decided yet."
                      : "Private to the workspace. If you need to look into a problem, ask the owner to let you read runs for a while."}
                  </p>
                )}
                {w.support.length > 0 && (
                  <ul className="id-list" style={{ marginTop: 10 }} aria-label="Requests to read runs">
                    {w.support.slice(0, 5).map((r) => (
                      <li key={r.id}>
                        <div className="grow">
                          <b>
                            {r.requestedBy} <span className={`id-chip ${SUPPORT_STATUS[r.status][1]}`}>{SUPPORT_STATUS[r.status][0]}</span>
                          </b>
                          <span>
                            {r.reason} · asked {formatWhen(r.createdAt, HERE)}
                          </span>
                        </div>
                      </li>
                    ))}
                  </ul>
                )}
              </section>
            </div>
            <div className="pf-stack">
              <section className="mb-card" aria-labelledby="ws-spend">
                <div className="id-card-head">
                  <h2 id="ws-spend">Spending this month</h2>
                  <button className="btn btn-sm" onClick={() => ask("limit", w.ownLimit === null ? "" : String(w.ownLimit))}>
                    Change limit
                  </button>
                </div>
                <div style={{ fontSize: 16 }}>
                  <Spend w={w} />
                </div>
                <p className="mb-small">
                  {w.ownLimit !== null
                    ? "This workspace has its own limit."
                    : w.limit !== null
                      ? "The limit for every workspace applies, from Policies."
                      : "No limit."}{" "}
                  At the limit, model calls stop until next month or a higher limit.
                </p>
              </section>
              <section className="mb-card" aria-labelledby="ws-about">
                <div className="id-card-head">
                  <h2 id="ws-about">About</h2>
                  {w.people.some((p) => p.id !== w.owner?.id && !p.disabled) && (
                    <button className="btn btn-sm" onClick={() => ask("owner")}>
                      Change owner
                    </button>
                  )}
                </div>
                <dl className="pf-facts" style={{ gridTemplateColumns: "130px minmax(0, 1fr)" }}>
                  <dt>Owner</dt>
                  <dd>{w.owner ? `${w.owner.name} (${w.owner.email})` : "Not joined yet"}</dd>
                  <dt>Published agents</dt>
                  <dd>{w.publishedAgents}</dd>
                  <dt>Runs, 30 days</dt>
                  <dd>{w.runs30Days}</dd>
                  <dt>Company sign-in</dt>
                  <dd>{SIGN_ON[w.singleSignOn]}</dd>
                  <dt>Directory</dt>
                  <dd>{w.directory ? "Connected" : "Not connected"}</dd>
                </dl>
              </section>
            </div>
          </div>

          {asking === "suspend" && (
            <Dialog
              {...dialog}
              title="Suspend this workspace?"
              send="Suspend workspace"
              danger
              disabled={!text.trim()}
              onSend={() => send({ method: "POST", path: `${path}/suspend`, body: { reason: text.trim() } }, "Suspended. Its runs have been told to stop.")}
            >
              <p className="help">
                Nobody can open it, its API keys and schedules stop, and runs in progress are stopped. Runs waiting for a
                decision stay as they are. Nothing is deleted, and you can reactivate it at any time.
              </p>
              <Field label="Why" hint="Its people see this.">
                <textarea className="input" autoFocus value={text} maxLength={500} onChange={(e) => setText(e.target.value)} />
              </Field>
            </Dialog>
          )}
          {asking === "reactivate" && (
            <Dialog {...dialog} title="Reactivate this workspace?" send="Reactivate" onSend={() => send({ method: "POST", path: `${path}/reactivate` }, "Active again.")}>
              <p className="help">Its people can open it again, and its schedules and API keys work again. Runs that were stopped do not start by themselves.</p>
            </Dialog>
          )}
          {asking === "name" && (
            <Dialog {...dialog} title="Rename this workspace" send="Rename" disabled={!text.trim() || text.trim() === w.name} onSend={() => send({ method: "PATCH", path, body: { name: text.trim() } }, "Renamed.")}>
              <Field label="Name">
                <input className="input" autoFocus value={text} maxLength={80} onChange={(e) => setText(e.target.value)} />
              </Field>
            </Dialog>
          )}
          {asking === "limit" && (
            <Dialog
              {...dialog}
              title="Monthly spending limit"
              send="Save limit"
              disabled={typed === undefined || typed === w.ownLimit}
              onSend={() => send({ method: "PATCH", path, body: { monthlyUsd: typed ?? null } }, typed == null ? "This workspace has no limit of its own now." : `Limited to ${usd(typed)} a month.`)}
            >
              <Field label="Dollars a month" hint="Leave it empty to use the limit for every workspace, from Policies. 0 stops model calls altogether.">
                <input className="input" autoFocus inputMode="decimal" value={text} onChange={(e) => setText(e.target.value)} placeholder="e.g. 500" />
              </Field>
              {typed === undefined && <p className="mb-small">Enter an amount in dollars, such as 500 or 99.50.</p>}
            </Dialog>
          )}
          {asking === "owner" && (
            <Dialog {...dialog} title="Hand this workspace to someone else" send="Change owner" disabled={!text} onSend={() => send({ method: "PATCH", path, body: { ownerEmail: text } }, "The workspace has a new owner.")}>
              <p className="help">For when its owner has left. The new owner decides everything in it. The current one stays as an admin.</p>
              <Field label="New owner">
                <select className="input" autoFocus value={text} onChange={(e) => setText(e.target.value)}>
                  <option value="">Choose a member</option>
                  {w.people
                    .filter((p) => p.id !== w.owner?.id && !p.disabled)
                    .map((p) => (
                      <option key={p.id} value={p.email}>
                        {p.name} ({p.email})
                      </option>
                    ))}
                </select>
              </Field>
            </Dialog>
          )}
          {asking === "support" && (
            <Dialog
              {...dialog}
              title="Ask to read this workspace's runs"
              send="Send request"
              disabled={!text.trim()}
              onSend={() => send({ method: "POST", path: `${path}/support-access`, body: { reason: text.trim() } }, "The owner has been asked.")}
            >
              <p className="help">The owner decides, and for how long. Only you will be able to read them, and they can end it at any time.</p>
              <Field label="Why you need to" hint="The owner sees this.">
                <textarea className="input" autoFocus value={text} maxLength={500} onChange={(e) => setText(e.target.value)} />
              </Field>
            </Dialog>
          )}
        </>
      )}
    </div>
  );
}

const words = (v: unknown) => (typeof v === "string" ? v : JSON.stringify(v, null, 2));
const statusName = (s: string) => s.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());

function Runs({ workspace }: { workspace: string }) {
  const list = usePlatformGet<{ runs: SupportRunRow[] }>(`/workspaces/${workspace}/runs`);
  const [open, setOpen] = useState("");
  if (open) return <OneRun path={`/workspaces/${workspace}/runs/${open}`} onBack={() => setOpen("")} />;
  if (list.isError) return <Problem>{list.error.message}</Problem>;
  if (!list.data) return <Skeleton />;
  if (!list.data.runs.length) return <p className="mb-small">It has no runs yet.</p>;
  return (
    <div className="al-table pf-table pf-runs" role="table" aria-label="Runs">
      {list.data.runs.map((r) => (
        <div key={r.id} className="al-row" role="row">
          <div className="al-main" role="cell">
            <b>{r.agent}</b>
            {r.error && <div className="al-desc">{r.error}</div>}
          </div>
          <div className="al-small" role="cell">{statusName(r.status)}</div>
          <div className="al-small" role="cell">{formatWhen(r.started_at, HERE)}</div>
          <div className="al-small" role="cell">{r.cost === null ? "" : usd(r.cost)}</div>
          <div role="cell">
            <button className="btn btn-sm" aria-label={`Read ${r.agent}, ${formatWhen(r.started_at, HERE)}`} onClick={() => setOpen(r.id)}>
              Read
            </button>
          </div>
        </div>
      ))}
    </div>
  );
}

function OneRun({ path, onBack }: { path: string; onBack: () => void }) {
  const one = usePlatformGet<SupportRun>(path);
  const d = one.data && "run" in one.data ? one.data : undefined;
  return (
    <div>
      <button className="btn btn-sm" onClick={onBack}>
        ← All runs
      </button>
      {one.isError && <Problem>{one.error.message}</Problem>}
      {!d && !one.isError && <Skeleton />}
      {d && (
        <>
          <p style={{ margin: "12px 0" }}>
            <b>{d.run.agent}</b> · {statusName(d.run.status)} · {formatWhen(d.run.started_at, HERE)}
          </p>
          {d.run.error && <Problem>{d.run.error}</Problem>}
          {(
            [
              ["Asked", d.run.input],
              ["Answer", d.run.output],
            ] as const
          ).map(([label, v]) =>
            v == null || v === "" ? null : (
              <div key={label} className="pf-step">
                <b>{label}</b>
                <pre>{words(v)}</pre>
              </div>
            ),
          )}
          {d.steps.map((s) => (
            <div key={s.idx} className="pf-step">
              <b>
                {s.idx}. {s.title || s.tool || s.kind}
              </b>{" "}
              <span className="dim">{statusName(s.status)}</span>
              {s.input != null && <pre>{words(s.input)}</pre>}
              {s.output != null && <pre>{words(s.output)}</pre>}
            </div>
          ))}
          {d.approvals.map((a, i) => (
            <div key={i} className="pf-step">
              <b>Approval: {a.tool}</b> <span className="dim">{statusName(a.status)}</span>
              <pre>{words(a.payload)}</pre>
              {a.comment && <p className="mb-small">{a.comment}</p>}
            </div>
          ))}
        </>
      )}
    </div>
  );
}
