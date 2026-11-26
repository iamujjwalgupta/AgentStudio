import type { Gate, Risk } from "./types";

/** The parts of a tool definition that decide whether it may run unattended. */
export type GatedTool = { risk: Risk; implicit?: boolean };

/**
 * Whether a tool call runs on its own or waits for a person, on every run.
 *
 * 1. The floor: a medium- or high-risk action always waits for approval,
 *    whatever the spec says. Publishing already refuses a spec that says
 *    otherwise, and the builder locks these to approval; this applies the same
 *    rule to drafts, "Run now", chat, imported agents, swarm workers and
 *    delegated runs, whose specs never went through publish.
 * 2. A low-risk tool the runtime grants (an implicit tool, or a reader added for
 *    a file input) runs on its own: it reaches nothing outside the workspace.
 * 3. Otherwise the spec decides, and a tool the spec did not grant waits.
 *
 * `tool` is undefined for a name that is not a known tool; the spec decides.
 */
export function effectiveGate(tool: GatedTool | undefined, specGate: Gate | undefined, runtimeGranted: boolean): Gate {
  if (tool && tool.risk !== "low") return "approval";
  if (tool?.implicit || runtimeGranted) return "auto";
  return specGate ?? "approval";
}

/** True when the floor, not the spec, is why this call waits: the spec said "auto". */
export function raisedByFloor(tool: GatedTool | undefined, specGate: Gate | undefined): boolean {
  return Boolean(tool && tool.risk !== "low" && specGate === "auto");
}
