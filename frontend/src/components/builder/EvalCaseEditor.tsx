import { useEffect, useState } from "react";
import { acceptedExtensions, fileAccepted, type AgentSpec, type SpecInput } from "@/lib/builder/types";
import { CHECK_TYPES, NO_PRETEND, emptyCheck, type CheckType, type EvalCaseInput, type EvalCheck } from "@/lib/evals";

type ToolInfo = { id: string; label: string };

/** Write or change one evaluation case: what is asked, how approvals go, and what must hold. */
export default function EvalCaseEditor({
  value,
  isNew,
  inputs,
  spec,
  tools,
  onClose,
  onSave,
}: {
  value: EvalCaseInput;
  isNew: boolean;
  inputs: SpecInput[];
  spec: AgentSpec;
  tools: ToolInfo[];
  onClose: () => void;
  onSave: (value: EvalCaseInput) => Promise<void>;
}) {
  const [c, setC] = useState<EvalCaseInput>(() => ({
    name: value.name,
    message: value.message,
    inputs: { ...value.inputs },
    on_approval: value.on_approval,
    approval_note: value.approval_note,
    answers: { ...value.answers },
    checks: value.checks.map((x) => ({ ...x })),
    enabled: value.enabled,
    ...(value.source_run_id && isNew ? { source_run_id: value.source_run_id } : {}),
  }));
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const set = (p: Partial<EvalCaseInput>) => setC((x) => ({ ...x, ...p }));

  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [onClose]);

  const granted = new Set(spec.tools.map((t) => t.id));
  const own = tools.filter((t) => granted.has(t.id));
  const others = tools.filter((t) => !granted.has(t.id));
  const labelOf = (id: string) => tools.find((t) => t.id === id)?.label ?? (id.replace(/^a2a:?/, "") || "Outside agents");

  // What may be given a pretend answer: this agent's own outside actions and lookups, the
  // outside agents of a team, and whatever the case already has one for.
  const outside = (spec.swarm?.enabled ? spec.swarm.workers : []).filter((w) => w.type === "external").map((w) => `a2a:${w.name}`);
  const pretend = [
    ...new Set([...own.filter((t) => !NO_PRETEND.has(t.id)).map((t) => t.id), ...outside, ...Object.keys(value.answers)]),
  ];
  const unasked = pretend.filter((id) => c.answers[id] === undefined);

  async function upload(inp: SpecInput, file: File) {
    if (!fileAccepted(inp, file.name)) {
      setError(`${inp.label} takes ${acceptedExtensions(inp).join(", ")} files; ${file.name} is not one of them.`);
      return;
    }
    setError("");
    setBusy(`Uploading ${file.name}…`);
    try {
      const form = new FormData();
      form.append("file", file);
      const res = await fetch("/api/documents", { method: "POST", body: form });
      const body = await res.json();
      if (!res.ok) throw new Error(body.error || `${file.name} could not be uploaded.`);
      setC((x) => ({ ...x, inputs: { ...x.inputs, [inp.key]: body.document.name } }));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  }

  async function save() {
    setError("");
    setBusy("Saving…");
    try {
      await onSave(c);
    } catch (e) {
      setError((e as Error).message);
      setBusy("");
    }
  }

  const setCheck = (i: number, next: EvalCheck) => set({ checks: c.checks.map((x, n) => (n === i ? next : x)) });

  return (
    <div className="modal-back" onClick={onClose}>
      <div
        className="panel modal ev-modal"
        role="dialog"
        aria-modal="true"
        aria-label={isNew ? "New evaluation case" : "Edit evaluation case"}
        onClick={(e) => e.stopPropagation()}
      >
        <h2>{isNew ? "New evaluation case" : "Edit evaluation case"}</h2>
        <label className="ab-field">
          <span className="ab-label">Name</span>
          <input
            className="input"
            autoFocus
            maxLength={120}
            value={c.name}
            placeholder="e.g. Flags an unbilled delivery"
            onChange={(e) => set({ name: e.target.value })}
          />
        </label>

        {inputs.map((inp) => (
          <div className="ab-field" key={inp.key}>
            <label className="ab-label" htmlFor={`ev-in-${inp.key}`}>
              {inp.label} {inp.required && <em>(required)</em>}
            </label>
            <InputField inp={inp} value={c.inputs[inp.key] ?? ""} onFile={(f) => void upload(inp, f)}
              onChange={(v) => set({ inputs: { ...c.inputs, [inp.key]: v } })} />
          </div>
        ))}

        <label className="ab-field">
          <span className="ab-label">
            What to ask {inputs.length > 0 && <em>(optional, added to the inputs above)</em>}
          </span>
          <textarea className="textarea" rows={3} value={c.message} onChange={(e) => set({ message: e.target.value })} />
        </label>

        <fieldset className="ev-set">
          <legend className="ab-label">When it asks for approval</legend>
          <div className="ab-row">
            {(["approve", "reject"] as const).map((d) => (
              <label key={d} className="ab-row">
                <input type="radio" name="on_approval" checked={c.on_approval === d} onChange={() => set({ on_approval: d })} />
                {d === "approve" ? "Approve" : "Reject"}
              </label>
            ))}
          </div>
          {c.on_approval === "reject" && (
            <input
              className="input"
              aria-label="What the reviewer says"
              placeholder="What the reviewer says, e.g. Wrong channel"
              maxLength={500}
              value={c.approval_note}
              onChange={(e) => set({ approval_note: e.target.value })}
            />
          )}
        </fieldset>

        <fieldset className="ev-set">
          <legend className="ab-label">What must hold</legend>
          <p className="sub-line">Every case also checks that the run finished and that nothing was carried out outside the platform.</p>
          {c.checks.map((check, i) => (
            <div key={i} className="ev-check" role="group" aria-label={`Check ${i + 1}`}>
              <select
                className="select-sm"
                aria-label="Kind of check"
                value={check.type}
                onChange={(e) => setCheck(i, emptyCheck(e.target.value as CheckType))}
              >
                {CHECK_TYPES.map((t) => (
                  <option key={t.type} value={t.type}>{t.label}</option>
                ))}
              </select>
              <CheckFields check={check} own={own} others={others} onChange={(next) => setCheck(i, next)} />
              <button type="button" className="ab-edit" aria-label={`Remove check ${i + 1}`}
                onClick={() => set({ checks: c.checks.filter((_, n) => n !== i) })}>
                Remove
              </button>
            </div>
          ))}
          <button type="button" className="btn btn-sm" disabled={c.checks.length >= 20}
            onClick={() => set({ checks: [...c.checks, emptyCheck("answer_includes")] })}>
            Add a check
          </button>
        </fieldset>

        {pretend.length > 0 && (
          <fieldset className="ev-set">
            <legend className="ab-label">Pretend answers</legend>
            <p className="sub-line">
              Outside changes are never made in an evaluation: the agent gets a pretend answer instead. Set one here to choose what it
              hears. A lookup (a search or a query) really runs in a live evaluation unless you give it one.
            </p>
            {Object.entries(c.answers).map(([id, answer]) => (
              <div key={id} className="ab-field">
                <div className="ab-label-row">
                  <label className="ab-label" htmlFor={`ev-a-${id}`}>{labelOf(id)}</label>
                  <button type="button" className="ab-edit" onClick={() => {
                    const { [id]: _gone, ...left } = c.answers;
                    set({ answers: left });
                  }}>
                    Remove
                  </button>
                </div>
                <textarea id={`ev-a-${id}`} className="textarea" rows={2} value={answer}
                  onChange={(e) => set({ answers: { ...c.answers, [id]: e.target.value } })} />
              </div>
            ))}
            {unasked.length > 0 && (
              <select className="select-sm" aria-label="Add a pretend answer" value=""
                onChange={(e) => e.target.value && set({ answers: { ...c.answers, [e.target.value]: "" } })}>
                <option value="">Add a pretend answer for…</option>
                {unasked.map((id) => (
                  <option key={id} value={id}>{labelOf(id)}</option>
                ))}
              </select>
            )}
          </fieldset>
        )}

        {error && <div className="error" role="alert">{error}</div>}
        <div className="ab-row ev-foot">
          {busy && <span className="sub-line" role="status">{busy}</span>}
          <button className="btn" onClick={onClose}>Cancel</button>
          <button className="btn btn-primary" onClick={() => void save()} disabled={!!busy}>Save case</button>
        </div>
      </div>
    </div>
  );
}

