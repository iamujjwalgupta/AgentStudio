import { useState } from "react";
import { usePlatform, usePlatformChange, usePlatformGet, type PlatformPerson } from "@/api/platform";
import { Dialog, Notice, Problem, Skeleton } from "@/components/bits";
import { Pagination } from "@/components/Pagination";
import { formatWhen } from "@/lib/format";
import { HERE } from "./format";

type People = { people: PlatformPerson[]; total: number; page: number; pageSize: number };
type Action = "disable" | "enable" | "sign-out";

const ASK: Record<Action, { title: (n: string) => string; note: string; send: string; told: (n: string) => string }> = {
  disable: {
    title: (n) => `Switch off ${n}'s account?`,
    note: "They are signed out everywhere at once and cannot sign in to any workspace, and API keys they made stop. What they made stays where it is. You can switch it on again.",
    send: "Switch off",
    told: (n) => `${n}'s account is off.`,
  },
  enable: {
    title: (n) => `Switch ${n}'s account back on?`,
    note: "They can sign in again, to the workspaces they still belong to.",
    send: "Switch on",
    told: (n) => `${n}'s account is on again.`,
  },
  "sign-out": {
    title: (n) => `Sign ${n} out everywhere?`,
    note: "Every browser they are signed in with stops working now. They can sign in again.",
    send: "Sign out everywhere",
    told: (n) => `${n} is signed out everywhere.`,
  },
};

/** Everyone with an account, whichever workspace they belong to. */
export function PeoplePage() {
  const { me } = usePlatform();
  const [q, setQ] = useState("");
  const [page, setPage] = useState(1);
  const list = usePlatformGet<People>(`/people?${new URLSearchParams({ q, page: String(page) })}`);
  const change = usePlatformChange();
  const [asking, setAsking] = useState<{ who: PlatformPerson; what: Action } | null>(null);
  const [said, setSaid] = useState("");
  const d = list.data;
  return (
    <div className="page mb">
      <header className="page-head">
        <div>
          <div className="eyebrow">Administration</div>
          <h1>People</h1>
          <p className="sub" style={{ maxWidth: 780 }}>
            Everyone with an account here. To change someone&rsquo;s role, ask an admin of their workspace.
          </p>
        </div>
      </header>
      {said && <Notice onClose={() => setSaid("")}>{said}</Notice>}
      <div className="pf-bar">
        <input
          className="input"
          type="search"
          aria-label="Search people"
          placeholder="Search by name or email"
          value={q}
          onChange={(e) => {
            setQ(e.target.value);
            setPage(1);
          }}
        />
      </div>
      {list.isError && <Problem>{list.error.message}</Problem>}
      {!d && list.isPending && <Skeleton />}
      {d && !d.people.length && <div className="mb-empty-invites">Nobody matches.</div>}
      {d && d.people.length > 0 && (
        <div className="al-table pf-table pf-people" role="table" aria-label="People">
          <div className="al-row al-head" role="row">
            {["Person", "Workspaces", "Last seen", ""].map((h) => (
              <div key={h || "actions"} role="columnheader">{h}</div>
            ))}
          </div>
          {d.people.map((p) => (
            <div key={p.id} className="al-row" role="row">
              <div className="al-main" role="cell">
                <b>{p.name}</b> {p.disabledAt && <span className="id-chip bad">Account off</span>}{" "}
                {p.platformAdmin && <span className="id-chip">Platform administrator</span>}
                <div className="al-desc">{p.email}</div>
                {p.managedBy && <div className="al-small dim">Managed by {p.managedBy}</div>}
              </div>
              <div className="al-small" role="cell">
                {p.workspaces.length ? p.workspaces.map((w) => `${w.name} (${w.role})`).join(", ") : "None"}
              </div>
              <div className="al-small" role="cell">{p.lastSeenAt ? formatWhen(p.lastSeenAt, HERE) : "Not recorded"}</div>
              <div className="id-actions" role="cell">
                {!p.disabledAt && (
                  <button className="btn btn-sm" onClick={() => setAsking({ who: p, what: "sign-out" })}>
                    Sign out
                  </button>
                )}
                {p.id !== me.id && !p.platformAdmin && (
                  <button
                    className={`btn btn-sm${p.disabledAt ? "" : " btn-danger"}`}
                    onClick={() => setAsking({ who: p, what: p.disabledAt ? "enable" : "disable" })}
                  >
                    {p.disabledAt ? "Switch on" : "Switch off"}
                  </button>
                )}
              </div>
            </div>
          ))}
        </div>
      )}
      {d && d.total > d.pageSize && (
        <Pagination currentPage={d.page} totalItems={d.total} pageSize={d.pageSize} onPageChange={setPage} itemLabel="person" itemLabelPlural="people" />
      )}
      {asking && (
        <Dialog
          kicker={asking.who.email}
          title={ASK[asking.what].title(asking.who.name)}
          send={ASK[asking.what].send}
          danger={asking.what === "disable"}
          busy={change.isPending}
          error={change.error?.message}
          onClose={() => {
            setAsking(null);
            change.reset();
          }}
          onSend={() =>
            change.mutate(
              { method: "POST", path: `/people/${asking.who.id}/${asking.what}` },
              {
                onSuccess: () => {
                  setSaid(ASK[asking.what].told(asking.who.name));
                  setAsking(null);
                },
              },
            )
          }
        >
          <p className="help">{ASK[asking.what].note}</p>
        </Dialog>
      )}
    </div>
  );
}
