// Writes backend/tests/fixtures/file_vectors.json: what the Next.js app makes of
// uploaded files, with no database:
//   - Papa.parse and Papa.unparse (papaparse 5.7) with the options the app uses;
//   - tableFromCsv, readTableFile on .xlsx workbooks made here with exceljs, and
//     describeTables (src/lib/file-sql.ts);
//   - openFileSession: the DuckDB answers (or errors) to queries over those tables,
//     with saved views, as the agent sees them.
// The workbooks are written to node_modules/.cache/file-vectors for the Python test.
// Re-run from the repository root when that code changes:
//   node backend/tests/fixtures/make_file_vectors.mjs
import { createRequire } from "node:module";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const root = new URL("../../../", import.meta.url);
const rootPath = root.pathname.replace(/^\/(\w:)/, "$1");
const require = createRequire(new URL("package.json", root));
const esbuild = require("esbuild");
const Papa = require("papaparse");
const ExcelJS = require("exceljs");
const cache = join(rootPath, "node_modules/.cache/file-vectors");
mkdirSync(cache, { recursive: true });
process.env.AUTH_SECRET ||= "vectors-only-not-a-secret";
const entry = join(cache, "entry.ts");
writeFileSync(entry, 'export { tableFromCsv, readTableFile, describeTables, openFileSession } from "@/lib/file-sql";\n');
await esbuild.build({
  entryPoints: [entry], bundle: true, format: "cjs", platform: "node", outfile: join(cache, "file-sql.cjs"),
  alias: { "@": join(rootPath, "src") }, packages: "external", logLevel: "error",
});
const F = createRequire(join(cache, "file-sql.cjs"))(join(cache, "file-sql.cjs"));
console.warn = () => {};

// ── CSV parsing ──
const CSVS = [
  "a,b,c\n1,2,3\n4,5,6",
  "a;b;c\r\n1;2;3\r\n\r\n4;5;6\r\n",
  "name\tamount\nAcme\t1,250.00\nBeta\t(300)",
  'id,note\n1,"hello, world"\n2,"say ""hi"""\n3,"multi\nline"\n4,"unterminated',
  "x|y\n1|2\n3|4|5\n6",
  "﻿h1,h1,h1,h1_1\n1,2,3,4",
  "only one column\nvalue\nother",
  "",
  "   \n  \n",
  'a,b\n"q" ,2\n"r"  \n3,4',
  "a,b\r1,2\r3,4",
  'a,b\n1,"x"y",3\n',
  ",,\n,,\na,b\n1,2",
];
const papa = [];
for (const csv of CSVS) {
  for (const opts of [{ header: true, skipEmptyLines: true }, { skipEmptyLines: "greedy", delimiter: "" }, { skipEmptyLines: "greedy", delimiter: "\t" }]) {
    const r = Papa.parse(opts.header ? csv.trim() : csv, opts);
    papa.push({ csv, opts, data: r.data, fields: r.meta.fields ?? null, delimiter: r.meta.delimiter });
  }
}
const UNPARSE = [
  [["a", "b"], [["1", "2"], ["x,y", 'say "hi"'], [" lead", "trail "], ["new\nline", ""], ["", "\r"]]],
  [["only"], []],
  [[], [["1", "2"]]],
];
const unparse = UNPARSE.map(([fields, data]) => ({ fields, data, csv: Papa.unparse({ fields, data }, { newline: "\n" }) }));

// ── tables from CSV ──
const TABLE_CSVS = {
  bank: [
    "HDFC Bank,,,,",
    "Account: 50100,,,,",
    "Period: 01/04/2026 to 30/06/2026,,,,",
    ",,,,",
    "Date,Narration,Chq./Ref.No.,Withdrawal Amt.,Deposit Amt.,Closing Balance",
    "*******,*******,*******,*******,*******,*******",
    "05/04/26,NEFT ACME,004512,\"1,25,000.50\",,\"10,00,000.00\"",
    "12/04/26,UPI BETA,UTR778,,\"(2,500.00)\",\"9,97,500.00\"",
    "30/06/2026,INT CREDIT,,,₹ 1250,\"9,98,750.00\"",
    ",,,,,",
    "Total,,,\"1,25,000.50\",\"-1,250.00\",",
  ].join("\n"),
  us: "Invoice No,Invoice Date,Vendor,Amount,Qty\nINV-1,12/31/2026,Acme,10.5,3\nINV-2,01/15/2027,Beta,7,4\nINV-3,Sep 5 2026,Gamma,1.125,5",
  mixed: "code,when,score,flag,empty\n0012,2026-09-05,1.5,yes,\n12,2026-09-05T10:00:00Z,2,no,\n7,5-Sep-2026,abc,maybe,",
  wide: "a,b,c,d,e,f,g,h\n1,2,3,4,5,6,7,8\n,,,,,,,\nx,y",
  dup: "Amount,amount,AMOUNT,2nd col,,row_no\n1,2,3,4,,5\n6,7,8,9,,10",
  dates: "d1,d2,d3\n31/12/2026,1 Sept 2026,March 3, 2026\n29/02/2027,01-Jan-26,Feb 30 2026",
};
const tables = {};
for (const [name, csv] of Object.entries(TABLE_CSVS)) {
  try {
    tables[name] = F.tableFromCsv(csv, name, `${name}.csv`);
  } catch (e) {
    tables[name] = { error: String(e.message) };
  }
}
const described = F.describeTables(Object.values(tables).filter((t) => !t.error));

