import fs from "fs";
import path from "path";
import crypto from "crypto";
import { Readable, Transform } from "stream";
import { pipeline } from "stream/promises";
import { NextResponse } from "next/server";
import { one } from "@/lib/db";
import { requireUser } from "@/lib/auth";
import { audit } from "@/lib/ai";
import { getApp, publicMedia, updateApp } from "@/lib/apps";
import { STORAGE_ROOT } from "@/lib/storage";
import { MEDIA, looksLike, mediaTypeOf, parseMediaLink, sizeLabel, type MediaKind } from "@/lib/app-media";

/**
 * An app's demo video or presentation: the handlers behind
 * /api/apps/<id>/video and /api/apps/<id>/deck.
 *
 *   GET     serves an uploaded file (with ranges, so a video can be skipped through)
 *   PUT     uploads a file in pieces (see below)
 *   POST    { url } sets a link instead
 *   DELETE  removes it
 *
 * Any member of the workspace may change them, as they may change the app itself.
 * Uploaded files live under STORAGE_DIR (a Cloud Storage bucket when deployed).
 */

const COLUMN: Record<MediaKind, string> = { video: "video", deck: "deck" };
/**
 * Cloud Run refuses to send a response over 32 MB, so a video is sent in pieces of
 * at most this size; the browser's player asks for the next piece as it plays.
 */
const PIECE = 8 * 1024 * 1024;
const dirOf = (kind: MediaKind) => path.join(STORAGE_ROOT, kind === "video" ? "app-videos" : "app-decks");
type Ctx = { params: Promise<{ id: string }> };

async function stored(kind: MediaKind, orgId: string, id: string): Promise<any | null> {
  const row = await one<any>(`select ${COLUMN[kind]} as m from apps where id = $1 and org_id = $2`, [id, orgId]);
  return row?.m ?? null;
}

/** The file of a stored upload, only if it is inside its kind's folder. */
function fileOf(kind: MediaKind, m: any): string | null {
  if (m?.kind !== "file" || typeof m.file !== "string") return null;
  const dir = dirOf(kind);
  // Uploads saved on Windows stored "org\file.mp4"; a Linux server reads the backslash as part of the name.
  const full = path.resolve(dir, m.file.replace(/\\/g, "/"));
  return full.startsWith(dir + path.sep) ? full : null;
}

/** Deletes an upload's file; for an app being removed, or media being replaced. */
export async function removeMediaFile(kind: MediaKind, m: any) {
  const f = fileOf(kind, m);
  if (f) await fs.promises.unlink(f).catch(() => {});
}

/** A built-in app has no row until it is first changed; give it one so the media has somewhere to live. */
async function ensureRow(orgId: string, id: string) {
  const app = await getApp(orgId, id);
  if (!app) return null;
  const row = await one<any>(`select 1 from apps where id = $1 and org_id = $2`, [id, orgId]);
  if (!row) await updateApp(orgId, id, {});
  return app;
}

async function save(kind: MediaKind, orgId: string, id: string, m: any) {
  await one(`update apps set ${COLUMN[kind]} = $3, updated_at = now() where id = $1 and org_id = $2`, [id, orgId, m ? JSON.stringify(m) : null]);
}

