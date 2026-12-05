import { NextResponse } from "next/server";
import { requireUser } from "@/lib/auth";
import { audit } from "@/lib/ai";
import { one } from "@/lib/db";
import { removeMediaFile } from "@/lib/app-media-store";
import { getApp, updateApp, deleteApp } from "@/lib/apps";

export const runtime = "nodejs";

export async function GET(
  _req: Request,
  { params }: { params: Promise<{ id: string }> }
) {
  const u = await requireUser();
  const { id } = await params;
  const app = await getApp(u.orgId, id);
  if (!app) {
    return NextResponse.json({ error: "Application not found." }, { status: 404 });
  }
  return NextResponse.json({ app });
}

export async function PUT(
  req: Request,
  { params }: { params: Promise<{ id: string }> }
) {
  const u = await requireUser();
  const { id } = await params;

  const body = await req.json();
  const updated = await updateApp(u.orgId, id, body);
  if (!updated) {
    return NextResponse.json({ error: "Application not found or could not be updated." }, { status: 404 });
  }

  await audit(
    u.orgId,
    { id: u.id, name: u.name },
    "app.update",
    "app",
    id,
    { name: updated.name, url: updated.url, section: updated.section }
  );

  return NextResponse.json({ app: updated });
}

export async function DELETE(
  _req: Request,
  { params }: { params: Promise<{ id: string }> }
) {
  const u = await requireUser();
  const { id } = await params;

  const existing = await getApp(u.orgId, id);
  // Its uploaded demo video and presentation, if any, go with it.
  const stored = await one<any>(`select video, deck from apps where id = $1 and org_id = $2`, [id, u.orgId]).catch(() => null);
  const ok = await deleteApp(u.orgId, id);
  if (!ok) {
    return NextResponse.json({ error: "Application not found or could not be removed." }, { status: 404 });
  }
  await removeMediaFile("video", stored?.video);
  await removeMediaFile("deck", stored?.deck);

  await audit(
    u.orgId,
    { id: u.id, name: u.name },
    "app.delete",
    "app",
    id,
    { name: existing?.name }
  );

  return NextResponse.json({ ok: true });
}
