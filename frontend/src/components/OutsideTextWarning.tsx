import { AlertIcon } from "@/components/icons";

/** What a step brought in that tries to give the agent instructions, in words (app/security/untrusted.py). */
export type OutsideWarning = { title: string; flags: string[] };

/** Shown to whoever decides what the run does next: the action may be that text's idea, not the agent's. */
export function OutsideTextWarning({ warnings }: { warnings?: OutsideWarning[] | null }) {
  if (!warnings?.length) return null;
  return (
    <div className="apv-warn" role="alert">
      <AlertIcon size={14} />
      <span>
        Before asking for this, the agent read text that tries to give it instructions:{" "}
        {warnings.map((w) => `“${w.title}” ${w.flags.join(", ")}`).join("; ")}. Check that this action follows the
        agent's procedure and not that text.
      </span>
    </div>
  );
}
