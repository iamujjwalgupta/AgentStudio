import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { usePlatformChange, usePlatformGet, type PlatformWorkspace, type PlatformWorkspaces } from "@/api/platform";
import { CopyLine, Dialog, Field, Problem, Skeleton } from "@/components/bits";
import { Pagination } from "@/components/Pagination";
import { usd } from "./format";
import type { Zones } from "@/api/timezone";
import { ZoneSelect } from "@/components/ZoneSelect";
import { HERE } from "@/lib/time";

export function Spend({ w }: { w: Pick<PlatformWorkspace, "spentThisMonth" | "limit"> }) {
  const share = w.limit === null ? 0 : w.limit === 0 ? 1 : w.spentThisMonth / w.limit;
  return (
    <>
      {usd(w.spentThisMonth)}
      {w.limit !== null && (
        <>
          <span className="dim"> of {usd(w.limit)}</span>
          <div className={`pf-meter${share >= 1 ? " over" : ""}`} aria-hidden="true">
            <i style={{ width: `${Math.min(100, share * 100)}%` }} />
          </div>
        </>
      )}
    </>
  );
}

/** Every workspace here: whose it is, how big it is and what it spends. */
export function WorkspacesPage() {
  const [q, setQ] = useState("");
  const [status, setStatus] = useState("");
  const [page, setPage] = useState(1);
  const [creating, setCreating] = useState(false);
  const list = usePlatformGet<PlatformWorkspaces>(`/workspaces?${new URLSearchParams({ q, status, page: String(page) })}`);
  const d = list.data;
  return (
    <div className="page mb">
      <header className="page-head">
        <div>
          <div className="eyebrow">Administration</div>
          <h1>Workspaces</h1>
          <p className="sub" style={{ maxWidth: 780 }}>
            Who has a workspace here, and what it uses. What is inside one, its agents, runs and files, stays private to it.
          </p>
        </div>
        <button className="btn btn-primary" onClick={() => setCreating(true)}>
          + Create workspace
        </button>
      </header>
      {list.isError && <Problem>{list.error.message}</Problem>}
      {!d && list.isPending && <Skeleton />}
      {d && (
        <>
          <div className="pf-tiles">
            {(
              [
                [d.counts.workspaces, "workspaces"],
                [d.counts.suspended, "suspended"],
                [d.counts.people, "people with an account"],
                [usd(d.counts.spent), "spent on models this month"],
              ] as const
            ).map(([n, label]) => (
              <div key={label} className="pf-tile">
                <b>{n}</b>
                <span>{label}</span>
              </div>
            ))}
          </div>
          <div className="pf-bar">
            <input
              className="input"
              type="search"
              aria-label="Search workspaces"
              placeholder="Search by workspace or owner"
              value={q}
              onChange={(e) => {
                setQ(e.target.value);
                setPage(1);
              }}
            />
            <select
              className="input"
              aria-label="Which workspaces"
              value={status}
              onChange={(e) => {
                setStatus(e.target.value);
                setPage(1);
              }}
            >
              <option value="">All workspaces</option>
              <option value="active">Active</option>
              <option value="suspended">Suspended</option>
            </select>
          </div>
          {!d.workspaces.length ? (
            <div className="mb-empty-invites">No workspace matches.</div>
          ) : (
            <div className="al-table pf-table pf-ws" role="table" aria-label="Workspaces">
              <div className="al-row al-head" role="row">
                {["Workspace", "Owner", "People", "Runs, 30 days", "This month", "Status"].map((h) => (
                  <div key={h} role="columnheader">{h}</div>
                ))}
              </div>
              {d.workspaces.map((w) => (
                <div key={w.id} className="al-row" role="row">
                  <div className="al-main" role="cell">
                    <Link className="al-name" to={`/platform/workspaces/${w.id}`}>
                      {w.name}
                    </Link>
                    <div className="al-desc">{w.publishedAgents === 1 ? "1 published agent" : `${w.publishedAgents} published agents`}</div>
                  </div>
                  <div className="al-small" role="cell">
                    {w.owner ? w.owner.name : "Not joined yet"}
                    {w.owner && <div className="dim">{w.owner.email}</div>}
                  </div>
                  <div className="al-small" role="cell">{w.members}</div>
                  <div className="al-small" role="cell">{w.runs30Days}</div>
                  <div className="al-small" role="cell">
                    <Spend w={w} />
                  </div>
                  <div role="cell">
                    <span className={`id-chip ${w.suspendedAt ? "bad" : "ok"}`}>{w.suspendedAt ? "Suspended" : "Active"}</span>
                  </div>
                </div>
              ))}
            </div>
          )}
          {d.total > d.pageSize && (
            <Pagination currentPage={d.page} totalItems={d.total} pageSize={d.pageSize} onPageChange={setPage} itemLabel="workspace" itemLabelPlural="workspaces" />
          )}
        </>
      )}
      {creating && <CreateDialog onClose={() => setCreating(false)} />}
    </div>
  );
}

function CreateDialog({ onClose }: { onClose: () => void }) {
  const make = usePlatformChange<{ id: string; link: string | null }>();
  const navigate = useNavigate();
  const [name, setName] = useState("");
  const [ownerEmail, setOwnerEmail] = useState("");
  const zones = usePlatformGet<Zones>(`/timezones?${new URLSearchParams({ mine: HERE })}`).data;
  const [zone, setZone] = useState<string | null>(null);
  const timezone = zone ?? zones?.mine ?? "UTC";
  if (make.data?.link) {
    return (
      <Dialog kicker="New workspace" title={`Send this link to ${ownerEmail.trim()}`} onClose={() => navigate(`/platform/workspaces/${make.data!.id}`)}>
        <p className="help">They have no account yet. The workspace becomes theirs when they open the link and create one. It works for 14 days.</p>
        <CopyLine value={make.data.link} label="invitation link" />
      </Dialog>
    );
  }
  return (
    <Dialog
      kicker="New workspace"
      title="Create a workspace"
      send="Create workspace"
      disabled={!name.trim() || !ownerEmail.trim()}
      busy={make.isPending}
      error={make.error?.message}
      onClose={onClose}
      onSend={() =>
        make.mutate(
          { method: "POST", path: "/workspaces", body: { name: name.trim(), ownerEmail: ownerEmail.trim(), timezone } },
          { onSuccess: (made) => !made.link && navigate(`/platform/workspaces/${made.id}`) },
        )
      }
    >
      <Field label="Workspace name">
        <input className="input" autoFocus value={name} maxLength={80} onChange={(e) => setName(e.target.value)} />
      </Field>
      <Field label="Owner's email" hint="Someone with an account gets it at once. Anyone else gets a link to accept. You do not become a member.">
        <input className="input" type="email" value={ownerEmail} maxLength={320} onChange={(e) => setOwnerEmail(e.target.value)} />
      </Field>
      <Field label="Time zone" hint="Its times are shown in it, and its schedules run by it. Its owner can change it.">
        <ZoneSelect zones={zones?.zones ?? ["UTC"]} value={timezone} onChange={setZone} />
      </Field>
    </Dialog>
  );
}
