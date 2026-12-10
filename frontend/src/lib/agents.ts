/** Labels shared by the Agents list and the quick look, as in the Next.js app. */

export const cap = (s: string) => (s ? s[0]!.toUpperCase() + s.slice(1) : s);


export const statusOf = (a: { status: string; published_ver: number | null }) =>
  a.status === "retired"
    ? { cls: "grey", label: "Retired" }
    : a.status === "published"
      ? { cls: "green", label: `v${a.published_ver} live` }
      : { cls: "grey", label: "Draft" };

export const RUN_STATE: Record<string, { label: string; cls: string }> = {
  completed: { label: "Succeeded", cls: "ok" },
  failed: { label: "Failed", cls: "bad" },
  rejected: { label: "Finished without a rejected action", cls: "bad" },
  running: { label: "Running", cls: "live" },
  awaiting_approval: { label: "Waiting for approval", cls: "wait" },
  awaiting_outcome_check: { label: "Waiting for a check", cls: "wait" },
  cancelled: { label: "Cancelled", cls: "bad" },
};
