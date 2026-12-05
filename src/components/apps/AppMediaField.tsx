"use client";

import { MEDIA, PROVIDER_LABEL, mediaTypeOf, parseMediaLink, sizeLabel, type AppMedia, type MediaKind } from "@/lib/app-media";

/**
 * The add/edit dialog's Demo video and Presentation fields. The dialog holds a
 * MediaDraft per kind; nothing is sent until the app itself is saved, then
 * saveMedia applies the draft (upload, link or removal).
 */

export type MediaDraft = {
  /** What the app has now. */
  current: AppMedia | null;
  /** Replacing or removing the current one. */
  changing: boolean;
  remove: boolean;
  tab: "file" | "link";
  file: File | null;
  link: string;
  /** 0–1 while uploading. */
  progress: number | null;
};

export const draftFor = (current: AppMedia | null | undefined): MediaDraft => ({
  current: current ?? null,
  changing: false,
  remove: false,
  tab: current?.kind === "link" ? "link" : "file",
  file: null,
  link: "",
  progress: null,
});

/** What is wrong with the draft as it stands, or "" when it can be saved. */
export function draftProblem(kind: MediaKind, d: MediaDraft): string {
  const cfg = MEDIA[kind];
  if (d.tab === "file" && d.file) {
    if (!mediaTypeOf(kind, d.file.name, d.file.type)) {
      return kind === "deck" && /\.(pptx?|ppsx?|key)$/i.test(d.file.name)
        ? "Save the presentation as PDF first: in PowerPoint, File › Export › PDF. Or paste its PowerPoint for the web link."
        : `Choose a ${cfg.formats} file.`;
    }
    if (d.file.size > cfg.max) return `The ${cfg.noun} is ${sizeLabel(d.file.size)}; the limit is ${sizeLabel(cfg.max)}.`;
  }
  if (d.tab === "link" && d.link.trim()) {
    const p = parseMediaLink(kind, d.link);
    if ("error" in p) return p.error;
  }
  return "";
}

const CHUNK = 8 * 1024 * 1024;

/** Sends one piece of an upload, reporting its own progress. */
function sendPart(url: string, body: Blob, headers: Record<string, string>, onProgress: (sent: number) => void): Promise<any> {
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest();
    x.open("PUT", url);
    for (const [k, v] of Object.entries(headers)) x.setRequestHeader(k, v);
    x.upload.onprogress = (e) => onProgress(e.loaded);
    x.onload = () => {
      let j: any = {};
      try {
        j = JSON.parse(x.responseText);
      } catch {
        /* the error below says enough */
      }
      if (x.status >= 200 && x.status < 300) resolve(j);
      else reject(new Error(j.error || "The file could not be uploaded."));
    };
    x.onerror = () => reject(new Error("The upload was interrupted. Check the connection and save again."));
    x.send(body);
  });
}

/**
 * Applies a draft once the app exists: uploads in 8 MB pieces (the hosting
 * refuses larger requests), sets a link, or removes. Returns what the app has
 * afterwards.
 */
export async function saveMedia(kind: MediaKind, appId: string, d: MediaDraft, onProgress: (p: number) => void): Promise<AppMedia | null> {
  const url = `/api/apps/${encodeURIComponent(appId)}/${kind}`;
  if (d.tab === "file" && d.file) {
    const type = mediaTypeOf(kind, d.file.name, d.file.type)!;
    const uploadId = crypto.randomUUID();
    const f = d.file;
    onProgress(0);
    for (let offset = 0; offset < f.size; offset += CHUNK) {
      const j = await sendPart(
        url,
        f.slice(offset, Math.min(offset + CHUNK, f.size)),
        { "Content-Type": type, "X-File-Name": encodeURIComponent(f.name), "X-Upload-Id": uploadId, "X-Offset": String(offset), "X-File-Size": String(f.size) },
        (sent) => onProgress(Math.min(1, (offset + sent) / f.size)),
      );
      if (j[kind]) return j[kind];
    }
    throw new Error(`The upload finished without the ${MEDIA[kind].noun} being saved. Save again to retry.`);
  }
  if (d.tab === "link" && d.link.trim()) {
    const p = parseMediaLink(kind, d.link);
    if ("error" in p) throw new Error(p.error);
    if (d.current?.kind === "link" && d.current.url === p.url) return d.current;
    const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ url: d.link.trim() }) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.error || `The ${MEDIA[kind].noun} link could not be saved.`);
    return j[kind];
  }
  if (d.remove && d.current) {
    const r = await fetch(url, { method: "DELETE" });
    if (!r.ok) throw new Error(`The ${MEDIA[kind].noun} could not be removed.`);
    return null;
  }
  return d.current;
}

