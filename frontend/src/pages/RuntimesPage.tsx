import { useState } from "react";
import { Link } from "react-router-dom";
import { useAgentRuntimes, useMoveAgents, type AgentRuntime, type MoveResult, type RuntimeId } from "@/api/runtimes";
import { useCurrentUser } from "@/app/RequireAuth";
import { Notice, Problem, Skeleton } from "@/components/bits";
import { Time } from "@/components/Time";

/**
 * Agent runtime: which runtime each agent runs on, moving them to ADK, and moving them back to
 * Classic. Moving publishes the live version again with only its runtime changed.
 */

const NAME: Record<RuntimeId, string> = { classic: "Classic", adk: "ADK" };
const count = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

function said(results: MoveResult[], to: RuntimeId) {
  const moved = results.filter((r) => r.moved);
  if (!moved.length) return "";
  const which = moved.length === 1 ? `${moved[0]!.name || "The agent"} is` : `${moved.length} agents are`;
  return `${which} now on ${NAME[to]}.${to === "adk" ? " You can move back at any time." : ""}`;
}

function Tested({ a }: { a: AgentRuntime }) {
  if (!a.version) return <>Not published</>;
  const evals = `/agents/${a.id}?tab=evals`;
  if (!a.tested) return <Link to={evals}>{a.runtime === "adk" ? "No test of this version" : "Not tested on ADK yet"}</Link>;
  const all = a.tested.passed === a.tested.cases;
  return (
    <Link to={evals}>
      <span className={`rt-state${all ? "" : " bad"}`}>
        {all ? `Passed ${count(a.tested.cases, "case")}` : `${a.tested.cases - a.tested.passed} of ${count(a.tested.cases, "case")} failed`}
      </span>{" "}
      <Time at={a.tested.ended_at} as="ago" />
    </Link>
  );
}

