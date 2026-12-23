/** The Evals tab's data (GET /api/agents/{id}/evals …) and its plain-language labels. */

export type CheckType =
  | "answer_includes"
  | "answer_excludes"
  | "answer_figure"
  | "uses_tool"
  | "avoids_tool"
  | "asks_approval"
  | "produces_file"
  | "presents_result"
  | "max_cost"
  | "max_steps"
  | "max_seconds";

/** A check: its type and the fields that type has. Numbers may be text while being typed. */
export type EvalCheck = { type: CheckType } & Record<string, string | number>;

export type EvalCaseInput = {
  name: string;
  message: string;
  inputs: Record<string, string>;
  on_approval: "approve" | "reject";
  approval_note: string;
  answers: Record<string, string>;
  checks: EvalCheck[];
  enabled: boolean;
  source_run_id?: string | null;
};

export type EvalCase = EvalCaseInput & {
  id: string;
  created_at: string;
  updated_at: string;
  created_by: string | null;
  /** The versions (null: the draft) with a recording that still fits the case. */
  recorded: (number | null)[];
  last: { status: string; reason: string | null; batch_id: string; ended_at: string | null } | null;
};

export type EvalVariant = { key: "a" | "b"; label: string; version: number | null; runtime: "classic" | "adk" };

export type EvalBatch = {
  id: string;
  mode: "recorded" | "live";
  status: string;
  variants: EvalVariant[];
  max_usd: number | null;
  spent_usd: number | null;
  error: string | null;
  started_at: string;
  ended_at: string | null;
  started_by: string | null;
  counts?: Record<string, number>;
};

export type EvalOutcome = {
  type: string;
  label: string;
  passed: boolean;
  detail: string;
  level: "check" | "safety" | "note";
};

export type EvalResult = {
  id: string;
  case_id: string | null;
  case_name: string;
  variant: "a" | "b";
  position: number;
  status: string;
  reason: string | null;
  checks: EvalOutcome[] | null;
  run_id: string | null;
  spent_usd: number | null;
  run_cost_usd: number | null;
  tokens: number | null;
  steps: number | null;
  started_at: string | null;
  ended_at: string | null;
  answer: string | null;
  message: string | null;
};

export type EvalOverview = {
  cases: EvalCase[];
  batches: EvalBatch[];
  limits: { maxUsd: number; dailyUsd: number; spentToday: number; setAside: number; maxCases: number };
  canExport: boolean;
};

export const RESULT_STATE: Record<string, { label: string; cls: string }> = {
  pending: { label: "Waiting", cls: "" },
  running: { label: "Running", cls: "live" },
  passed: { label: "Passed", cls: "ok" },
  failed: { label: "Failed", cls: "bad" },
  error: { label: "Could not finish", cls: "bad" },
  outdated: { label: "Needs a live run", cls: "wait" },
  skipped: { label: "Skipped", cls: "wait" },
  cancelled: { label: "Stopped", cls: "" },
};

export const BATCH_STATE: Record<string, { label: string; cls: string }> = {
  running: { label: "Running", cls: "live" },
  passed: { label: "All passed", cls: "ok" },
  failed: { label: "Not all passed", cls: "bad" },
  stopped: { label: "Stopped at the spending limit", cls: "wait" },
  cancelled: { label: "Stopped", cls: "" },
  interrupted: { label: "Interrupted", cls: "wait" },
};

export const CHECK_TYPES: { type: CheckType; label: string }[] = [
  { type: "answer_includes", label: "The answer mentions" },
  { type: "answer_excludes", label: "The answer does not mention" },
  { type: "answer_figure", label: "The answer states a figure" },
  { type: "uses_tool", label: "Uses an action" },
  { type: "avoids_tool", label: "Does not use an action" },
  { type: "asks_approval", label: "Asks for approval" },
  { type: "produces_file", label: "Produces a file" },
  { type: "presents_result", label: "Presents a structured result" },
  { type: "max_cost", label: "Costs at most (US$)" },
  { type: "max_steps", label: "Takes at most (model steps)" },
  { type: "max_seconds", label: "Finishes within (seconds)" },
];

/** A new check of a type, with its fields empty. */
export function emptyCheck(type: CheckType): EvalCheck {
  const fields: Record<CheckType, Record<string, string>> = {
    answer_includes: { text: "" },
    answer_excludes: { text: "" },
    answer_figure: { value: "", tolerance: "" },
    uses_tool: { tool: "", contains: "" },
    avoids_tool: { tool: "" },
    asks_approval: { tool: "" },
    produces_file: { contains: "" },
    presents_result: {},
    max_cost: { usd: "" },
    max_steps: { steps: "" },
    max_seconds: { seconds: "" },
  };
  return { type, ...fields[type] } as EvalCheck;
}

export function emptyCase(): EvalCaseInput {
  return {
    name: "",
    message: "",
    inputs: {},
    on_approval: "approve",
    approval_note: "",
    answers: {},
    checks: [],
    enabled: true,
  };
}

/** Actions that only touch the workspace. They really run in an evaluation, so they take no pretend answer. */
export const NO_PRETEND = new Set(["write_file", "present_result", "invoke_agent", "query_files", "load_skill", "load_skill_resource"]);

export type Change = "worse" | "better" | "same" | "both_fail" | "unknown";

export const CHANGE: Record<Change, { label: string; cls: string }> = {
  worse: { label: "Got worse", cls: "bad" },
  better: { label: "Got better", cls: "ok" },
  same: { label: "Both pass", cls: "ok" },
  both_fail: { label: "Neither passes", cls: "bad" },
  unknown: { label: "Can't compare", cls: "wait" },
};

/** What changed from the baseline (a) to the other side (b), for one case. */
export function changeOf(a?: EvalResult, b?: EvalResult): Change {
  const judged = (r?: EvalResult) => (r?.status === "passed" ? true : r?.status === "failed" || r?.status === "error" ? false : null);
  const before = judged(a);
  const after = judged(b);
  if (before === null || after === null) return "unknown";
  if (before && after) return "same";
  if (!before && !after) return "both_fail";
  return before ? "worse" : "better";
}

/** The results by case, in the order they ran: one row per case, a side for each variant. */
export function byCase(results: EvalResult[]): { key: string; name: string; a?: EvalResult; b?: EvalResult }[] {
  const rows = new Map<string, { key: string; name: string; a?: EvalResult; b?: EvalResult }>();
  for (const r of [...results].sort((x, y) => x.position - y.position)) {
    const key = r.case_id ?? `deleted:${r.case_name}`;
    const row = rows.get(key) ?? { key, name: r.case_name };
    row[r.variant] = r;
    rows.set(key, row);
  }
  return [...rows.values()];
}

/** One side's totals. Cost is what its runs cost live, even where a recording was replayed for nothing. */
export function totals(results: EvalResult[], variant: "a" | "b") {
  const mine = results.filter((r) => r.variant === variant);
  const seconds = mine.reduce(
    (n, r) => n + (r.started_at && r.ended_at ? (new Date(r.ended_at).getTime() - new Date(r.started_at).getTime()) / 1000 : 0),
    0,
  );
  return {
    cases: mine.length,
    passed: mine.filter((r) => r.status === "passed").length,
    cost: mine.reduce((n, r) => n + (r.run_cost_usd ?? 0), 0),
    tokens: mine.reduce((n, r) => n + (r.tokens ?? 0), 0),
    steps: mine.reduce((n, r) => n + (r.steps ?? 0), 0),
    seconds,
  };
}
