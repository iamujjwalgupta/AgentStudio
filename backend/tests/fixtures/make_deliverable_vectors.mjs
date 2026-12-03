// Records what the Next.js app's own deliverable code does (src/lib/deliverable.ts and
// src/lib/deliverable-export.ts), run in UTC as the server is:
//   - backend/tests/fixtures/deliverable_vectors.json: normalizeDeliverable on awkward
//     input, formatValue / formatCompact / guessFormat / humanize / fileBase on many
//     values, and the sample results used for the files below;
//   - node_modules/.cache/deliverable-vectors/<case>.{xlsx,pdf,pptx}: the files it makes.
//     tests/fixtures/extract_deliverable_files.py turns them into
//     deliverable_files.json, which the Python files are compared with.
// Re-run from the repository root when that code changes:
//   TZ=UTC node backend/tests/fixtures/make_deliverable_vectors.mjs
//   cd backend && uv run python tests/fixtures/extract_deliverable_files.py
import { createRequire } from "node:module";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";

if (process.env.TZ !== "UTC") throw new Error("Run with TZ=UTC, as the server runs.");
const root = new URL("../../../", import.meta.url);
const rootPath = root.pathname.replace(/^\/(\w:)/, "$1");
const require = createRequire(new URL("package.json", root));
const esbuild = require("esbuild");
const cache = join(rootPath, "node_modules/.cache/deliverable-vectors");
mkdirSync(cache, { recursive: true });
const build = async (entry, out) => {
  await esbuild.build({
    entryPoints: [join(rootPath, entry)], bundle: true, format: "cjs", platform: "node", outfile: join(cache, out),
    alias: { "@": join(rootPath, "src") }, packages: "external", logLevel: "error",
  });
  return createRequire(join(cache, out))(join(cache, out));
};
const D = await build("src/lib/deliverable.ts", "deliverable.cjs");
const X = await build("src/lib/deliverable-export.ts", "export.cjs");

const AT = "2026-10-07T09:05:03.000Z";

// ---- formatting ------------------------------------------------------------------------
const values = [0, 1, -1, 0.5, 1.005, 2.675, 0.42, -0.42, 1, 42, 99.95, 100, 1234.5, -1234.5, 26207313.13, 123456789.987, 1e21, 1e-7, 0.125, 2.5, 3.5, 999999.995,
  "1,234.50", "₹ 5,000", "$12.5", " 42 ", "abc", "", null, undefined, true, "2026-10-07", "2026-09-30T23:30:00Z", "2026-02-30", "Oct 7, 2026", "7/10/2026", "2026-10-07T10:00:00", "not a date", 1759795200000];
const fmts = [undefined, "currency", "number", "integer", "percent", "date", "text", "weird"];
const currencies = ["INR", "USD", "EUR", "GBP", "JPY", "AED", "SGD", "CHF", "XYZ"];
const formatted = [];
for (const c of currencies) for (const f of fmts) for (const v of values) formatted.push({ v: v === undefined ? "<undefined>" : v, f: f ?? null, c, out: D.formatValue(v, f, c) });
const compact = [];
for (const c of ["INR", "USD", "EUR"]) for (const f of [undefined, "currency", "number", "percent", "integer"]) {
  for (const v of [0, 1, -1, 0.4, 0.5, 2.5, 999, 1000, 1499, 1500, 9999, 10000, 99999, 100000, 150000, 999999, 1000000, 1550000, 9999999, 10000000, 15500000, 99999999, 100000000, 1234567890, -2500000, 12.345, 0.005, NaN, Infinity]) {
    compact.push({ v: Number.isFinite(v) ? v : String(v), f: f ?? null, c, out: D.formatCompact(v, f, c) });
  }
}
const guesses = [
  ["amount", [1, 2.5]], ["Amount", ["1", "2"]], ["invoice_id", [1, 2]], ["Duplicate invoice ID", [5]], ["vendor_gstin", [1]], ["pan_no", [1]], ["date", ["2026-10-07"]], ["posted_on", ["2026-10-07T10:00:00Z", null]],
  ["share", [0.2, 0.4]], ["rate", ["0.5"]], ["count", [1, 2, 3]], ["count", [1, 2.5]], ["name", ["a", "b"]], ["total", [null, "", undefined]], ["total", ["12,345"]], ["qty", ["-3", "4"]], ["value", ["1.5e3"]],
  ["___", [1]], ["Balance (INR)", [10]], ["code", ["A1"]], ["ref", [1]], ["paid", [1]], ["held_amount", [true]], ["x", []],
].map(([k, vs]) => ({ key: k, values: vs.map((v) => (v === undefined ? "<undefined>" : v)), out: D.guessFormat(k, vs) }));
const humanized = ["vendor_bank_last_4", "a--b__c", "  spaced  out ", "", "x", "ÜBER_cool", "already Human"].map((k) => ({ key: k, out: D.humanize(k) }));
const files = ["AP payment run check — 7 Oct", "", "   ", "Ünïcode ✓ result!!", "a".repeat(120), "x/y\\z:*?", "Result"].map((t) => ({ title: t, out: D.fileBase({ title: t }) }));

