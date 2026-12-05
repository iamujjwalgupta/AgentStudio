/**
 * What an app can show beside itself: a demo video and a presentation. Each is
 * either a file uploaded to Agent Studio or a link to one. Safe to import in the
 * browser; storing and serving files is in lib/app-media-store.ts.
 *
 * Presentations are shown as PDF (PowerPoint › File › Export › PDF): browsers
 * cannot draw a .pptx themselves. A PowerPoint for the web, SharePoint, OneDrive
 * or Google Slides link shows in that service's own viewer instead.
 */

export type MediaKind = "video" | "deck";

export type MediaProvider =
  | "youtube" | "vimeo" | "loom" | "file" | "page"
  | "pdf" | "microsoft" | "google";

export type AppMediaLink = {
  kind: "link";
  url: string;
  provider: MediaProvider;
  /** What the viewer loads: an embed address, or the file itself. */
  embed: string;
};
/** As the browser sees an upload; it is served from /api/apps/<id>/<video|deck>. */
export type AppMediaFile = { kind: "file"; name: string; type: string; size: number };
export type AppMedia = (AppMediaLink | AppMediaFile) & { added: string };

export const MEDIA: Record<
  MediaKind,
  {
    noun: string;
    /** Uploadable MIME types, with the extension each is stored under. */
    types: Record<string, string>;
    accept: string;
    max: number;
    formats: string;
  }
> = {
  video: {
    noun: "video",
    types: { "video/mp4": "mp4", "video/webm": "webm", "video/quicktime": "mov", "video/ogg": "ogv" },
    accept: ".mp4,.m4v,.webm,.mov,.ogv,video/mp4,video/webm,video/quicktime,video/ogg",
    max: 250 * 1024 * 1024,
    formats: "MP4, WebM, MOV or OGG",
  },
  deck: {
    noun: "presentation",
    types: { "application/pdf": "pdf" },
    accept: ".pdf,application/pdf",
    max: 50 * 1024 * 1024,
    formats: "PDF",
  },
};

export const PROVIDER_LABEL: Record<MediaProvider, string> = {
  youtube: "YouTube", vimeo: "Vimeo", loom: "Loom", file: "Video file", page: "Web page",
  pdf: "PDF", microsoft: "PowerPoint for the web", google: "Google Slides",
};

export const sizeLabel = (n: number) =>
  n >= 1024 * 1024 ? `${(n / 1024 / 1024).toFixed(n >= 100 * 1024 * 1024 ? 0 : 1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`;

/** The MIME type to store a file under, from its type or else its extension; null when it is not accepted. */
export function mediaTypeOf(kind: MediaKind, name: string, type: string): string | null {
  const types = MEDIA[kind].types;
  if (types[type]) return type;
  const ext = name.toLowerCase().split(".").pop() ?? "";
  if (kind === "video" && ext === "m4v") return "video/mp4";
  return Object.keys(types).find((t) => types[t] === ext) ?? null;
}

/** Whether a file's first bytes are what its kind should start with, so a renamed file is caught. */
export function looksLike(kind: MediaKind, head: Uint8Array): boolean {
  const text = (from: number, to: number) => String.fromCharCode(...Array.from(head.subarray(from, to)));
  if (kind === "deck") return text(0, 5) === "%PDF-";
  const webm = head[0] === 0x1a && head[1] === 0x45 && head[2] === 0xdf && head[3] === 0xa3;
  return text(4, 8) === "ftyp" || webm || text(0, 4) === "OggS";
}