export function mediaRoutes(kind: MediaKind) {
  const cfg = MEDIA[kind];
  const noun = cfg.noun;

  async function GET(req: Request, { params }: Ctx) {
    const u = await requireUser();
    const { id } = await params;
    const m = await stored(kind, u.orgId, id);
    const file = fileOf(kind, m);
    if (!file) return NextResponse.json({ error: `This app has no uploaded ${noun}.` }, { status: 404 });
    const stat = await fs.promises.stat(file).catch(() => null);
    if (!stat) return NextResponse.json({ error: `The ${noun} file is missing.` }, { status: 404 });

    const headers: Record<string, string> = {
      "Content-Type": cfg.types[m.type] ? m.type : "application/octet-stream",
      "Accept-Ranges": "bytes",
      "Cache-Control": "private, max-age=3600",
      "X-Content-Type-Options": "nosniff",
      "Content-Disposition": `inline; filename*=UTF-8''${encodeURIComponent(m.name || noun)}`,
    };
    const range = req.headers.get("range")?.match(/^bytes=(\d*)-(\d*)$/);
    if (range && (range[1] || range[2])) {
      let start = range[1] ? Number(range[1]) : stat.size - Number(range[2]);
      let end = range[1] && range[2] ? Number(range[2]) : stat.size - 1;
      start = Math.max(0, start);
      end = Math.min(end, stat.size - 1, start + PIECE - 1);
      if (start > end) return new Response(null, { status: 416, headers: { "Content-Range": `bytes */${stat.size}` } });
      const body = Readable.toWeb(fs.createReadStream(file, { start, end })) as ReadableStream;
      return new Response(body, {
        status: 206,
        headers: { ...headers, "Content-Range": `bytes ${start}-${end}/${stat.size}`, "Content-Length": String(end - start + 1) },
      });
    }
    // No Content-Length: the whole file streams in chunks, which Cloud Run lets past its 32 MB limit.
    const body = Readable.toWeb(fs.createReadStream(file)) as ReadableStream;
    return new Response(body, { status: 200, headers });
  }

  /**
   * Upload, in pieces: each request carries the next part of the file as its
   * body (Cloud Run refuses requests over 32 MB, so the browser sends 8 MB at a
   * time). Headers: X-Upload-Id (a UUID for the whole upload), X-Offset (bytes
   * already sent), X-File-Size (the whole file), X-File-Name. The file is
   * checked and kept when its last byte arrives.
   */
  async function PUT(req: Request, { params }: Ctx) {
    const u = await requireUser();
    const { id } = await params;
    const app = await ensureRow(u.orgId, id);
    if (!app) return NextResponse.json({ error: "Application not found." }, { status: 404 });

    const name = decodeURIComponent(req.headers.get("x-file-name") || noun).slice(0, 200);
    const type = mediaTypeOf(kind, name, (req.headers.get("content-type") || "").split(";")[0].trim());
    if (!type) {
      const hint = kind === "deck" && /\.(pptx?|ppsx?|key)$/i.test(name) ? " Save it as PDF first: in PowerPoint, File › Export › PDF." : "";
      return NextResponse.json({ error: `Upload a ${cfg.formats} file.${hint}` }, { status: 415 });
    }
    const uploadId = req.headers.get("x-upload-id") || "";
    if (!/^[0-9a-f-]{36}$/i.test(uploadId)) return NextResponse.json({ error: "The upload is missing its id." }, { status: 400 });
    const offset = Number(req.headers.get("x-offset") || 0);
    const total = Number(req.headers.get("x-file-size") || 0);
    if (!Number.isInteger(offset) || !Number.isInteger(total) || total <= 0 || offset < 0 || offset >= total) {
      return NextResponse.json({ error: "The upload's size is missing." }, { status: 400 });
    }
    if (total > cfg.max) return NextResponse.json({ error: `The ${noun} is over ${sizeLabel(cfg.max)}.` }, { status: 413 });
    if (!req.body) return NextResponse.json({ error: "No file was sent." }, { status: 400 });

    const dir = path.join(dirOf(kind), u.orgId);
    await fs.promises.mkdir(dir, { recursive: true });
    const safeId = id.replace(/[^\w-]/g, "_");
    const part = path.join(dir, `${safeId}-${uploadId}.part`);

    if (offset === 0) {
      // A fresh upload: clear out parts of uploads abandoned more than a day ago.
      const old = Date.now() - 864e5;
      for (const f of await fs.promises.readdir(dir).catch(() => [] as string[])) {
        if (!f.endsWith(".part")) continue;
        const st = await fs.promises.stat(path.join(dir, f)).catch(() => null);
        if (st && st.mtimeMs < old) await fs.promises.unlink(path.join(dir, f)).catch(() => {});
      }
    } else {
      const have = await fs.promises.stat(part).catch(() => null);
      if (!have || have.size !== offset) {
        return NextResponse.json({ error: "Part of the upload went missing. Save again to start it over." }, { status: 409 });
      }
    }

    // Append this piece, never past the size the upload declared.
    let got = 0;
    const meter = new Transform({
      transform(chunk, _enc, done) {
        got += chunk.length;
        if (offset + got > total) return done(new Error("too-big"));
        done(null, chunk);
      },
    });
    try {
      await pipeline(Readable.fromWeb(req.body as any), meter, fs.createWriteStream(part, { flags: offset === 0 ? "w" : "a" }));
    } catch (e: any) {
      await fs.promises.unlink(part).catch(() => {});
      if (e?.message === "too-big") return NextResponse.json({ error: "The upload sent more than the file's size." }, { status: 413 });
      return NextResponse.json({ error: "The upload did not finish. Save again to retry." }, { status: 400 });
    }
    const received = offset + got;
    if (received < total) return NextResponse.json({ received });

    // The last piece: check it really is what it claims to be, then keep it.
    const head = Buffer.alloc(16);
    const fh = await fs.promises.open(part, "r");
    await fh.read(head, 0, 16, 0);
    await fh.close();
    if (!looksLike(kind, head)) {
      await fs.promises.unlink(part).catch(() => {});
      return NextResponse.json({ error: kind === "deck" ? "That file is not a PDF." : "That file is not a playable video." }, { status: 415 });
    }
    const rel = path.posix.join(u.orgId, `${safeId}-${crypto.randomUUID()}.${cfg.types[type]}`);
    await fs.promises.rename(part, path.join(dirOf(kind), rel));

    const before = await stored(kind, u.orgId, id);
    const m = { kind: "file", file: rel, name, type, size: total, added: new Date().toISOString() };
    await save(kind, u.orgId, id, m);
    await removeMediaFile(kind, before);
    await audit(u.orgId, { id: u.id, name: u.name }, `app.${kind}`, "app", id, { name: app.name, file: name, size: total });
    return NextResponse.json({ [kind]: publicMedia(m) });
  }

  async function POST(req: Request, { params }: Ctx) {
    const u = await requireUser();
    const { id } = await params;
    const app = await ensureRow(u.orgId, id);
    if (!app) return NextResponse.json({ error: "Application not found." }, { status: 404 });
    const { url } = await req.json().catch(() => ({}));
    const link = parseMediaLink(kind, String(url ?? ""));
    if ("error" in link) return NextResponse.json({ error: link.error }, { status: 400 });

    const before = await stored(kind, u.orgId, id);
    const m = { ...link, added: new Date().toISOString() };
    await save(kind, u.orgId, id, m);
    await removeMediaFile(kind, before);
    await audit(u.orgId, { id: u.id, name: u.name }, `app.${kind}`, "app", id, { name: app.name, link: link.url });
    return NextResponse.json({ [kind]: publicMedia(m) });
  }

  async function DELETE(_req: Request, { params }: Ctx) {
    const u = await requireUser();
    const { id } = await params;
    const before = await stored(kind, u.orgId, id);
    if (!before) return NextResponse.json({ ok: true });
    await save(kind, u.orgId, id, null);
    await removeMediaFile(kind, before);
    await audit(u.orgId, { id: u.id, name: u.name }, `app.${kind}.remove`, "app", id, {});
    return NextResponse.json({ ok: true });
  }

  return { GET, PUT, POST, DELETE };
}
