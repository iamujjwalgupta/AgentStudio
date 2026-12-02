// Writes schedule_vectors.json: what the Next.js app's own src/lib/schedule.ts
// answers for many phrases, timezones and start times. The Python port must give
// the same answers (tests/test_schedule.py). Re-run from the repository root:
//   node backend/tests/fixtures/make_schedule_vectors.mjs
import { createRequire } from "node:module";
import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

const root = new URL("../../../", import.meta.url);
const require = createRequire(new URL("package.json", root));
const esbuild = require("esbuild");
const out = join(mkdtempSync(join(tmpdir(), "schedule-")), "schedule.mjs");
esbuild.buildSync({ entryPoints: [new URL("src/lib/schedule.ts", root).pathname.replace(/^\/(\w:)/, "$1")], bundle: true, format: "esm", platform: "node", outfile: out, logLevel: "warning" });
const S = await import(pathToFileURL(out).href);

const PHRASES = [
  "", "   ", "hourly", "fortnightly", "every 2 weeks",
  "every day", "daily at 9:30", "Daily at 09.30", "every working day at 7.45am", "every weekday",
  "every business day at 6pm", "every business day at 6:00 pm", "weekdays at 8.15",
  "every monday at 08:00", "on Fridays by 5:30 pm", "BY 9:05 PM EVERY FRIDAY", "every saturday",
  "Sunday mornings", "every Tuesday and Thursday", "last friday of the month",
  "weekly", "every week at 12:00am", "at 12:30 am every day", "daily at 25:00", "daily at 23:60",
  "monthly", "monthly on the 15th at 10:00", "on the 31st of each month", "on the 29th monthly at 06:00",
  "on the last working day of the month at 18:00", "first business day of every month",
  "third working day monthly", "on the 5th working day of the month at 07:00", "end of month",
  "every working day of the month", "quarterly", "every quarter at 09:15", "last day of each quarter",
  "each day once results are final", "every day after the bank file arrives, before 10am",
  "during month-end close, every day at 23:59", "when the ledger closes every month at 20:00",
  "daily at 01:30", "daily at 02:30", "daily at 00:00",
];
const ZONES = ["UTC", "Asia/Kolkata", "Europe/London", "America/New_York", "Australia/Sydney", "Asia/Kathmandu", "America/St_Johns"];
const FROMS = [
  "2026-12-02T10:00:00Z", "2026-03-29T00:30:00Z", "2026-03-08T06:00:00Z", "2026-11-01T05:30:00Z",
  "2026-10-25T00:30:00Z", "2026-04-05T15:00:00Z", "2026-12-31T23:59:00Z", "2026-02-28T12:00:00Z",
  "2028-02-28T12:00:00Z", "2026-06-30T18:29:59Z",
];

const parse = PHRASES.map((p) => ({ text: p, ...S.parseSchedule(p) }));
const schedules = [...new Map(parse.filter((x) => x.schedule).map((x) => [JSON.stringify(x.schedule), x.schedule])).values()];
const describe = schedules.flatMap((s) => ZONES.slice(0, 2).map((tz) => ({ schedule: s, tz, text: S.describeSchedule(s, tz) })));
const next = [];
for (const s of schedules) for (const tz of ZONES) for (const from of FROMS) {
  const r = S.nextRun(s, tz, new Date(from));
  next.push({ schedule: s, tz, from, next: r ? r.toISOString() : null });
}
const SPECS = [
  {}, { inputs: [] }, { inputs: [{ label: "Bank file" }] }, { inputs: [{ label: "Bank file" }, { label: "Period" }] },
  { inputs: [{ label: "Bank file" }], trigger: { input: "use the latest file" } },
  { inputs: [{ label: "Bank file" }], trigger: { inputs: { bank_file: "s3://x" } } },
  { inputs: [{ label: "Bank file", key: "bf" }, { label: "" }], trigger: { inputs: { bf: "x", input_2: " " } } },
  { inputs: [{ label: "  Period (YYYY-MM)  " }], trigger: { inputs: { period_yyyy_mm: "2026-11" } } },
  { inputs: [{ label: "Amount" }], trigger: { inputs: { amount: 5 } } },
];
const notes = SPECS.map((spec) => ({ spec, notes: S.unattendedNotes(spec) }));

writeFileSync(new URL("./schedule_vectors.json", import.meta.url), JSON.stringify({ parse, describe, next, notes }, null, 1) + "\n");
console.log(`wrote schedule_vectors.json: ${parse.length} phrases, ${describe.length} descriptions, ${next.length} next runs, ${notes.length} note cases`);