function https(raw: string): URL | { error: string } {
  const text = raw.trim();
  let u: URL;
  try {
    u = new URL(/^https?:\/\//i.test(text) ? text : `https://${text}`);
  } catch {
    return { error: "That is not a web address." };
  }
  if (u.protocol !== "https:") return { error: "Use an https:// link." };
  return u;
}
const id = (s: string | null | undefined, re = /^[\w-]{6,32}$/) => (s && re.test(s) ? s : null);

/** A video link: YouTube, Vimeo, Loom, a video file, or a page that plays one (Stream, SharePoint). */
export function parseVideoLink(raw: string): AppMediaLink | { error: string } {
  const u = https(raw);
  if ("error" in u) return u;
  const host = u.hostname.toLowerCase().replace(/^www\.|^m\./, "");
  if (host === "youtube.com" || host === "youtube-nocookie.com" || host === "youtu.be") {
    const parts = u.pathname.split("/").filter(Boolean);
    const vid =
      host === "youtu.be" ? id(parts[0])
        : id(u.searchParams.get("v")) ?? (["embed", "shorts", "live", "v"].includes(parts[0]) ? id(parts[1]) : null);
    if (!vid) return { error: "That YouTube link does not name a video." };
    return { kind: "link", url: u.toString(), provider: "youtube", embed: `https://www.youtube-nocookie.com/embed/${vid}?autoplay=1&rel=0` };
  }
  if (host === "vimeo.com" || host === "player.vimeo.com") {
    const vid = u.pathname.split("/").filter(Boolean).find((p) => /^\d{5,12}$/.test(p));
    if (!vid) return { error: "That Vimeo link does not name a video." };
    return { kind: "link", url: u.toString(), provider: "vimeo", embed: `https://player.vimeo.com/video/${vid}?autoplay=1` };
  }
  if (host === "loom.com") {
    const parts = u.pathname.split("/").filter(Boolean);
    const vid = ["share", "embed"].includes(parts[0]) ? id(parts[1], /^[0-9a-f]{16,40}$/i) : null;
    if (!vid) return { error: "That Loom link does not name a video." };
    return { kind: "link", url: u.toString(), provider: "loom", embed: `https://www.loom.com/embed/${vid}?autoplay=1` };
  }
  if (/\.(mp4|m4v|webm|mov|ogv|ogg)$/i.test(u.pathname)) {
    return { kind: "link", url: u.toString(), provider: "file", embed: u.toString() };
  }
  return { kind: "link", url: u.toString(), provider: "page", embed: u.toString() };
}

/** A presentation link: PowerPoint for the web (SharePoint, OneDrive), Google Slides, a PDF, or another viewer page. */
export function parseDeckLink(raw: string): AppMediaLink | { error: string } {
  const u = https(raw);
  if ("error" in u) return u;
  const host = u.hostname.toLowerCase().replace(/^www\./, "");
  if (/\.(pptx?|ppsx?|key)$/i.test(u.pathname)) {
    return { error: "A browser cannot show a PowerPoint file from its address. Use its PowerPoint for the web “Embed” link, or upload it as PDF." };
  }
  if (host.endsWith("sharepoint.com") || host === "onedrive.live.com" || host === "1drv.ms" || host.endsWith("officeapps.live.com") || host === "powerpoint.office.com") {
    // A SharePoint document link opens the editor; the same link with action=embedview shows the slides.
    if (u.searchParams.has("action")) u.searchParams.set("action", "embedview");
    return { kind: "link", url: raw.trim(), provider: "microsoft", embed: u.toString() };
  }
  if (host === "docs.google.com" && u.pathname.startsWith("/presentation/")) {
    const m = u.pathname.match(/^\/presentation\/d\/(e\/)?([\w-]{10,})/);
    if (!m) return { error: "That Google Slides link does not name a presentation." };
    const embed = m[1]
      ? `https://docs.google.com/presentation/d/e/${m[2]}/embed?start=false&loop=false`
      : `https://docs.google.com/presentation/d/${m[2]}/embed?start=false&loop=false`;
    return { kind: "link", url: u.toString(), provider: "google", embed };
  }
  if (/\.pdf$/i.test(u.pathname)) return { kind: "link", url: u.toString(), provider: "pdf", embed: u.toString() };
  return { kind: "link", url: u.toString(), provider: "page", embed: u.toString() };
}

/**
 * SharePoint and OneDrive refuse to be shown inside another site ("refused to
 * connect"), so their links open in a new tab, where the viewer is signed in.
 */
export function opensInNewTab(m: AppMedia | null | undefined): m is AppMediaLink & { added: string } {
  if (!m || m.kind !== "link") return false;
  try {
    const host = new URL(m.url).hostname.toLowerCase();
    return host.endsWith(".sharepoint.com") || host === "onedrive.live.com" || host === "1drv.ms";
  } catch {
    return false;
  }
}

export const parseMediaLink = (kind: MediaKind, raw: string) => (kind === "video" ? parseVideoLink(raw) : parseDeckLink(raw));