function InputField({ inp, value, onChange, onFile }: { inp: SpecInput; value: string; onChange: (v: string) => void; onFile: (f: File) => void }) {
  const id = `ev-in-${inp.key}`;
  if (inp.type === "file")
    return (
      <div className="ab-row">
        <input id={id} type="file" accept={acceptedExtensions(inp).join(",") || undefined}
          onChange={(e) => e.target.files?.[0] && onFile(e.target.files[0])} />
        {value && <span className="sub-line">Uses {value}</span>}
      </div>
    );
  if (inp.type === "longtext")
    return <textarea id={id} className="textarea" rows={3} placeholder={inp.hint} value={value} onChange={(e) => onChange(e.target.value)} />;
  if (inp.type === "choice")
    return (
      <select id={id} className="input" value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">Choose…</option>
        {(inp.options ?? []).map((o) => <option key={o} value={o}>{o}</option>)}
      </select>
    );
  return (
    <input id={id} className="input" type={inp.type === "number" ? "number" : inp.type === "date" ? "date" : "text"}
      step={inp.type === "number" ? "any" : undefined} placeholder={inp.hint} value={value} onChange={(e) => onChange(e.target.value)} />
  );
}

function CheckFields({ check, own, others, onChange }: { check: EvalCheck; own: ToolInfo[]; others: ToolInfo[]; onChange: (c: EvalCheck) => void }) {
  const text = (key: string, label: string, placeholder = "") => (
    <input className="input" aria-label={label} placeholder={placeholder || label} value={String(check[key] ?? "")}
      onChange={(e) => onChange({ ...check, [key]: e.target.value } as EvalCheck)} />
  );
  const tool = (none: string) => (
    <select className="select-sm" aria-label="Action" value={String(check.tool ?? "")}
      onChange={(e) => onChange({ ...check, tool: e.target.value } as EvalCheck)}>
      <option value="">{none}</option>
      {own.length > 0 && (
        <optgroup label="This agent's actions">
          {own.map((t) => <option key={t.id} value={t.id}>{t.label}</option>)}
        </optgroup>
      )}
      <optgroup label="Other actions">
        {others.map((t) => <option key={t.id} value={t.id}>{t.label}</option>)}
      </optgroup>
    </select>
  );
  switch (check.type) {
    case "answer_includes":
    case "answer_excludes":
      return text("text", "Text to look for");
    case "answer_figure":
      return <>{text("value", "Figure", "e.g. 1,250.00")}{text("tolerance", "Give or take", "Give or take (0)")}</>;
    case "uses_tool":
      return <>{tool("Choose an action…")}{text("contains", "With this text in it", "With this text in it (optional)")}</>;
    case "avoids_tool":
      return tool("Choose an action…");
    case "asks_approval":
      return tool("For any action");
    case "produces_file":
      return text("contains", "File name contains", "File name contains, e.g. .xlsx (optional)");
    case "max_cost":
      return text("usd", "US dollars", "e.g. 0.05");
    case "max_steps":
      return text("steps", "Model steps", "e.g. 8");
    case "max_seconds":
      return text("seconds", "Seconds", "e.g. 60");
    default:
      return null;
  }
}