export function RuntimesPage() {
  const me = useCurrentUser();
  const page = useAgentRuntimes(me.can_publish);
  const move = useMoveAgents();
  const [shown, setShown] = useState<RuntimeId | null>(null);
  const [chosen, setChosen] = useState<Set<string>>(new Set());
  const [results, setResults] = useState<{ to: RuntimeId; all: MoveResult[] } | null>(null);
  const p = page.data;

  // Classic first while there is something to move; with nothing on it, what is on ADK.
  const on = shown ?? (p && !p.agents.some((a) => a.runtime === "classic") && p.agents.length ? "adk" : "classic");
  const to: RuntimeId = on === "adk" ? "classic" : "adk";
  const rows = p?.agents.filter((a) => a.runtime === on) ?? [];
  const offered = to === "classic" || !!p?.adkEnabled;
  const movable = offered ? rows.filter((a) => !a.problems.length) : [];
  const picked = movable.filter((a) => chosen.has(a.id));
  const kept = results?.all.filter((r) => r.problems.length) ?? [];

  const pick = (ids: string[], add: boolean) =>
    setChosen((was) => {
      const next = new Set(was);
      for (const id of ids) if (add) next.add(id); else next.delete(id);
      return next;
    });
  const show = (r: RuntimeId) => {
    setShown(r);
    setChosen(new Set());
  };
  const go = () => {
    setResults(null);
    // The server takes 100 at a time; the rest stay ticked for the next press.
    const agents = picked.slice(0, 100).map((a) => a.id);
    move.mutate(
      { agents, to },
      {
        onSuccess: (d) => {
          setShown(on);
          setResults({ to, all: d.results });
          pick(agents, false);
        },
      },
    );
  };

  return (
    <div className="page mb">
      <header className="page-head">
        <div>
          <div className="eyebrow">Workspace</div>
          <h1>Agent runtime</h1>
          <p className="sub" style={{ maxWidth: 780 }}>
            Which engine runs each agent: Google&apos;s Agent Development Kit (ADK), or the platform&apos;s own (Classic).
          </p>
        </div>
      </header>

      {!me.can_publish ? (
        <div className="mb-empty-invites">Only the workspace owner and admins can see or change where agents run.</div>
      ) : (
        <>
          {results && said(results.all, results.to) && <Notice onClose={() => setResults(null)}>{said(results.all, results.to)}</Notice>}
          <Problem>{move.error?.message || (page.isError && !p && "The agents could not be loaded.")}</Problem>
          {kept.length > 0 && (
            <div className="error" role="alert" style={{ margin: "10px 0" }}>
              {count(kept.length, "agent")} stayed where {kept.length === 1 ? "it was" : "they were"}:
              <ul style={{ margin: "6px 0 0", paddingLeft: 18 }}>
                {kept.map((r) => (
                  <li key={r.id}>
                    <b>{r.name || "An agent"}</b>: {r.problems.join(" ")}
                  </li>
                ))}
              </ul>
            </div>
          )}
          {!p && !page.isError && <Skeleton />}
          {p && (
            <div className="sec-cards rt-cards">
              <section className="mb-card" aria-labelledby="rt-how">
                <h2 id="rt-how">{p.adkEnabled ? `New agents start on ${NAME[p.newAgents]}` : "ADK is switched off here"}</h2>
                <p className="mb-small" style={{ margin: 0 }}>
                  {p.adkEnabled
                    ? "Moving an agent publishes its live version again with only the runtime changed. Its instructions, connections, actions, approvals, skills and schedule stay the same, and runs under way finish where they started."
                    : "Every agent runs on Classic for now, including those set to ADK. They go back to ADK when it is switched on."}
                </p>
              </section>

              <section className="mb-card" aria-labelledby="rt-agents">
                <h2 id="rt-agents">Agents</h2>
                <div className="rt-bar">
                  <div className="seg" role="group" aria-label="Show agents on">
                    {(["classic", "adk"] as const).map((r) => (
                      <button key={r} type="button" aria-pressed={on === r} className={`seg-opt ${on === r ? "on" : ""}`} onClick={() => show(r)}>
                        On {NAME[r]} ({p.agents.filter((a) => a.runtime === r).length})
                      </button>
                    ))}
                  </div>
                  {offered && rows.length > 0 && (
                    <button type="button" className="btn btn-primary btn-sm" disabled={!picked.length || move.isPending} onClick={go}>
                      {move.isPending ? "Moving…" : `Move ${picked.length ? count(picked.length, "agent") : "agents"} ${to === "adk" ? "to ADK" : "back to Classic"}`}
                    </button>
                  )}
                </div>
                {rows.length === 0 ? (
                  <p className="mb-small">No agents run on {NAME[on]}.</p>
                ) : (
                  <div className="rt-scroll">
                    <table className="rt-grid">
                      <thead>
                        <tr>
                          <th>
                            {offered && (
                              <input
                                type="checkbox"
                                aria-label="Choose every agent that can move"
                                disabled={!movable.length || move.isPending}
                                checked={movable.length > 0 && picked.length === movable.length}
                                onChange={(e) => pick(movable.map((a) => a.id), e.target.checked)}
                              />
                            )}
                          </th>
                          <th scope="col">Agent</th>
                          <th scope="col">Test on ADK</th>
                          <th scope="col">Runs of this version</th>
                        </tr>
                      </thead>
                      <tbody>
                        {rows.map((a) => (
                          <tr key={a.id}>
                            <td>
                              {offered && (
                                <input
                                  type="checkbox"
                                  aria-label={`Choose ${a.name}`}
                                  disabled={!!a.problems.length || move.isPending}
                                  checked={chosen.has(a.id) && !a.problems.length}
                                  onChange={(e) => pick([a.id], e.target.checked)}
                                />
                              )}
                            </td>
                            <th scope="row">
                              <Link to={`/agents/${a.id}`}>{a.name}</Link>
                              <span>
                                {a.version ? `Version ${a.version}` : "Draft"}
                                {a.team && " · leads a team"}
                                {a.version && a.draftRuntime !== a.runtime ? ` · its draft is set to ${NAME[a.draftRuntime]}` : ""}
                              </span>
                              {a.problems.length > 0 && <span className="rt-why">Stays on {NAME[a.runtime]}: {a.problems.join(" ")}</span>}
                            </th>
                            <td><Tested a={a} /></td>
                            <td>
                              {a.runs.total ? count(a.runs.total, "run") : "None yet"}
                              {a.runs.failed > 0 && <span className="rt-state bad"> · {a.runs.failed} failed</span>}
                              {a.runs.waiting > 0 && ` · ${a.runs.waiting} waiting`}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </section>
            </div>
          )}
        </>
      )}
    </div>
  );
}