// ---- tidying what a model or the database supplies ----------------------------------------
const rows = (n, f) => Array.from({ length: n }, (_, i) => f(i));
const raws = [
  null, "text", 5, [], {},
  { title: "  ", currency: "usd", generatedAt: AT },
  { title: "T".repeat(200), subtitle: 7, summary: "S".repeat(2000), currency: "EUR", generatedAt: AT },
  { title: "KPIs", generatedAt: AT, kpis: [null, { label: "" }, { label: "A", value: 5 }, { label: "B", value: "x".repeat(100), format: "percent", tone: "bad", note: "n" }, { label: "C", value: null }, { label: "D" }, { label: "E", value: 1, format: "bogus", tone: "weird" }, ...rows(6, (i) => ({ label: `K${i}`, value: i }))] },
  { title: "Charts", generatedAt: AT, charts: [
    { title: "", kind: "pie", categories: ["a", "b"], series: [{ name: "", values: [1, "2,000"] }] },
    { categories: "x", series: [] }, { categories: [], series: [] },
    { title: "Many", kind: "line", categories: rows(50, (i) => `c${i}`), series: rows(7, (j) => ({ name: `s${j}`, values: rows(50, (i) => i * j) })), format: "currency", note: "n" },
    { title: "Short", kind: "donut", categories: ["a", "b", "c"], series: [{ values: [1] }, null] },
    ...rows(6, (i) => ({ title: `C${i}`, categories: ["a"], series: [{ name: "v", values: [i] }] })),
  ] },
  { title: "Tables", generatedAt: AT, tables: [
    { title: "", rows: [{ a: 1, b: "x" }, null, 5, { c: true }] },
    { title: "Given", columns: ["amount", { key: "name", label: "Who", format: "text" }, { label: "no key" }, null], rows: [{ amount: 5, name: "A" }] },
    { title: "Wide", rows: [Object.fromEntries(rows(20, (i) => [`col_${i}`, i]))] },
    { title: "Long", rows: rows(620, (i) => ({ id: i, amount: i * 10 })) },
    { title: "Cut", rows: [{ a: 1 }], truncated: "9", note: "N".repeat(400) },
    { rows: "nope" }, { title: "Empty", rows: [] },
    ...rows(4, (i) => ({ title: `T${i}`, rows: [{ v: i }] })),
  ] },
  { title: "Lists", generatedAt: AT, findings: [null, { title: "" }, { title: "F", tone: "good", detail: "d" }, ...rows(14, (i) => ({ title: `f${i}` }))], actions: ["Do it", { text: "Call", owner: "Ann" }, { owner: "nobody" }, null, ...rows(14, (i) => ({ text: `a${i}` }))], sources: ["Ledger DB", "", null, "x".repeat(200), "a", "b", "c", "d", "e"] },
];
const normalized = raws.map((raw) => ({ raw: raw === undefined ? "<undefined>" : raw, out: D.normalizeDeliverable(raw) }));

