import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { ApiError, type RunInput, uploadDocument } from "@/api/client";
import { useRunForm, useStartRun } from "@/api/queries";
import { legacy } from "@/lib/agents";

/**
 * How a person actually uses an agent: a port of the Next.js app's run form
 * (src/components/RunForm.tsx). The form is made from the agent's declared inputs,
 * so each agent asks for exactly what it needs. Files upload first and are handed to
 * the agent by name; it reads them with its document tool.
 */

/** The files an agent can read, by kind (src/lib/types.ts FILE_KINDS). */
const FILE_KINDS: { id: string; exts: string[] }[] = [
  { id: "csv", exts: [".csv", ".tsv"] },
  { id: "excel", exts: [".xlsx"] },
  { id: "pdf", exts: [".pdf"] },
  { id: "word", exts: [".docx"] },
  { id: "text", exts: [".txt", ".md", ".json"] },
];
const acceptedExtensions = (i: Pick<RunInput, "accept">) =>
  FILE_KINDS.filter((k) => (i.accept ?? []).includes(k.id)).flatMap((k) => k.exts);
const fileAccepted = (i: Pick<RunInput, "accept">, name: string) => {
  const exts = acceptedExtensions(i);
  return !exts.length || exts.some((e) => name.toLowerCase().endsWith(e));
};

export function RunFormPage() {
  const { id = "" } = useParams();
  const navigate = useNavigate();
  const form = useRunForm(id);
  const start = useStartRun();
  const [values, setValues] = useState<Record<string, string>>({});
  const [files, setFiles] = useState<Record<string, File | null>>({});
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [progress, setProgress] = useState("");

  if (form.isError) {
    const missing = form.error instanceof ApiError && form.error.status === 404;
    return (
      <div className="page">
        <div className="empty">
          <h3>{missing ? "Agent not found" : "The agent could not be opened"}</h3>
          <p>{missing ? "It may belong to another workspace, or the link may be wrong." : (form.error as Error).message}</p>
          <Link className="btn mt-s" to="/agents">
            Back to Agents
          </Link>
        </div>
      </div>
    );
  }
  if (!form.data) {
    return (
      <div className="page" aria-busy="true">
        <p className="dim">Opening the agent…</p>
      </div>
    );
  }
  const { agentId, agentName, spec, published, inputs } = form.data;
  const set = (key: string, v: string) => setValues((s) => ({ ...s, [key]: v }));

  async function go(dryRun: boolean) {
    setBusy(dryRun ? "rehearse" : "run");
    setError("");
    try {
      // Files become documents first, then the agent is told their names.
      const resolved: Record<string, string> = { ...values };
      for (const input of inputs.filter((i) => i.type === "file")) {
        const f = files[input.key];
        if (!f) continue;
        setProgress(`Uploading ${f.name}…`);
        resolved[input.key] = (await uploadDocument(f)).name;
      }
      setProgress("Starting the run…");
      const r = await start.mutateAsync({ agentId, values: resolved, input: note, dryRun, useDraft: !published });
      navigate(`/runs/${r.runId}`);
    } catch (e) {
      setError((e as Error).message || "The run could not be started.");
    } finally {
      setBusy("");
      setProgress("");
    }
  }

  return (
    <div className="page">
      <header className="page-head">
        <div>
          <div className="eyebrow">Run an agent</div>
          <h1>{agentName}</h1>
          <p className="sub">{spec.purpose || "Give it what it needs, then set it going."}</p>
        </div>
        <a className="btn" href={legacy(`/agents/${agentId}`)}>
          Open in the builder
        </a>
      </header>

      {!published && (
        <div className="note" style={{ marginBottom: 14 }}>
          This agent is not published, so the draft will be used. Publish it to run the reviewed version.
        </div>
      )}
      {error && (
        <div className="error" role="alert" style={{ marginBottom: 14 }}>
          {error}
        </div>
      )}

      <div className="panel">
        {inputs.length === 0 ? (
          <p className="help" style={{ marginBottom: 0 }}>
            This agent asks for nothing in particular. Add anything you want it to know below, or just run it.
          </p>
        ) : (
          <div className="stack">
            {inputs.map((i) => (
              <label className="field" key={i.key}>
                <span className="eyebrow">
                  {i.label}
                  {i.required && <span className="req"> required</span>}
                </span>
                {i.type === "file" ? (
                  <>
                    <input
                      className="input"
                      type="file"
                      accept={acceptedExtensions(i).join(",") || undefined}
                      onChange={(e) => {
                        const f = e.target.files?.[0] ?? null;
                        if (f && !fileAccepted(i, f.name)) {
                          setError(
                            `${i.label} takes ${acceptedExtensions(i).join(", ")} files; ${f.name} is not one of them.`,
                          );
                          e.target.value = "";
                          setFiles({ ...files, [i.key]: null });
                          return;
                        }
                        setError("");
                        setFiles({ ...files, [i.key]: f });
                      }}
                    />
                    {acceptedExtensions(i).length > 0 && (
                      <span className="sub-line" style={{ display: "block", marginTop: 5 }}>
                        Accepts {acceptedExtensions(i).join(", ")}
                      </span>
                    )}
                    {files[i.key] && <span className="sub-line mono">{files[i.key]!.name}</span>}
                  </>
                ) : i.type === "longtext" ? (
                  <textarea
                    className="textarea"
                    rows={4}
                    placeholder={i.hint}
                    value={values[i.key] ?? ""}
                    onChange={(e) => set(i.key, e.target.value)}
                  />
                ) : i.type === "choice" ? (
                  <select className="input" value={values[i.key] ?? ""} onChange={(e) => set(i.key, e.target.value)}>
                    <option value="">Choose…</option>
                    {(i.options ?? []).map((o) => (
                      <option key={o} value={o}>
                        {o}
                      </option>
                    ))}
                  </select>
                ) : (
                  <input
                    className="input"
                    type={i.type === "number" ? "number" : i.type === "date" ? "date" : "text"}
                    placeholder={i.hint}
                    value={values[i.key] ?? ""}
                    onChange={(e) => set(i.key, e.target.value)}
                  />
                )}
                {i.hint && i.type !== "text" && i.type !== "number" && (
                  <span className="help" style={{ display: "block", marginTop: 5 }}>
                    {i.hint}
                  </span>
                )}
              </label>
            ))}
          </div>
        )}

        <label className="field mt">
          <span className="eyebrow">Anything else</span>
          <textarea
            className="textarea"
            rows={2}
            placeholder="Optional. Extra context for this run only."
            value={note}
            onChange={(e) => setNote(e.target.value)}
          />
        </label>

        <div className="panel-foot">
          <button
            className="btn"
            onClick={() => go(true)}
            disabled={!!busy}
            title="Runs it, but describes gated actions instead of carrying them out"
          >
            {busy === "rehearse" ? "Rehearsing…" : "Rehearse"}
          </button>
          <button className="btn btn-primary" onClick={() => go(false)} disabled={!!busy}>
            {busy === "run" ? progress || "Working…" : "Run"}
          </button>
        </div>
      </div>
    </div>
  );
}
