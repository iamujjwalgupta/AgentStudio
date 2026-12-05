import { NextResponse } from "next/server";
import { one } from "@/lib/db";
import { requireUser, type SessionUser } from "@/lib/auth";
import { audit } from "@/lib/ai";
import { briefOptions, cleanOptionValue } from "@/lib/brief-options";
import { BRIEF_FIELDS, type BriefFieldId } from "@/lib/brief-fields";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const isAdmin = (u: SessionUser) => u.isOwner || u.role === "admin";
const ADMINS_ONLY = "Only workspace admins can change these lists.";
const BEHAVIOURS = ["analyst", "author", "operator", "sentinel"];

/** The workspace's Brief field choices. Everyone building agents reads them; admins also see usage. */
export async function GET() {
  const u = await requireUser();
  return NextResponse.json({ options: await briefOptions(u.orgId, isAdmin(u)), canEdit: isAdmin(u) });
}

/** Add a value: { field, value, behaviour? }. behaviour is required for an archetype. */
export async function POST(req: Request) {
  const u = await requireUser();
  if (!isAdmin(u)) return NextResponse.json({ error: ADMINS_ONLY }, { status: 403 });
  const body = await req.json().catch(() => ({}));
  const field = BRIEF_FIELDS.find((f) => f.id === body.field)?.id as BriefFieldId | undefined;
  if (!field) return NextResponse.json({ error: "Unknown field." }, { status: 400 });
  const cleaned = cleanOptionValue(field, body.value);
  if ("error" in cleaned) return NextResponse.json({ error: cleaned.error }, { status: 400 });
  const value = cleaned.value;
  let behaviour: string | null = null;
  if (field === "archetype") {
    behaviour = BEHAVIOURS.includes(body.behaviour) ? body.behaviour : null;
    if (!behaviour) return NextResponse.json({ error: "Choose how agents with this archetype run." }, { status: 400 });
  }
  const row = await one<any>(
    `insert into brief_options (org_id, field, value, behaviour, created_by) values ($1, $2, $3, $4, $5)
     on conflict do nothing returning id, value, behaviour`,
    [u.orgId, field, value, behaviour, u.id],
  );
  if (!row) return NextResponse.json({ error: `“${value}” is already in the list.` }, { status: 409 });
  await audit(u.orgId, u, "Added Brief field value", "brief_option", row.id, { field, value, ...(behaviour ? { behaviour } : {}) });
  return NextResponse.json({ option: { id: row.id, value: row.value, behaviour: row.behaviour, agents: 0 } });
}