// ---- files --------------------------------------------------------------------------------
const money = rows(14, (i) => ({ invoice_no: `INV-${1000 + i}`, vendor: i % 3 ? `Vendor ${i}` : "Acme Supplies → North ₹", invoice_date: `2026-09-${String(1 + i).padStart(2, "0")}`, amount: 12500.5 * (i + 1) - (i === 4 ? 90000 : 0), share: i / 20, held: i % 4 === 0 }));
const cases = {
  full: {
    title: "AP payment run check — 7 Oct", subtitle: "Run 2026-10-07 · 14 invoices", currency: "INR", generatedAt: AT,
    summary: "Fourteen invoices were checked against the vendor master and earlier payments. Two look like duplicates and one vendor's bank details changed last week; those three are held for review. ≥ ₹1 lakh needs a second approver ✓.",
    kpis: [
      { label: "Invoices checked", value: 14, format: "integer" }, { label: "Total value", value: 2620731.13, format: "currency", tone: "neutral", note: "Before credit notes" },
      { label: "Held", value: 3, format: "integer", tone: "bad", note: "Duplicates and a bank change" }, { label: "Clean", value: 0.786, format: "percent", tone: "good" },
      { label: "Largest", value: 175007, format: "currency", tone: "warn" },
    ],
    charts: [
      { title: "Value by vendor", kind: "bar", categories: ["Acme", "Beta", "Gamma", "Delta"], series: [{ name: "Paid", values: [420000, 150000, -25000, 980000] }, { name: "Held", values: [0, 175007, 0, 12000] }], format: "currency" },
      { title: "Daily totals", kind: "line", categories: rows(9, (i) => `${i + 1} Oct`), series: [{ name: "Total", values: [1, 3, 2, 5, 4, 6, 8, 7, 9].map((x) => x * 100000) }], format: "currency", note: "Working days only" },
      { title: "By status", kind: "donut", categories: ["Clean", "Held", "Query"], series: [{ name: "Count", values: [11, 2, 1] }], format: "integer" },
    ],
    tables: [
      { title: "Invoices", columns: [{ key: "invoice_no", label: "Invoice" }, { key: "vendor", label: "Vendor" }, { key: "invoice_date", label: "Date", format: "date" }, { key: "amount", label: "Amount", format: "currency" }, { key: "share", label: "Share", format: "percent" }, { key: "held", label: "Held" }], rows: money, note: "Amounts include GST." },
      { title: "Held: duplicates / bank*changes?", rows: [{ invoice_no: "INV-1002", reason: "Same amount and date as INV-0987", amount: 175007 }, { invoice_no: "INV-1007", reason: "Bank details changed on 1 Oct", amount: 42000 }] },
    ],
    findings: [{ tone: "bad", title: "Two likely duplicates", detail: "INV-1002 matches INV-0987 on vendor, amount and date." }, { tone: "warn", title: "Bank details changed", detail: "Vendor 7 changed bank details six days before this run." }, { tone: "good", title: "Everything else is clean" }, { tone: "neutral", title: "Note on GST" }],
    actions: [{ text: "Hold INV-1002 and ask Acme to confirm", owner: "AP team" }, { text: "Call vendor 7 on the number in the master file" }],
    sources: ["Ledger DB", "payment_run_07oct.csv"],
  },
  usd_minimal: { title: "Quarterly spend", currency: "USD", generatedAt: AT, kpis: [{ label: "Spend", value: 1234567.891, format: "currency" }] },
  eur_tables_only: { title: "Vendor list", currency: "EUR", generatedAt: AT, tables: [{ title: "Vendors", rows: rows(30, (i) => ({ vendor: `V${i}`, total: i * 1000.25, rate: 0.05 * i, since: "2025-01-15" })) }] },
  long_table: { title: "Every journal entry", generatedAt: AT, tables: [{ title: "Journal", rows: rows(520, (i) => ({ entry_id: `JE-${i}`, account: `${9000 + (i % 7)}-ACC`, amount: (i % 13) * 1111.11 - 3000, posted: `2026-08-${String(1 + (i % 28)).padStart(2, "0")}` })) }] },
  wide_table: { title: "Wide", generatedAt: AT, tables: [{ title: "Twelve columns", rows: rows(5, (i) => Object.fromEntries(rows(12, (j) => [`metric_${j}_value`, i * j * 1.5]))) }] },
  empty: { title: "Nothing found", generatedAt: AT, summary: "No exceptions this week.", tables: [{ title: "Exceptions", rows: [] }] },
  // Gaps: empty values in rows with others, rows with nothing at all (odd and even), text
  // with line breaks (each line a paragraph on a slide), a merged "nothing to show" row.
  gaps: { title: "Gaps", generatedAt: AT, summary: "Line one.\nLine two.\n\nAfter a blank line.", tables: [
    { title: "Statement", columns: [{ key: "date", format: "date" }, { key: "label" }, { key: "amount", format: "currency" }], rows: [
      { date: "2026-10-01", label: "Opening", amount: 100 }, { date: null, label: "No date", amount: 5 }, { date: null, label: "", amount: null },
      { date: "2026-10-02", label: null, amount: null }, { label: "" }, { date: "2026-10-03", label: "Closing\nbalance", amount: 105 }] },
    { title: "None", columns: ["a", "b", "c"], rows: [] },
  ], findings: [{ tone: "warn", title: "Two lines\nof title", detail: "Detail one\nDetail two" }], actions: [{ text: "First\nSecond", owner: "Ops" }, { text: "Ends with a break\n" }] },
  // A money column first: the note under the table takes that column's format (exceljs).
  money_first: { title: "Paid", generatedAt: AT, tables: [{ title: "Payments", columns: [{ key: "amount", format: "currency" }, "vendor"], rows: [{ amount: 1200.5, vendor: "Acme" }, { amount: 99, vendor: "Beta" }], note: "Includes GST." }, { title: "Cut", columns: [{ key: "paid", format: "percent" }], rows: [{ paid: 0.5 }], truncated: 40 }] },
  many_kpis_charts: { title: "Dashboard", generatedAt: AT, currency: "INR",
    kpis: rows(7, (i) => ({ label: `Figure ${i}`, value: i * 12345.6, format: ["currency", "number", "integer", "percent", "text", "currency", "date"][i], tone: ["good", "bad", "warn", "neutral"][i % 4], note: i % 2 ? "Long note that goes on and on past the width of the tile to test the ellipsis" : undefined })),
    charts: rows(5, (i) => ({ title: `Chart ${i} with a fairly long title that should be cut short`, kind: ["bar", "line", "donut", "bar", "line"][i], categories: rows(3 + i * 2, (j) => `Category number ${j}`), series: rows(1 + (i % 3), (k) => ({ name: `Series ${k}`, values: rows(3 + i * 2, (j) => (j + 1) * (k + 1) * (i % 2 ? 1500 : 0.3)) })), format: ["currency", "percent", "number", "integer", "currency"][i] })) },
};
const out = {};
for (const [name, raw] of Object.entries(cases)) {
  const d = D.normalizeDeliverable(raw);
  out[name] = { raw, normalized: d, fileBase: D.fileBase(d) };
  writeFileSync(join(cache, `${name}.xlsx`), await X.deliverableToXlsx(d));
  writeFileSync(join(cache, `${name}.pdf`), await X.deliverableToPdf(d));
  writeFileSync(join(cache, `${name}.pptx`), await X.deliverableToPptx(d));
}

