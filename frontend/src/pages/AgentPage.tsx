import { useQuery } from "@tanstack/react-query";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { api, ApiError } from "@/api/client";
import Builder from "@/components/builder/Builder";

const STEP_NAMES = ["brief", "instructions", "data", "actions", "schedule", "review"];

/**
 * An agent's page: the builder, with its Overview, Build, Runs and Versions tabs. A port
 * of the Next.js agent page (src/app/(app)/agents/[id]/page.tsx); what it read on the
 * server now comes from GET /api/agents/{id}/page.
 */
export function AgentPage() {
  const { id = "" } = useParams();
  const [params] = useSearchParams();
  const q = useQuery({
    queryKey: ["agents", id, "page"],
    queryFn: () => api<any>(`/agents/${encodeURIComponent(id)}/page`),
    retry: (n, e) => !(e instanceof ApiError && e.status === 404) && n < 2,
    // The builder holds the draft being edited; it is not read again behind the person's back.
    refetchOnWindowFocus: false,
  });
  if (q.isError) {
    const missing = q.error instanceof ApiError && q.error.status === 404;
    return (
      <div className="page">
        <div className="empty">
          <h3>{missing ? "Agent not found" : "The agent could not be opened"}</h3>
          <p>{missing ? "It may belong to another workspace, or the link may be wrong." : (q.error as Error).message}</p>
          <Link className="btn mt-s" to="/agents">
            Back to Agents
          </Link>
        </div>
      </div>
    );
  }
  if (!q.data) {
    return (
      <div className="page" aria-busy="true">
        <p className="dim">Opening the agent…</p>
      </div>
    );
  }
  const step = STEP_NAMES.indexOf(params.get("step") ?? "");
  return (
    <Builder
      // A different agent starts the builder afresh; reading this one again keeps the edits.
      key={id}
      {...q.data}
      initialTab={params.get("tab") ?? undefined}
      initialStep={step >= 0 ? step : undefined}
      onRefresh={() => void q.refetch()}
    />
  );
}
