import type { Connection, ConnectionType, LastTest } from "@/api/client";

/**
 * What the Connections page works out about a connection, as the Next.js page does.
 * The kinds themselves come from the API (GET /api/connections/types), which checks
 * the same rules when saving.
 */

export type Health = "ready" | "attention" | "failing";
export const HEALTH_LABEL: Record<Health, string> = { ready: "Ready", attention: "Needs attention", failing: "Last test failed" };

/** Whether a setting is asked for, given the others. */
export const asked = (f: { when?: Record<string, string[]> }, config: Record<string, unknown>) =>
  Object.entries(f.when ?? {}).every(([k, values]) => values.includes(String(config?.[k] ?? "")));

/** What is still missing for a connection of this kind, or "" when it is complete. */
export function missingFor(t: ConnectionType | undefined, config: Record<string, unknown>, hasSecret: boolean): string {
  if (!t) return "";
  const field = t.fields.find((f) => !f.optional && f.kind !== "checkbox" && !String(config?.[f.key] ?? "").trim());
  if (field) return `Fill in ${field.label.toLowerCase()}.`;
  if ((t.kind === "mcp" || t.kind === "a2a") && config?.auth === "token" && !hasSecret) return "Paste the access token agents use.";
  if (!t.secret.optional && !hasSecret) return `Paste the ${t.secret.label.toLowerCase()}.`;
  return "";
}

/** Where a connection points, in a few words, from what it stores. */
export function whereOf(c: Connection): string {
  const k = c.config || {};
  return (
    k.baseUrl || k.url || k.endpoint || k.host || (k.bucket ? `${k.bucket}${k.region ? ` · ${k.region}` : ""}` : "") || k.channel || k.repo || k.email || k.model || ""
  );
}

/** Why a connection will not work as it stands, or "". */
export function problemOf(c: Connection, t: ConnectionType | undefined): string {
  if (!t) return "No agent action can use this kind of connection.";
  // Made with the old one-click sign-in, which only ever stored a stand-in token.
  if (c.config?.authMode === "oauth" || c.config?.oauth)
    return `Set up with a sign-in that stored no real credential. Paste the ${t.secret.label.toLowerCase()}.`;
  return missingFor(t, c.config || {}, c.has_secret);
}

export function healthOf(c: Connection, t: ConnectionType | undefined): Health {
  if (problemOf(c, t)) return "attention";
  const last = c.config?.lastTest as LastTest | undefined;
  return last && !last.ok ? "failing" : "ready";
}

export function ago(iso?: string): string {
  if (!iso) return "";
  const s = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 1000));
  if (s < 60) return "just now";
  const m = Math.round(s / 60);
  if (m < 60) return `${m} min ago`;
  const h = Math.round(m / 60);
  if (h < 48) return `${h} h ago`;
  return `${Math.round(h / 24)} days ago`;
}
