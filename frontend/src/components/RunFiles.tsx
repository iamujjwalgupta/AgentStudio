/**
 * The files a run wrote, shown first: they are its deliverable. Documents (Word, PDF,
 * Excel, PowerPoint) lead, and the main deliverable (the file the agent's output
 * contract declares, lib/builder/output.ts; else its first document) is marked. A corrected copy
 * says what it is a copy of and how many lines it kept. Styles: results.css (rf-*).
 */

export type RunOutput = {
  id: string;
  name: string;
  ext: string;
  sizeBytes: number;
  url: string;
  createdAt: string;
  copyOf?: { file: string; rowsKept: number | null; rowsLeftOut: number };
};

const KIND: Record<string, string> = {
  docx: "Word document",
  pdf: "PDF",
  xlsx: "Excel workbook",
  pptx: "PowerPoint",
  csv: "CSV table",
  md: "Report (Markdown)",
  txt: "Text",
  json: "Data (JSON)",
  html: "Web page",
};
const DOCUMENTS = ["docx", "pdf", "xlsx", "pptx"];

const size = (n: number) => (n < 1024 ? `${n} B` : n < 1024 * 1024 ? `${Math.round(n / 1024)} KB` : `${(n / 1024 / 1024).toFixed(1)} MB`);

/** Which file is the main deliverable: the one the output declares, else the first document. */
export function mainOf(files: RunOutput[], declared?: string | null): string | null {
  if (declared) return files.find((f) => f.ext === declared)?.id ?? null;
  return files.find((f) => DOCUMENTS.includes(f.ext))?.id ?? null;
}

export function RunFiles({ files, declared }: { files: RunOutput[]; declared?: string | null }) {
  if (!files.length) return null;
  const main = mainOf(files, declared);
  const ordered = main ? [...files.filter((f) => f.id === main), ...files.filter((f) => f.id !== main)] : files;
  return (
    <div className="rf" role="list" aria-label="Files from this run">
      {ordered.map((f) => (
        <div key={f.id} role="listitem" className={`rf-card${f.id === main ? " is-main" : ""}`}>
          <span className={`rf-icon ${f.ext}`} aria-hidden="true">
            {f.ext.toUpperCase() || "FILE"}
          </span>
          <div className="rf-meta">
            <b title={f.name}>{f.name}</b>
            <span>
              {f.copyOf
                ? `Checked copy of ${f.copyOf.file} · ${f.copyOf.rowsKept ?? "?"} of ${(f.copyOf.rowsKept ?? 0) + f.copyOf.rowsLeftOut} lines kept, ${f.copyOf.rowsLeftOut} left out`
                : `${KIND[f.ext] ?? "File"} · ${size(f.sizeBytes)}`}
            </span>
            {f.id === main && <span className="rf-tag">Main deliverable</span>}
          </div>
          <div className="rf-btns">
            <a className={`btn${f.id === main ? " btn-primary" : ""}`} href={f.url} download={f.name}>
              Download
            </a>
          </div>
        </div>
      ))}
    </div>
  );
}
