import type { McpEffect, McpServer, McpTool } from "@/api/client";
import { formatDateTime } from "@/lib/time";

/** What the Connections page works out about an MCP server's tools and a person's sign-in to it. */

export const EFFECTS: { value: McpEffect; label: string; note: string }[] = [
  { value: "read", label: "Only reads", note: "Low risk. Agents may use it on their own." },
  { value: "write", label: "Changes something", note: "Medium risk. A person approves every use." },
  { value: "destructive", label: "Can destroy or overwrite something", note: "High risk. A person approves every use." },
];
export const effectLabel = (e: McpEffect) => EFFECTS.find((x) => x.value === e)!.label;

export const STATUS_LABEL: Record<McpTool["status"], string> = {
  new: "Not approved",
  approved: "Approved",
  blocked: "Blocked",
  changed: "Changed",
};

/** What came of a sign-in, from the address its service sent the person back to. */
export const SIGN_IN_RESULT: Record<string, { ok: boolean; text: string }> = {
  done: { ok: true, text: "You are signed in." },
  lost: { ok: false, text: "That sign-in is no longer valid. Start it again from the connection." },
  refused: { ok: false, text: "The sign-in was not completed. Start it again from the connection." },
  other: { ok: false, text: "The answer did not come from the service you were sent to, so it was not used." },
};

export function signInState(s: McpServer["signIn"], tz: string): { ok: boolean; title: string; note: string } {
  if (!s) return { ok: false, title: "Not signed in", note: "Agents you start cannot use this server until you sign in." };
  if (s.ended) return { ok: false, title: "Your sign-in has ended", note: "Sign in again to go on using this server." };
  if (s.wanted_scope)
    return { ok: true, title: "Signed in, with too little permission", note: `An agent needed more: ${s.wanted_scope}. Sign in again to allow it.` };
  const until = s.expires_at && !s.renews ? `Until ${formatDateTime(s.expires_at, tz)}` : "Renewed by itself";
  return { ok: true, title: "Signed in", note: s.scope ? `${until} · may use: ${s.scope}` : until };
}

/** A tool's inputs, from the description the server gives of them. */
export function inputsOf(schema: Record<string, any>): { name: string; required: boolean; note: string }[] {
  const props = schema?.properties;
  if (!props || typeof props !== "object") return [];
  const required = Array.isArray(schema.required) ? schema.required : [];
  return Object.entries(props as Record<string, any>).map(([name, p]) => ({
    name,
    required: required.includes(name),
    note: typeof p?.description === "string" ? p.description : "",
  }));
}

/** Kinds of connection whose tools an admin approves one by one (app/domain/mcp.py). */
export const hasTools = (kind: string) => kind === "mcp" || kind === "a2a";

const json = (v: unknown) => JSON.stringify(v ?? {}, null, 2);

/** What is different from what was approved. */
export function changesOf(t: McpTool): { what: string; was: string; now: string }[] {
  const p = t.previous;
  if (!p) return [];
  return [
    { what: "Its name", was: p.title, now: t.title },
    { what: "What it says it does", was: p.description, now: t.description },
    { what: "What it is given", was: json(p.input_schema), now: json(t.schema) },
    { what: "What it says about its risk", was: json(p.annotations), now: json(t.annotations) },
  ].filter((c) => c.was !== c.now);
}