// ---- what the PDF's layout reads: font measurements and line-breaking classes ------------
// Every character a PDF can hold after pdfText (Latin-1 and Windows-1252's extras).
const CHARS = ["\t", "\n", "\r", ...Array.from({ length: 0x7f - 0x20 }, (_, i) => String.fromCharCode(0x20 + i)),
  ...Array.from({ length: 0x100 - 0xa0 }, (_, i) => String.fromCharCode(0xa0 + i)), ..."€‚ƒ„…†‡ˆ‰‹Œ‘’“”•–—˜™›œŸ"];
const PDFDocument = require("pdfkit");
const pdoc = new PDFDocument();
const fonts = {};
for (const name of ["Helvetica", "Helvetica-Bold", "Helvetica-Oblique"]) {
  pdoc.font(name);
  const f = pdoc._font.font;
  const glyph = (c) => f.characterToGlyph(c.charCodeAt(0));
  const kerns = {};
  for (const a of CHARS) for (const b of CHARS) {
    const k = f.getKernPair(glyph(a), glyph(b));
    if (k) kerns[a + b] = k;
  }
  fonts[name] = {
    ascender: f.ascender, descender: f.descender, bbox: f.bbox, lineGap: f.lineGap,
    widths: Object.fromEntries(CHARS.map((c) => [c, f.widthOfGlyph(glyph(c))])),
    codes: Object.fromEntries(CHARS.map((c) => [c, pdoc._font.font.encodeText(c)[0]])),
    kerns,
  };
}
// The line breaker pdfkit uses (linebreak), its tables taken from the library itself.
const { readFileSync } = await import("node:fs");
const lbPath = require.resolve("linebreak", { paths: [require.resolve("pdfkit")] });
const lbSource = readFileSync(lbPath, "utf8")
  .replace("module.exports = $f898ea50f3b38ab8$var$LineBreaker;", "module.exports = { trie: $f898ea50f3b38ab8$var$classTrie, pairs: $1b6fba3281342923$export$5bdb8ccbf5c57afc };");
const lbModule = new (require("node:module"))(lbPath);
lbModule.paths = require("node:module")._nodeModulePaths(join(lbPath, ".."));
lbModule._compile(lbSource, lbPath);
const linebreak = { classes: Object.fromEntries(CHARS.map((c) => [c, lbModule.exports.trie.get(c.charCodeAt(0))])), pairs: lbModule.exports.pairs };
writeFileSync(
  join(rootPath, "backend/app/deliverables/pdf_data.json"),
  JSON.stringify({ generatedBy: "backend/tests/fixtures/make_deliverable_vectors.mjs (from pdfkit and linebreak) — do not edit by hand", fonts, linebreak }) + "\n",
);

const target = join(rootPath, "backend/tests/fixtures/deliverable_vectors.json");
writeFileSync(target, JSON.stringify({ formatted, compact, guesses, humanized, files, normalized, cases: out }) + "\n");
console.log(`wrote ${target}: ${formatted.length} values, ${compact.length} compact, ${normalized.length} normalized, ${Object.keys(out).length} file cases (files in ${cache})`);
