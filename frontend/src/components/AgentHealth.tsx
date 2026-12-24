import { useState } from "react";
import { useAgentHealth } from "@/api/operations";
import { Problem, Skeleton } from "./bits";
import { AttentionList, DailyRuns, Period, Reasons, Tiles } from "./health";

/** An agent's Health tab: the Operations page's figures, for this agent alone. */
export function AgentHealth({ agentId }: { agentId: string }) {
  const [days, setDays] = useState(30);
  const { data, error } = useAgentHealth(agentId, days);
  if (!data) return error ? <Problem>{error.message || "This could not be loaded."}</Problem> : <Skeleton />;
  return (
    <div className="ux op-agent">
      <div className="op-agent-head">
        <span className="dim">Tests, dry runs and evaluations are left out.</span>
        <Period days={days} onChange={setDays} />
      </div>
      {data.attention.length > 0 && (
        <section className="ux-card" aria-label="Needs attention">
          <div className="ux-card-head">
            <h2>Needs attention</h2>
          </div>
          <AttentionList items={data.attention} oneAgent />
        </section>
      )}
      <Tiles now={data.now} before={data.before} />
      <DailyRuns days={data.daily} />
      <Reasons health={data} />
    </div>
  );
}
