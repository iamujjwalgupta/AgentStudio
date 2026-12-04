import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { api, ApiError } from "@/api/client";
import AgentChat, { type Input } from "@/components/chat/AgentChat";
import { acceptedExtensions, type SpecInput } from "@/lib/builder/types";

type ChatPageData = {
  agent: { id: string; name: string; purpose: string; published: boolean; retired: boolean };
  inputs: SpecInput[];
};

/**
 * Talking to an agent. A port of src/app/(app)/agents/[id]/chat/page.tsx; what it read
 * on the server now comes from GET /api/agents/{id}/chat, and the conversations
 * themselves from /api/chats.
 */
export function ChatPage() {
  const { id = "" } = useParams();
  const [params] = useSearchParams();
  // The conversation to open first; the chat keeps the address in step from then on.
  const [initialChatId] = useState(() => params.get("c"));
  const q = useQuery({
    queryKey: ["agents", id, "chat"],
    queryFn: () => api<ChatPageData>(`/agents/${encodeURIComponent(id)}/chat`),
    retry: (n, e) => !(e instanceof ApiError && e.status === 404) && n < 2,
    refetchOnWindowFocus: false,
  });
  if (q.isError) {
    const missing = q.error instanceof ApiError && q.error.status === 404;
    return (
      <div className="page">
        <div className="empty">
          <h3>{missing ? "Agent not found" : "The conversation could not be opened"}</h3>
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
        <p className="dim">Opening the conversation…</p>
      </div>
    );
  }
  const inputs: Input[] = q.data.inputs.map((i) => ({ ...i, exts: acceptedExtensions(i) }));
  return <AgentChat key={id} agent={q.data.agent} inputs={inputs} initialChatId={initialChatId} />;
}
