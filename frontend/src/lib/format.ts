// Dates in the workspace timezone, formatted the same way as the Next.js app
// (src/lib/format.ts): en-GB, 24-hour clock.

const LOCALE = "en-GB";

const opts = (tz: string, extra: Intl.DateTimeFormatOptions): Intl.DateTimeFormatOptions => ({
  timeZone: tz || "UTC",
  hour12: false,
  ...extra,
});

/** "Mon 31 Aug, 13:30" */
export function formatWhen(value: string | Date | null | undefined, tz = "UTC"): string | null {
  if (!value) return null;
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return null;
  return new Intl.DateTimeFormat(
    LOCALE,
    opts(tz, { weekday: "short", day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" }),
  ).format(d);
}
