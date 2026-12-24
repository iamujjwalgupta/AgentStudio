/**
 * An agent's output as a contract: what every run must hand back. Mirrors the
 * backend's app/domain/output.py — keep the two in step (output.test.ts runs the
 * same cases as backend/tests/test_output_contract.py).
 *
 * spec.output.type names the main deliverable, .also the extra files, .required
 * (default true) whether a run without them is marked "needs review". Office files
 * are built by the platform from the run's checked result. An agent saved before
 * types existed has only the free-text format; `contractOf` reads a type from it
 * and marks it `inferred`, so the builder can show how it was read.
 */

export const OUTPUT_TYPES = ["answer", "docx", "pdf", "xlsx", "pptx", "dashboard", "csv", "md", "json"] as const;
export type OutputType = (typeof OUTPUT_TYPES)[number];
export const OFFICE: OutputType[] = ["docx", "pdf", "xlsx", "pptx"];
export const ALSO = ["checked_copy", "xlsx_tables"] as const;
export type Also = (typeof ALSO)[number];

export type Contract = {
  type: OutputType;
  also: Also[];
  required: boolean;
  inferred: boolean;
};

export const TYPE_INFO: Record<OutputType, { label: string; note: string; tag: string }> = {
  answer: { label: "Short answer", note: "Summary card only", tag: "ANS" },
  docx: { label: "Word report", note: "Built by the platform", tag: "DOCX" },
  pdf: { label: "PDF report", note: "Built by the platform", tag: "PDF" },
  xlsx: {
    label: "Excel workbook",
    note: "Figures and tables, one sheet each",
    tag: "XLSX",
  },
  pptx: { label: "PowerPoint", note: "Built by the platform", tag: "PPTX" },
  dashboard: {
    label: "Dashboard",
    note: "Shown as a dashboard first",
    tag: "DASH",
  },
  csv: {
    label: "CSV table",
    note: "Written by the agent from a query",
    tag: "CSV",
  },
  md: { label: "Markdown report", note: "Written by the agent", tag: "MD" },
  json: { label: "JSON data", note: "For another system to read", tag: "JSON" },
};

export const ALSO_INFO: Record<Also, { label: string; note: string; read: string }> = {
  checked_copy: {
    label: "A checked copy of the uploaded file",
    note: "CSV, the uploaded lines less the ones the run removes (the drop list comes from a query)",
    read: "a checked copy of the uploaded file (CSV)",
  },
  xlsx_tables: {
    label: "An Excel workbook of the result's tables",
    note: "Built by the platform",
    read: "an Excel workbook of the result's tables",
  },
};

type SpecLike = {
  output?: {
    format?: string;
    type?: string;
    also?: string[];
    required?: boolean;
  } | null;
  inputs?: { type?: string }[] | null;
  tools?: { id: string }[] | null;
};

/** Files the agent writes itself, with write_file; the platform builds the office ones. */
export const WRITTEN: OutputType[] = ["md", "csv", "json"];

/** Whether the agent can write files itself (those, and checked copies, need it). */
export const writesFiles = (spec: SpecLike) => (spec.tools ?? []).some((t) => t?.id === "write_file");
export const takesFile = (spec: SpecLike) => (spec.inputs ?? []).some((i) => i?.type === "file");

function infer(fmt: string, file: boolean, writes: boolean): { type: OutputType; also: Also[] } {
  const f = fmt.toLowerCase();
  let type: OutputType;
  if (f.includes("dashboard")) type = "dashboard";
  else if (/\bword\b|docx/.test(f)) type = "docx";
  else if (/\bpdf\b/.test(f)) type = "pdf";
  else if (/power ?point|pptx|slides?|deck/.test(f)) type = "pptx";
  else if (/markdown|\bmd\b|report|findings sheet|memo/.test(f)) type = "md";
  else if (/\bexcel\b|xlsx|workbook/.test(f) && !f.includes("csv")) type = "xlsx";
  else if (/\bcsv\b|table/.test(f)) type = "csv";
  else type = "answer";
  // Without write_file, "Markdown" or "table" says how the answer reads, not a file to write.
  if ((type === "md" || type === "csv") && !writes) type = "answer";
  const copy = /(checked|corrected|clean(ed)?)\s+(copy|csv|file)|\bcsv\b/.test(f);
  return {
    type,
    also: writes && file && type !== "csv" && copy ? ["checked_copy"] : [],
  };
}

export function contractOf(spec: SpecLike): Contract {
  const out = spec.output ?? {};
  if (out.type && (OUTPUT_TYPES as readonly string[]).includes(out.type)) {
    const also = (out.also ?? []).filter((a): a is Also => (ALSO as readonly string[]).includes(a));
    return {
      type: out.type as OutputType,
      also,
      required: out.required !== false,
      inferred: false,
    };
  }
  return {
    ...infer(out.format ?? "", takesFile(spec), writesFiles(spec)),
    required: true,
    inferred: true,
  };
}

/** The file extension of a contract's main deliverable, when it is a file. */
export function declaredExt(c: Pick<Contract, "type"> | null | undefined): string | null {
  return c && c.type !== "answer" && c.type !== "dashboard" ? c.type : null;
}

/** "AP Duplicate Invoice Check - 07 Oct 2026.docx", as app/deliverables/build.py names it. */
export function builtName(agent: string, ext: string, now = new Date()): string {
  const day = new Intl.DateTimeFormat("en-GB", {
    day: "2-digit",
    month: "short",
    year: "numeric",
  }).format(now);
  const base =
    agent
      .replace(/[^\w.\- ]+/g, " ")
      .trim()
      .replace(/ +/g, " ") || "Result";
  return `${base} - ${day.replace("Sept", "Sep")}.${ext}`;
}

/** What every run will hand back, in order: the main deliverable, the extra files, the summary card. */
export function handBack(c: Contract, agent: string, now = new Date()): { tag: string; ext: string; name: string; main: boolean }[] {
  const out: { tag: string; ext: string; name: string; main: boolean }[] = [];
  const info = TYPE_INFO[c.type];
  if (OFFICE.includes(c.type))
    out.push({
      tag: info.tag,
      ext: c.type,
      name: builtName(agent, c.type, now),
      main: true,
    });
  else if (c.type === "md")
    out.push({
      tag: "MD",
      ext: "md",
      name: "A Markdown report (.md)",
      main: true,
    });
  else if (c.type === "csv")
    out.push({
      tag: "CSV",
      ext: "csv",
      name: "A CSV table (.csv)",
      main: true,
    });
  else if (c.type === "json") out.push({ tag: "JSON", ext: "json", name: "A JSON file (.json)", main: true });
  else if (c.type === "dashboard") out.push({ tag: "DASH", ext: "dashboard", name: "Dashboard", main: true });
  if (c.also.includes("checked_copy"))
    out.push({
      tag: "CSV",
      ext: "csv",
      name: "<uploaded file>_checked.csv",
      main: false,
    });
  if (c.also.includes("xlsx_tables") && c.type !== "xlsx")
    out.push({
      tag: "XLSX",
      ext: "xlsx",
      name: builtName(agent, "xlsx", now),
      main: false,
    });
  out.push({
    tag: "ANS",
    ext: "answer",
    name: "Summary card",
    main: c.type === "answer",
  });
  return out;
}

/** The sentence the builder shows when a type was read from an older free-text format. */
export function readAs(format: string, c: Contract): string {
  const also = c.also.map((a) => ALSO_INFO[a].read);
  return `Was “${format}” (free text). Read as: main deliverable ${TYPE_INFO[c.type].label}${also.length ? `, also ${also.join(" and ")}` : ""}. Check and save to confirm.`;
}