// ── workbooks ──
async function workbook(name, build) {
  const wb = new ExcelJS.Workbook();
  build(wb);
  const path = join(cache, `${name}.xlsx`);
  await wb.xlsx.writeFile(path);
  try {
    return { name, table: await F.readTableFile(path, `${name}.xlsx`, "t") };
  } catch (e) {
    return { name, error: String(e.message) };
  }
}
const books = [];
books.push(await workbook("ledger", (wb) => {
  const ws = wb.addWorksheet("Summary");
  ws.addRow(["Notes only"]);
  const data = wb.addWorksheet("Ledger");
  data.addRow(["Acme Ltd — ledger"]);
  data.addRow([]);
  data.addRow(["Date", "Voucher No", "Amount", "Paid", "Note"]);
  data.addRow([new Date(Date.UTC(2026, 8, 5)), "004512", 125000.5, true, { richText: [{ text: "rich " }, { text: "text" }] }]);
  data.addRow([new Date(Date.UTC(2026, 8, 6, 10, 30, 0)), 4513, 1e-7, false, { formula: "1+1", result: 2 }]);
  data.addRow([new Date(Date.UTC(2026, 8, 7)), "V-3", 2500, null, { text: "link", hyperlink: "https://x.test" }]);
  data.addRow(["Total", null, 127500.5000001]);
  const hidden = wb.addWorksheet("Hidden");
  hidden.state = "hidden";
  for (let i = 0; i < 10; i++) hidden.addRow([i, i, i]);
}));
books.push(await workbook("formats", (wb) => {
  const ws = wb.addWorksheet("Data");
  ws.addRow(["When", "Time", "Big", "Neg", "Err"]);
  const r1 = ws.addRow([45900, 0.5, 123456789012, -42.25, { error: "#N/A" }]);
  r1.getCell(1).numFmt = "dd/mm/yyyy";
  r1.getCell(2).numFmt = "hh:mm";
  const r2 = ws.addRow([45901.75, 0.25, 1e21, -0.5, "  padded  "]);
  r2.getCell(1).numFmt = "dd/mm/yyyy hh:mm";
  r2.getCell(2).numFmt = "hh:mm:ss";
}));
books.push(await workbook("empty", (wb) => { wb.addWorksheet("Nothing"); }));

// ── DuckDB over the tables ──
const QUERIES = [
  "select * from bank order by row_no",
  "select count(*) as n, sum(withdrawal_amt) as out, sum(deposit_amt) as dep, avg(closing_balance) as avg_bal from bank",
  "select date, narration, chq_ref_no from bank where date >= '2026-04-10'",
  "select vendor, amount * qty as total, invoice_date, invoice_date + interval 1 day as next from us order by vendor",
  "select code, when, score, flag from mixed",
  "select 1::bigint as b, 2::hugeint as h, 3::integer as i, 2.5::double as d, 'NaN'::double as nan, 1.50::decimal(10,2) as dec, -0.05::decimal(10,3) as neg, [1,2]::integer[] as l, {'k': 1.5::decimal(4,1)} as s, true as t, null as n, date '2026-01-02' as dt, timestamp '2026-01-02 03:04:05.120' as ts, time '10:00:00' as tm, interval 3 day as iv",
  "select narration from bank where narration = \"NEFT ACME\"",
  "select nope from bank",
  "select * from bank; drop table bank",
  "update bank set x = 1",
  "-- comment\n/* block */ with x as (select 1 as a) select * from x;",
  "select * from big_view",
  "select * from bad_view",
  "select * from range(5000)",
  "select string_agg(vendor, ', ' order by vendor) as v, date_diff('day', min(invoice_date), max(invoice_date)) as days from us",
];
const good = Object.values(tables).filter((t) => !t.error);
const session = await F.openFileSession(good, [
  { name: "big_view", sql: "select vendor, sum(amount) as total from us group by vendor order by vendor" },
  { name: "bad_view", sql: "select missing from us" },
]);
const queries = [];
for (const sql of QUERIES) {
  try {
    queries.push({ sql, result: await session.select(sql, 50) });
  } catch (e) {
    queries.push({ sql, error: String(e.message) });
  }
}
const viewErrors = session.viewErrors;
session.close();

writeFileSync(
  join(rootPath, "backend/tests/fixtures/file_vectors.json"),
  JSON.stringify({ papa, unparse, tableCsvs: TABLE_CSVS, tables, described, books, queries, viewErrors }, null, 1) + "\n",
);
console.log(`wrote backend/tests/fixtures/file_vectors.json: ${papa.length} parses, ${Object.keys(tables).length} tables, ${books.length} workbooks, ${queries.length} queries`);
process.exit(0);
