import { NextResponse } from "next/server";
import { one } from "@/lib/db";
import { requireUser, type SessionUser } from "@/lib/auth";
import { audit } from "@/lib/ai";
import { renameBriefOption } from "@/lib/brief-options";

export const runtime = "nodejs";

const isAdmin = (u: SessionUser) => u.isOwner || u.role === "admin";
const ADMINS_ONLY = "Only workspace admins can change these lists.";
const BEHAVIOURS = ["analyst", "author", "operator", "sentinel"];

/**
 * Edit a value: { value } renames it, here and on every agent that uses it;
 * { behaviour } changes how agents with an archetype run.
 */
export async function PATCH(req: Request, { params }: { params: Promise<{ id: string }> }) {
  const u = await requireUser();
  if (!isAdmin(u)) return NextResponse.json({ error: ADMINS_ONLY }, { status: 403 });
  const { id } = await params;
  const body = await req.json().catch(() => ({}));

  if (body.value !== undefined) {
    const r = await renameBriefOption(u.orgId, id, body.value);
    if (!r.ok) return NextResponse.json({ error: r.error }, { status: r.status });
    if (r.from !== r.to) {
      await audit(u.orgId, u, "Renamed Brief field value", "brief_option", id, { field: r.field, from: r.from, to: r.to, agentsUpdated: r.agents });
    }
    return NextResponse.json({ value: r.to, agents: r.agents });
  }

  if (!BEHAVIOURS.includes(body.behaviour)) return NextResponse.json({ error: "Choose one of the four behaviours." }, { status: 400 });
  const row = await one<any>(
    `update brief_options set behaviour = $3 where id = $1 and org_id = $2 and field = 'archetype' returning value`,
    [id, u.orgId, body.behaviour],
  );
  if (!row) return NextResponse.json({ error: "Not found" }, { status: 404 });
  await audit(u.orgId, u, "Changed archetype behaviour", "brief_option", id, { value: row.value, behaviour: body.behaviour });
  return NextResponse.json({ ok: true });
}

/** Remove a value from the list. Agents that already use it keep it. */
export async function DELETE(_: Request, { params }: { params: Promise<{ id: string }> }) {
  const u = await requireUser();
  if (!isAdmin(u)) return NextResponse.json({ error: ADMINS_ONLY }, { status: 403 });
  const { id } = await params;
  const row = await one<any>(`delete from brief_options where id = $1 and org_id = $2 returning field, value`, [id, u.orgId]);
  if (!row) return NextResponse.json({ error: "Not found" }, { status: 404 });
  await audit(u.orgId, u, "Removed Brief field value", "brief_option", id, { field: row.field, value: row.value });
  return NextResponse.json({ ok: true });
}
