import { useQuery } from "@tanstack/react-query";
import { Link, useParams } from "react-router-dom";
import { api, ApiError } from "@/api/client";
import { DeliverableView } from "@/components/deliverable/DeliverableView";
import { legacy } from "@/lib/agents";
import type { Deliverable } from "@/lib/deliverable";

type Stored = { id: string; spec: Deliverable; created_at: string; run_id: string | null; agent_id: string | null; agent_name: string | null };

/**
 * An agent's presented result, full screen: a port of the Next.js app's
 * deliverables/[id] page. The backend sends the result already tidied. The run it came
 * from opens in the current app, where the run page still lives.
 */
export function DeliverablePage() {
  const { id = "" } = useParams();
  const q = useQuery({
    queryKey: ["deliverables", id],
    queryFn: () => api<Stored>(`/deliverables/${encodeURIComponent(id)}`),
    retry: (n, e) => !(e instanceof ApiError && e.status === 404) && n < 2,
  });
  if (q.isError) {
    const missing = q.error instanceof ApiError && q.error.status === 404;
    return (
      <div className="page">
        <div className="empty">
          <h3>{missing ? "Result not found" : "The result could not be opened"}</h3>
          <p>{missing ? "It may belong to another workspace, or the link may be wrong." : (q.error as Error).message}</p>
          <Link className="btn mt-s" to="/runs">Back to Runs</Link>
        </div>
      </div>
    );
  }
  if (!q.data) {
    return (
      <div className="page" style={{ maxWidth: 1240 }} aria-busy="true">
        <p className="dim">Opening the result…</p>
      </div>
    );
  }
  const row = q.data;
  return (
    <div className="page" style={{ maxWidth: 1240 }}>
      <div style={{ display: "flex", gap: 14, alignItems: "center", marginBottom: 14, fontSize: 13 }}>
        {row.run_id && <a href={legacy(`/runs/${row.run_id}`)}>← Back to the run</a>}
        {row.agent_name && <span style={{ color: "var(--muted)" }}>{row.agent_name}</span>}
      </div>
      <DeliverableView d={row.spec} id={row.id} />
    </div>
  );
}
