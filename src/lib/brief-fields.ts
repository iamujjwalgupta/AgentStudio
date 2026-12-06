import type { Archetype } from "./types";

/**
 * The six classification fields of an agent's Brief, whose choices each
 * workspace's admins keep under Admin > Config (table brief_options).
 * Safe to import in the browser; the queries are in brief-options.ts.
 */
export type BriefFieldId = "persona" | "archetype" | "value_chain" | "industry" | "function" | "sub_function";

export const BRIEF_FIELDS: {
  id: BriefFieldId;
  label: string;
  plural: string;
  /** The spec.profile key the chosen value(s) are kept under. */
  key: keyof AgentProfile;
  /** More than one value may be chosen. */
  multi: boolean;
  blurb: string;
}[] = [
  { id: "persona", label: "Personas", plural: "personas", key: "personas", multi: true, blurb: "Who uses the agent's work" },
  { id: "archetype", label: "Archetype", plural: "archetypes", key: "archetype", multi: false, blurb: "The kind of AI work it does; each runs as one of the four behaviours" },
  { id: "value_chain", label: "Value Chain", plural: "value chains", key: "valueChains", multi: true, blurb: "End-to-end cycles such as P2P or O2C" },
  { id: "industry", label: "Industry", plural: "industries", key: "industries", multi: true, blurb: "The sector the use case belongs to" },
  { id: "function", label: "Function", plural: "functions", key: "functions", multi: true, blurb: "The main business function" },
  { id: "sub_function", label: "Sub-Function", plural: "sub-functions", key: "subFunctions", multi: true, blurb: "The team or area within the function" },
];

/** What the Brief step records about an agent's use case. */
export type AgentProfile = {
  personas: string[];
  /** A business archetype from the list, e.g. "Pattern Identifiers"; "" when not chosen. */
  archetype: string;
  valueChains: string[];
  industries: string[];
  functions: string[];
  subFunctions: string[];
  /** Where in the finance Value Stream the agent works: box keys such as "p2p:5.9.2" (lib/finance/stream). */
  streamBoxes?: string[];
};

/**
 * A profile as received from a form, tidied: only lists of short strings, no
 * repeats, at most 40 values a field, and Value Stream keys in their "p2p:5.9.2" form.
 */
export function cleanProfile(raw: unknown): AgentProfile {
  const r = (raw && typeof raw === "object" ? raw : {}) as Record<string, unknown>;
  const list = (v: unknown, ok: (s: string) => boolean = () => true) => {
    const out: string[] = [];
    for (const x of Array.isArray(v) ? v : []) {
      const s = String(x ?? "").trim().replace(/\s+/g, " ").slice(0, 200);
      if (s && ok(s) && !out.some((o) => sameValue(o, s))) out.push(s);
      if (out.length >= 40) break;
    }
    return out;
  };
  return {
    personas: list(r.personas),
    archetype: String(r.archetype ?? "").trim().slice(0, 200),
    valueChains: list(r.valueChains).map((v) => v.toUpperCase()),
    industries: list(r.industries),
    functions: list(r.functions),
    subFunctions: list(r.subFunctions),
    streamBoxes: list(r.streamBoxes, (s) => /^[a-z0-9]{2,12}:\d+(\.\d+)*$/.test(s)),
  };
}

export const emptyProfile = (): AgentProfile => ({
  personas: [], archetype: "", valueChains: [], industries: [], functions: [], subFunctions: [], streamBoxes: [],
});

export type BriefOption = {
  id: string;
  /** What is stored on the agent. */
  value: string;
  behaviour: Archetype | null;
  agents?: number;
  /** Shown instead of the value when the stored value is a code. */
  label?: string;
};
export type BriefOptions = Record<BriefFieldId, BriefOption[]>;

export const emptyOptions = (): BriefOptions => ({
  persona: [], archetype: [], value_chain: [], industry: [], function: [], sub_function: [],
});

/** Collapses case and spacing so "Invoice processing" and "Invoice  Processing" are one value. */
/**
 * The Function the Agents, Apps and Platforms pages open filtered to, when the
 * workspace uses it. People can clear it like any other filter.
 */
export const DEFAULT_FUNCTION = "Finance & Accounting";

export const sameValue = (a: string, b: string) =>
  a.trim().replace(/\s+/g, " ").toLowerCase() === b.trim().replace(/\s+/g, " ").toLowerCase();

/**
 * The domain text the Agents list filters on ("Industry · CODE (Sub-Function)"),
 * from the first value of each field, so existing filters keep working.
 */
export function domainFromProfile(p: Partial<AgentProfile> | undefined): string {
  const ind = p?.industries?.[0]?.trim() ?? "";
  const code = (p?.valueChains?.[0] ?? "").trim().toUpperCase();
  const sub = p?.subFunctions?.[0]?.trim() ?? "";
  if (!code) return ind;
  return `${ind ? `${ind} · ` : "· "}${code}${sub ? ` (${sub})` : ""}`;
}
