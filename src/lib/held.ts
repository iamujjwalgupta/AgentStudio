/**
 * Which calls a run's model has already been given an answer to: in its conversation,
 * and in the answers held while it waited for a person (`partial`).
 *
 * resumeAfterApprovals reads every approval of the run. An approval already answered
 * (this turn's, or an earlier turn's, carried out or rejected when that turn resumed)
 * must never be carried out or answered again: without this, resuming a run's second
 * held turn carried out the first turn's approved actions a second time.
 */
export function answeredCalls(state: { messages?: unknown[]; partial?: unknown[] } | null | undefined): Set<unknown> {
  const answered = new Set<unknown>();
  for (const r of state?.partial ?? []) {
    if (r && typeof r === "object") answered.add((r as { tool_use_id?: unknown }).tool_use_id);
  }
  for (const m of state?.messages ?? []) {
    const msg = m as { role?: unknown; content?: unknown } | null;
    if (!msg || msg.role !== "user" || !Array.isArray(msg.content)) continue;
    for (const b of msg.content as { type?: unknown; tool_use_id?: unknown }[]) {
      if (b && b.type === "tool_result") answered.add(b.tool_use_id);
    }
  }
  return answered;
}
