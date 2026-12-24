/**
 * Every time the app shows is written here, and nowhere else (src/lib/time.test.ts checks that no
 * other file formats one): in the workspace's time zone, which is also the one its schedules run
 * and its limits start again in, en-GB, on a 24-hour clock.
 *
 * Pages get the zone from <Time> and useTimeZone() (src/components/Time.tsx).
 */

const LOCALE = "en-GB";
type Value = string | Date | null | undefined;

/** The reader's own zone: for pages that belong to no workspace, and to suggest to a new one. */
export const HERE = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";

const STYLES = {
  /** 31 Aug 2026, 13:30 */
  dateTime: { day: "2-digit", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" },
  /** 31 Aug 2026 */
  date: { day: "2-digit", month: "short", year: "numeric" },
  /** Mon, 31 Aug, 13:30: for something still ahead, or just past */
  when: { weekday: "short", day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" },
  /** 31 Aug, 13:30 */
  short: { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" },
  /** 31 Aug */
  day: { day: "numeric", month: "short" },
  /** 13:30 */
  clock: { hour: "2-digit", minute: "2-digit" },
  /** 13:30:05 */
  seconds: { hour: "2-digit", minute: "2-digit", second: "2-digit" },
  /** 31 Aug 2026, 13:30:05 */
  exact: { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit" },
  /** Monday 31 August 2026 */
  longDate: { weekday: "long", day: "numeric", month: "long", year: "numeric" },
  /** Mon 31 Aug: a chart's day */
  weekday: { weekday: "short", day: "numeric", month: "short" },
} satisfies Record<string, Intl.DateTimeFormatOptions>;
export type TimeStyle = keyof typeof STYLES;

/** A zone this browser can work in: the workspace's, or UTC when the browser is too old to know it. */
const known = new Map<string, string>();
export function usableZone(tz: string | null | undefined): string {
  if (!tz) return "UTC";
  let z = known.get(tz);
  if (!z) {
    try {
      new Intl.DateTimeFormat(LOCALE, { timeZone: tz });
      z = tz;
    } catch {
      z = "UTC";
    }
    known.set(tz, z);
  }
  return z;
}

const made = new Map<string, Intl.DateTimeFormat>();
function formatter(style: TimeStyle, tz: string): Intl.DateTimeFormat {
  const key = `${style} ${tz}`;
  let f = made.get(key);
  if (!f) made.set(key, (f = new Intl.DateTimeFormat(LOCALE, { timeZone: tz, hourCycle: "h23", ...STYLES[style] })));
  return f;
}

/** A day with no time ("2026-08-31") is that day everywhere: it is never moved to another zone. */
const DAY_ONLY = /^\d{4}-\d{2}-\d{2}$/;

function parsed(value: Value): Date | null {
  if (!value) return null;
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? null : d;
}

/** A time in `tz`, or "—" when there is none. */
export function formatTime(value: Value, tz: string, style: TimeStyle = "dateTime"): string {
  const d = parsed(value);
  if (!d) return "—";
  const zone = typeof value === "string" && DAY_ONLY.test(value) ? "UTC" : usableZone(tz);
  return formatter(style, zone).format(d);
}

/** "31 Aug 2026, 13:30" */
export const formatDateTime = (value: Value, tz: string) => formatTime(value, tz, "dateTime");
/** "31 Aug 2026" */
export const formatDate = (value: Value, tz: string) => formatTime(value, tz, "date");
/** "Mon, 31 Aug, 13:30", or null when there is none. */
export const formatWhen = (value: Value, tz: string): string | null => (parsed(value) ? formatTime(value, tz, "when") : null);

/** A business date (a due date, a chart's day), which is the same day in every zone. */
export const formatCalendarDay = (value: string | Date, style: TimeStyle = "date") => formatTime(value, "UTC", style);

/** "2026-08-31": the day an instant falls on in `tz`, for grouping by day. */
export function dayKey(value: string | Date, tz: string): string {
  const p = partsIn(new Date(value), tz);
  return `${p.y}-${String(p.m).padStart(2, "0")}-${String(p.d).padStart(2, "0")}`;
}

/** How long since: "just now", "5 min", "3 h", "2 d". */
export function elapsed(value: string): string {
  const s = Math.max(0, (Date.now() - new Date(value).getTime()) / 1000);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min`;
  if (s < 86400) return `${Math.floor(s / 3600)} h`;
  return `${Math.floor(s / 86400)} d`;
}

/** "5 min ago"; past a week, the day it was ("31 Aug", with its year when that is not this one). */
export function ago(value: string, tz: string): string {
  const s = (Date.now() - new Date(value).getTime()) / 1000;
  if (s < 60) return "just now";
  if (s < 7 * 86400) return `${elapsed(value)} ago`;
  const now = new Date();
  return formatTime(value, tz, dayKey(value, tz).slice(0, 4) === dayKey(now, tz).slice(0, 4) ? "day" : "date");
}

/* ── zones ────────────────────────────────────────────────── */

const numeric = new Map<string, Intl.DateTimeFormat>();
/** An instant as a calendar and clock in `tz` show it. */
export function partsIn(at: Date, tz: string) {
  const zone = usableZone(tz);
  let f = numeric.get(zone);
  if (!f)
    numeric.set(
      zone,
      (f = new Intl.DateTimeFormat("en-US", {
        timeZone: zone, hourCycle: "h23", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit",
      })),
    );
  const p: Record<string, number> = {};
  for (const part of f.formatToParts(at)) if (part.type !== "literal") p[part.type] = Number(part.value);
  return { y: p.year!, m: p.month!, d: p.day!, hh: p.hour! % 24, mm: p.minute!, ss: p.second! };
}

/** How far `tz` is ahead of UTC at an instant, in milliseconds. */
export function offsetOf(at: Date, tz: string): number {
  const p = partsIn(at, tz);
  return Date.UTC(p.y, p.m - 1, p.d, p.hh, p.mm, p.ss) - Math.floor(at.getTime() / 1000) * 1000;
}

/** "UTC+05:30", at that instant: it changes with the clocks. */
export function offsetText(tz: string, at: Date = new Date()): string {
  const minutes = Math.round(offsetOf(at, tz) / 60000);
  if (!minutes) return "UTC";
  const n = Math.abs(minutes);
  return `UTC${minutes < 0 ? "-" : "+"}${String(Math.floor(n / 60)).padStart(2, "0")}:${String(n % 60).padStart(2, "0")}`;
}

/** "Asia/Kolkata (UTC+05:30)" */
export function zoneText(tz: string, at: Date = new Date()): string {
  const zone = usableZone(tz);
  return zone === "UTC" ? "UTC" : `${zone.replace(/_/g, " ")} (${offsetText(zone, at)})`;
}

/** The whole of it, for a tooltip: "31 Aug 2026, 13:30:05 · Asia/Kolkata (UTC+05:30)". */
export function formatFull(value: Value, tz: string): string | undefined {
  const d = parsed(value);
  if (!d) return undefined;
  if (typeof value === "string" && DAY_ONLY.test(value)) return formatTime(value, "UTC", "date");
  return `${formatTime(d, tz, "exact")} · ${zoneText(tz, d)}`;
}
