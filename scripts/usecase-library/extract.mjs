// Reads the "Final Use Case Details" sheet of the use-case repository workbook
// into JSON, every column and every non-empty row, for build.py.
//
//   node scripts/usecase-library/extract.mjs "<workbook.xlsx>" <out records.json>
//
// The pipeline: extract.mjs → (group the rows by process; review) → build.py → import.mjs.
// Keep the JSON files outside the repository: they hold client use-case detail.
import fs from "fs";
import path from "path";
import xlsx from "xlsx";

const [file, out] = process.argv.slice(2);
if (!file || !out) {
  console.error('Usage: node scripts/usecase-library/extract.mjs "<workbook.xlsx>" <out records.json>');
  process.exit(1);
}
const SHEET = "Final Use Case Details";
const wb = xlsx.readFile(file);
const ws = wb.Sheets[SHEET];
if (!ws) {
  console.error(`The workbook has no sheet "${SHEET}".`);
  process.exit(1);
}
const rows = xlsx.utils.sheet_to_json(ws, { header: 1, defval: "" });
// Row 1 holds review notes and row 2 is blank; the header is the row starting "S.No".
const headerAt = rows.findIndex((r) => String(r[0]).trim().startsWith("S.No"));
if (headerAt < 0) {
  console.error('No header row starting "S.No." was found.');
  process.exit(1);
}
const head = rows[headerAt].map((h) => String(h).replace(/\s+/g, " ").trim());
const recs = rows
  .slice(headerAt + 1)
  .filter((r) => r.some((c) => String(c).trim()))
  .map((r) => Object.fromEntries(head.map((h, j) => [h, typeof r[j] === "string" ? r[j].replace(/\r\n?/g, "\n").trim() : r[j]])));

const sNos = recs.map((r) => Number(r["S.No."]));
if (sNos.some((n) => !Number.isInteger(n)) || new Set(sNos).size !== sNos.length) {
  console.error("Every row needs its own S.No.");
  process.exit(1);
}
fs.writeFileSync(out, JSON.stringify({ file: path.basename(file), head, recs }));
console.log(`${recs.length} use cases, ${head.length} columns → ${out}`);
