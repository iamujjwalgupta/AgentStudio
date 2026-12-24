import { readdirSync, readFileSync } from "node:fs";
import { join, relative } from "node:path";
import { localToUtc, nextRun } from "@/lib/builder/schedule";
import { ago, dayKey, elapsed, formatCalendarDay, formatDateTime, formatFull, formatTime, formatWhen, HERE, offsetText, zoneText } from "@/lib/time";

const KOLKATA = "Asia/Kolkata";
const NEW_YORK = "America/New_York";
const LATE = "2026-12-31T20:00:05Z"; // the next year already in Kolkata

test("the browser these tests run in is not in the workspace's zone", () => {
  expect(HERE).toBe(NEW_YORK);
});

test("an instant reads by the clock of the zone it is asked in", () => {
  expect(formatDateTime(LATE, KOLKATA)).toBe("01 Jan 2027, 01:30");
  expect(formatDateTime(LATE, NEW_YORK)).toBe("31 Dec 2026, 15:00");
  expect(formatDateTime(LATE, "UTC")).toBe("31 Dec 2026, 20:00");
  expect(formatTime(LATE, KOLKATA, "exact")).toBe("1 Jan 2027, 01:30:05");
  expect(formatWhen(LATE, KOLKATA)).toMatch(/^Fri,? 01 Jan, 01:30$/);
  expect(dayKey(LATE, KOLKATA)).toBe("2027-01-01");
  expect(dayKey(LATE, NEW_YORK)).toBe("2026-12-31");
  // Midnight is 00:00, never 24:00.
  expect(formatTime("2026-12-31T18:30:00Z", KOLKATA, "clock")).toBe("00:00");
});

test("a tooltip has the seconds and names the zone, by its offset on that day", () => {
  expect(formatFull(LATE, KOLKATA)).toBe("1 Jan 2027, 01:30:05 · Asia/Kolkata (UTC+05:30)");
  expect(formatFull("2027-07-01T12:00:00Z", NEW_YORK)).toBe("1 Jul 2027, 08:00:00 · America/New York (UTC-04:00)");
  expect(formatFull("2027-01-01T12:00:00Z", NEW_YORK)).toBe("1 Jan 2027, 07:00:00 · America/New York (UTC-05:00)");
  expect(zoneText("UTC")).toBe("UTC");
  expect(offsetText("Asia/Kathmandu")).toBe("UTC+05:45");
});

test("a business date is the same day everywhere", () => {
  expect(formatDateTime("2026-12-31", NEW_YORK)).toBe("31 Dec 2026, 00:00");
  expect(formatCalendarDay("2026-12-31")).toBe("31 Dec 2026");
  expect(formatCalendarDay("2026-12-31T00:00:00Z")).toBe("31 Dec 2026");
});

test("nothing, or not a time, is a dash; a zone the browser does not know is UTC", () => {
  for (const none of [null, undefined, "", "soon"]) {
    expect(formatDateTime(none, KOLKATA)).toBe("—");
    expect(formatWhen(none, KOLKATA)).toBeNull();
    expect(formatFull(none, KOLKATA)).toBeUndefined();
  }
  expect(formatDateTime(LATE, "Mars/Base")).toBe("31 Dec 2026, 20:00");
  expect(zoneText("Mars/Base")).toBe("UTC");
});

test("how long ago, and past a week the day it was in the workspace", () => {
  vi.useFakeTimers({ now: new Date("2027-01-20T12:00:00Z") });
  try {
    const back = (s: number) => new Date(Date.now() - s * 1000).toISOString();
    expect([10, 300, 7200, 3 * 86400].map((s) => ago(back(s), KOLKATA))).toEqual(["just now", "5 min ago", "2 h ago", "3 d ago"]);
    expect([300, 9 * 86400].map((s) => elapsed(back(s)))).toEqual(["5 min", "9 d"]);
    expect(ago(LATE, KOLKATA)).toBe("1 Jan");
    // Still last year in New York, so it says which.
    expect(ago(LATE, NEW_YORK)).toBe("31 Dec 2026");
  } finally {
    vi.useRealTimers();
  }
});

// The cases the server's own rule is checked with (backend/tests/test_timezones.py).
const cases: { zone: string; day: string; time: string; utc: string }[] = JSON.parse(
  readFileSync(join(process.cwd(), "../backend/tests/fixtures/clock_changes.json"), "utf-8"),
);
test.each(cases)("$zone $day $time is the moment the server fires", ({ zone, day, time, utc }) => {
  const [y, m, d] = day.split("-").map(Number) as [number, number, number];
  const [hh, mm] = time.split(":").map(Number) as [number, number];
  expect(localToUtc(y, m, d, hh, mm, zone).toISOString()).toBe(new Date(utc).toISOString());
});

test("a daily schedule keeps its hour across a clock change", () => {
  const nine = { freq: "daily", time: "09:00" } as const;
  expect(nextRun(nine, NEW_YORK, new Date("2027-03-13T15:00:00Z"))?.toISOString()).toBe("2027-03-14T13:00:00.000Z");
  expect(nextRun(nine, NEW_YORK, new Date("2027-03-12T15:00:00Z"))?.toISOString()).toBe("2027-03-13T14:00:00.000Z");
});

test("no other file formats a time by itself", () => {
  const src = join(process.cwd(), "src");
  // Intl's date formatter, or a Date's own text, which is in the browser's zone. A number's
  // toLocaleString() is not one: it is only looked for on a Date.
  const own = /DateTimeFormat|toLocale(Date|Time)String|new Date\([^\n]*\)\s*\.(toLocaleString|toString|toDateString|toTimeString|get(FullYear|Month|Date|Day|Hours|Minutes))\(/;
  const files = readdirSync(src, { recursive: true, encoding: "utf-8" }).filter((f) => /\.tsx?$/.test(f) && !/\.test\./.test(f));
  expect(files.length).toBeGreaterThan(100);
  const wrong = files.filter((f) => own.test(readFileSync(join(src, f), "utf-8"))).map((f) => relative(src, join(src, f)).replace(/\\/g, "/"));
  expect(wrong).toEqual(["lib/time.ts"]);
});
