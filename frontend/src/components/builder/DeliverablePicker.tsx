/**
 * The builder's "The deliverable" picker: the agent's output as a contract (what every
 * run hands back). The main deliverable is a typed choice; office files are built by
 * the platform from the run's checked result; a declared file a run does not produce
 * marks it "Completed – needs review". See lib/builder/output.ts and, on the backend,
 * app/domain/output.py. Styles: builder.css (ab-dp-*).
 */
import type { AgentSpec } from "@/lib/builder/types";
import {
  ALSO_INFO,
  OUTPUT_TYPES,
  TYPE_INFO,
  WRITTEN,
  contractOf,
  handBack,
  readAs,
  takesFile,
  writesFiles,
  type Also,
  type Contract,
} from "@/lib/builder/output";
import { useTimeZone } from "@/components/Time";

type Props = {
  spec: AgentSpec;
  set: (patch: Partial<AgentSpec>) => void;
  /** The write_file action, to offer granting it when the contract needs it. */
  writeFile?: { label: string; risk: string };
};

export function DeliverablePicker({ spec, set, writeFile }: Props) {
  const c = contractOf(spec);
  const file = takesFile(spec);
  // Any choice saves the whole contract, typed: from then on it is no longer read from free text.
  const save = (next: Partial<Contract>) => {
    const merged = { ...c, ...next };
    const also = merged.also.filter((a) => (a === "checked_copy" ? file : !(a === "xlsx_tables" && merged.type === "xlsx")));
    set({
      output: {
        ...spec.output,
        type: merged.type,
        also,
        required: merged.required,
        format: TYPE_INFO[merged.type].label,
      },
    });
  };
  const toggleAlso = (a: Also) =>
    save({
      also: c.also.includes(a) ? c.also.filter((x) => x !== a) : [...c.also, a],
    });
  const extras = (["checked_copy", "xlsx_tables"] as Also[]).filter((a) => (a === "checked_copy" ? file : c.type !== "xlsx"));
  const needsWrite = (WRITTEN.includes(c.type) || c.also.includes("checked_copy")) && !writesFiles(spec);
  const files = handBack(c, spec.name, useTimeZone());

  return (
    <div className="ab-dp">
      {c.inferred && spec.output.format.trim() && (
        <div className="ab-dp-was" role="status">
          <span className="grow">{readAs(spec.output.format.trim(), c)}</span>
          <button type="button" className="btn btn-sm" onClick={() => save({})}>
            Confirm
          </button>
        </div>
      )}
      <span className="ab-label">Main deliverable</span>
      <div className="ab-dp-tiles" role="radiogroup" aria-label="Main deliverable">
        {OUTPUT_TYPES.map((t) => {
          const info = TYPE_INFO[t];
          const on = c.type === t;
          return (
            <button
              key={t}
              type="button"
              role="radio"
              aria-checked={on}
              className={`ab-dp-tile${on ? " on" : ""}`}
              onClick={() => save({ type: t })}
            >
              <span className={`ab-dp-ic ${t}`} aria-hidden="true">
                {info.tag}
              </span>
              <b>{info.label}</b>
              <span>{info.note}</span>
            </button>
          );
        })}
      </div>

      {extras.length > 0 && (
        <>
          <span className="ab-label">Also produce</span>
          <div className="ab-dp-also">
            {extras.map((a) => {
              const on = c.also.includes(a);
              return (
                <label key={a} className={`ab-dp-chk${on ? " on" : ""}`}>
                  <input type="checkbox" checked={on} onChange={() => toggleAlso(a)} />
                  <div>
                    {ALSO_INFO[a].label}
                    <small>{ALSO_INFO[a].note}</small>
                  </div>
                </label>
              );
            })}
          </div>
        </>
      )}

      {needsWrite && writeFile && (
        <div className="ab-hint warn" style={{ marginTop: 10, marginBottom: 0, alignItems: "center" }}>
          <span className="grow">
            {c.type === "json" ? "JSON data" : WRITTEN.includes(c.type) ? `A ${TYPE_INFO[c.type].label.toLowerCase()}` : "A checked copy"} is written by the agent
            with the “{writeFile.label}” action, which is not granted.
          </span>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() =>
              set({
                tools: [
                  ...spec.tools,
                  {
                    id: "write_file",
                    gate: writeFile.risk === "low" ? "auto" : "approval",
                  },
                ],
              })
            }
          >
            Grant it
          </button>
        </div>
      )}

      <label className={`ab-dp-req${c.required ? " on" : ""}`}>
        <input type="checkbox" role="switch" checked={c.required} onChange={() => save({ required: !c.required })} />
        <span className="ab-dp-switch" aria-hidden="true" />
        <span>
          {c.required ? (
            <>
              <b>Required.</b> A run that finishes without these files is marked <b>Completed – needs review</b>, never Succeeded. The agent
              is reminded once before it finishes.
            </>
          ) : (
            <>
              <b>Not required.</b> A run that finishes without them still succeeds; the agent is still told what to hand back.
            </>
          )}
        </span>
      </label>

      <div className="ab-dp-preview">
        <b>Every run will hand back:</b>
        <div>
          {files.map((f) => (
            <span key={`${f.tag}-${f.name}`} className="ab-dp-pf">
              <span className={`ab-dp-mini ${f.ext}`} aria-hidden="true">
                {f.tag}
              </span>
              {f.name}
              {f.main && f.ext !== "answer" && <span className="dim"> · main</span>}
            </span>
          ))}
        </div>
      </div>
    </div>
  );
}
