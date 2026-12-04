import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "@/api/client";
import NewAgentStart, { type BuilderContext, type Template } from "@/components/builder/NewAgentStart";
import type { AgentSpec } from "@/lib/builder/types";

type StartData = {
  templates: Template[];
  defaultKey: Pick<AgentSpec, "provider" | "providerConnectionId"> | null;
  ctx: BuilderContext;
};

/**
 * Where "New agent" leads: a brief, then the builder, with nothing saved until the
 * person chooses to. A port of src/app/(app)/agents/new/page.tsx; what it read on the
 * server now comes from GET /api/agents/start.
 */
export function NewAgentPage() {
  const q = useQuery({
    queryKey: ["agents", "start"],
    queryFn: () => api<StartData>("/agents/start"),
    // What the person is typing lives in this page; it is not reset behind their back.
    refetchOnWindowFocus: false,
    staleTime: Infinity,
  });
  if (q.isError) {
    return (
      <div className="page">
        <div className="empty">
          <h3>The new agent page could not be opened</h3>
          <p>{(q.error as Error).message}</p>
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
        <p className="dim">Loading…</p>
      </div>
    );
  }
  return <NewAgentStart templates={q.data.templates} ctx={q.data.ctx} defaultKey={q.data.defaultKey} />;
}