const COPY: Record<MediaKind, { label: string; hint: string; fileTab: string; choose: string; placeholder: string; icon: string }> = {
  video: {
    label: "Demo video",
    hint: "optional, plays from the ▶ on its tile",
    fileTab: "Upload a file",
    choose: "Choose a recording of the app working",
    placeholder: "https://www.youtube.com/watch?v=…   or a Vimeo, Loom, SharePoint or .mp4 link",
    icon: "▶",
  },
  deck: {
    label: "Presentation",
    hint: "optional, opens from the slides icon on its tile",
    fileTab: "Upload a PDF",
    choose: "Choose the deck saved as PDF (PowerPoint › File › Export › PDF)",
    placeholder: "A PowerPoint for the web / SharePoint “Embed” link, Google Slides link or .pdf link",
    icon: "▤",
  },
};

export default function AppMediaField({ kind, draft: d, onChange }: { kind: MediaKind; draft: MediaDraft; onChange: (p: Partial<MediaDraft>) => void }) {
  const cfg = MEDIA[kind];
  const copy = COPY[kind];
  const problem = draftProblem(kind, d);
  const parsed = d.tab === "link" && d.link.trim() ? parseMediaLink(kind, d.link) : null;
  const c = d.current;
  return (
    <div className="ap-field">
      <span className="ap-label">{copy.label} <em>— {copy.hint}</em></span>
      {c && !d.changing ? (
        <div className="ap-vid-current">
          <span className={`ap-vid-ic ${kind}`} aria-hidden="true">{copy.icon}</span>
          <span className="grow">
            <b>{c.kind === "file" ? c.name : PROVIDER_LABEL[c.provider]}</b>
            <span>{c.kind === "file" ? `Uploaded ${cfg.noun} · ${sizeLabel(c.size)}` : c.url}</span>
          </span>
          <button type="button" className="btn btn-sm" onClick={() => onChange({ changing: true })}>Replace</button>
          <button type="button" className="btn btn-sm btn-danger" onClick={() => onChange({ changing: true, remove: true })}>Remove</button>
        </div>
      ) : (
        <>
          <div className="seg ap-vid-tabs" role="tablist" aria-label={`${copy.label} source`}>
            {(["file", "link"] as const).map((t) => (
              <button key={t} type="button" role="tab" aria-selected={d.tab === t} className={`seg-opt ${d.tab === t ? "on" : ""}`} onClick={() => onChange({ tab: t })}>
                {t === "file" ? copy.fileTab : "Paste a link"}
              </button>
            ))}
          </div>
          {d.tab === "file" ? (
            <label className={`ap-vid-drop ${d.file ? "has" : ""}`}>
              <input type="file" accept={cfg.accept} onChange={(e) => onChange({ file: e.target.files?.[0] ?? null, remove: false })} />
              {d.file ? (
                <span><b>{d.file.name}</b> · {sizeLabel(d.file.size)} <em>Change</em></span>
              ) : (
                <span>{copy.choose} <em>{cfg.formats}, up to {sizeLabel(cfg.max)}</em></span>
              )}
            </label>
          ) : (
            <input className="input" value={d.link} placeholder={copy.placeholder} onChange={(e) => onChange({ link: e.target.value, remove: false })} />
          )}
          {problem ? (
            <span className="ap-vid-note warn">{problem}</span>
          ) : parsed && !("error" in parsed) ? (
            <span className="ap-vid-note">Shows in the {PROVIDER_LABEL[parsed.provider]} viewer.</span>
          ) : null}
          {d.progress != null && (
            <div className="ap-vid-progress" role="progressbar" aria-valuenow={Math.round(d.progress * 100)} aria-valuemin={0} aria-valuemax={100}>
              <span style={{ width: `${Math.round(d.progress * 100)}%` }} />
            </div>
          )}
          {c && (
            <span className="ap-vid-note">
              {d.remove ? `The current ${cfg.noun} will be removed when you save.` : `The current ${cfg.noun} is replaced when you save.`}{" "}
              <button type="button" className="link-btn" onClick={() => onChange(draftFor(c))}>Keep it</button>
            </span>
          )}
        </>
      )}
    </div>
  );
}
