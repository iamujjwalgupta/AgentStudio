import { type ChangeEvent, type DragEvent, type HTMLAttributes, useEffect, useRef, useState } from "react";
import { api } from "@/api/client";
import { AlertIcon, DocIcon, EyeIcon, RestoreIcon, TrashIcon, UploadIcon } from "@/components/icons";
import { SkillMarkdown } from "@/components/SkillMarkdown";

/**
 * Skills as packages (SKILL.md and its files, the open Agent Skills format): bringing one in,
 * the files of a skill, and its versions. Parts of the Skills page.
 */

export type SkillFile = { path: string; size: number };
export type SkillVersion = {
  version: number; label: string; note: string; author: string | null; created_at: string; files: number; length: number;
};
type Checked = {
  name: string; label: string; description: string; instructions: string; files: SkillFile[]; notes: string[]; concerns: string[];
  existing: { id: string; label: string; status: string; version: number; used_by: number } | null;
  canReplace: boolean;
};

const SHOWN = 60_000;
const FOLDERS = {
  references: "references — text to read when needed",
  assets: "assets — templates and data",
  scripts: "scripts — kept, never run",
};

export const packageUrl = (id: string, version?: number) => `/api/skills/${id}/package${version ? `?version=${version}` : ""}`;

export const sizeOf = (bytes: number) =>
  bytes < 1024 ? `${bytes} B` : bytes < 1024 * 1024 ? `${Math.round(bytes / 1024)} KB` : `${(bytes / 1024 / 1024).toFixed(1)} MB`;

/** A form with files; failures carry the server's words, as `api` does. */
async function sendForm(path: string, form: FormData): Promise<any> {
  const res = await fetch(`/api${path}`, { method: "POST", body: form });
  const body = await res.json().catch(() => null);
  if (!res.ok) {
    throw new Error(body?.error ?? (typeof body?.detail === "string" ? body.detail : `The request failed (HTTP ${res.status}).`));
  }
  return body;
}

/* ---- bringing one in -------------------------------------------------------------- */

export function ImportSkill({ onClose, onDone, setBusy }: { onClose: () => void; onDone: (note: string) => void; setBusy: (b: boolean) => void }) {
  const [file, setFile] = useState<File | null>(null);
  const [found, setFound] = useState<Checked | null>(null);
  const [working, setWorking] = useState(false);
  const [err, setErr] = useState("");
  const input = useRef<HTMLInputElement>(null);

  async function send(chosen: File, fields: Record<string, string>) {
    setWorking(true);
    setBusy(true);
    setErr("");
    try {
      const form = new FormData();
      form.append("file", chosen);
      for (const [k, v] of Object.entries(fields)) form.append(k, v);
      return await sendForm("/skills/import", form);
    } catch (e) {
      setErr((e as Error).message);
      return null;
    } finally {
      setWorking(false);
      setBusy(false);
    }
  }

  async function check(chosen: File | undefined) {
    if (!chosen) return;
    setFile(chosen);
    setFound(null);
    setFound(await send(chosen, { check: "1" }));
  }

  async function bringIn() {
    if (!file || !found) return;
    const j = await send(file, found.existing ? { replace: "1" } : {});
    if (!j) return;
    onDone(
      found.existing
        ? `Imported "${j.skill.label}" as version ${j.skill.version}.`
        : `Imported "${j.skill.label}". Attach it to an agent on the agent's Instructions step.`,
    );
  }

  const old = found?.existing;
  const blocked = Boolean(old && !found?.canReplace);
  return (
    <>
      <p className="dim" style={{ margin: "0 0 12px", fontSize: 13 }}>
        A skill package is a .zip with a SKILL.md and, if it needs them, files in references, assets and scripts. A SKILL.md on its own works too.
      </p>
      <button
        type="button"
        className="sk-drop"
        disabled={working}
        onClick={() => input.current?.click()}
        onDragOver={(e: DragEvent) => e.preventDefault()}
        onDrop={(e: DragEvent) => { e.preventDefault(); check(e.dataTransfer.files[0]); }}
      >
        <UploadIcon size={16} />
        <span>{working && !found ? "Reading…" : file ? file.name : "Choose a .zip or SKILL.md, or drop it here"}</span>
        {file && !working && <em>Choose another</em>}
      </button>
      <input
        ref={input} type="file" accept=".zip,.md,.markdown" hidden aria-label="Skill package"
        onChange={(e: ChangeEvent<HTMLInputElement>) => { check(e.target.files?.[0]); e.target.value = ""; }}
      />

      {found && (
        <div className="sk-import">
          <div>
            <b>{found.label}</b> <code>{found.name}</code>
            <p>{found.description}</p>
          </div>
          {found.files.length > 0 && (
            <ul className="sk-files plain">
              {found.files.map((f) => <li key={f.path}><DocIcon size={13} /><span className="grow">{f.path}</span><em>{sizeOf(f.size)}</em></li>)}
            </ul>
          )}
          <details>
            <summary>Read its instructions</summary>
            <SkillMarkdown source={found.instructions} className="sk-md sm" />
          </details>
          {found.concerns.length > 0 && (
            <div className="sk-warn inline sk-look">
              <AlertIcon size={13} />
              <div><b>Look at these first</b><ul>{found.concerns.map((c) => <li key={c}>{c}</li>)}</ul></div>
            </div>
          )}
          {found.notes.map((n) => <p key={n} className="dim sk-small">{n}</p>)}
          {old && (
            <div className={`sk-warn inline ${blocked ? "danger" : ""}`}>
              <AlertIcon size={13} />
              <span>
                {blocked
                  ? `"${old.label}" already has this name. Only the workspace owner and admins can replace a skill.`
                  : `"${old.label}" already has this name. This becomes its version ${old.version + 1}${old.used_by ? `, and ${old.used_by} ${old.used_by === 1 ? "agent uses" : "agents use"} it from the next run` : ""}. Version ${old.version} is kept.${old.status === "retired" ? " It stays retired until you restore it." : ""}`}
              </span>
            </div>
          )}
        </div>
      )}
      {err && <div className="error" role="alert" style={{ marginTop: 12 }}>{err}</div>}
      <div className="sk-dialog-foot">
        <button className="btn" onClick={onClose} disabled={working}>Cancel</button>
        <button className="btn btn-primary" onClick={bringIn} disabled={!found || working || blocked}>
          {working && found ? "Importing…" : old && !blocked ? `Import as version ${old.version + 1}` : "Import skill"}
        </button>
      </div>
    </>
  );
}

/* ---- files ------------------------------------------------------------------------ */

type Protect = HTMLAttributes<HTMLElement>;

function FileText({ skillId, path, version, protect }: { skillId: string; path: string; version?: number; protect: Protect }) {
  const [text, setText] = useState<string | null | undefined>(undefined);
  const [err, setErr] = useState("");
  useEffect(() => {
    let here = true;
    const q = new URLSearchParams({ path, ...(version ? { version: String(version) } : {}) });
    api<{ text: string | null }>(`/skills/${skillId}/file?${q}`)
      .then((j) => here && setText(j.text))
      .catch((e: Error) => here && setErr(e.message));
    return () => {
      here = false;
    };
  }, [skillId, path, version]);
  if (err) return <div className="error">{err}</div>;
  if (text === undefined) return <p className="dim sk-small">Loading…</p>;
  if (text === null) return <p className="dim sk-small">This file is not text. An agent cannot read it.</p>;
  return (
    <div className="sk-file-text" {...protect}>
      {path.endsWith(".md") ? <SkillMarkdown source={text.slice(0, SHOWN)} className="sk-md sm" /> : <pre>{text.slice(0, SHOWN)}</pre>}
      {text.length > SHOWN && <p className="dim sk-small">The first {SHOWN.toLocaleString("en-US")} characters, which is what an agent reads.</p>}
    </div>
  );
}

export function SkillFiles({
  skillId, files, canEdit, usedBy, protect, version, onChanged,
}: {
  skillId: string; files: SkillFile[]; canEdit: boolean; usedBy: number; protect: Protect; version?: number; onChanged?: () => void;
}) {
  const [open, setOpen] = useState("");
  const [folder, setFolder] = useState<keyof typeof FOLDERS>("references");
  const [removing, setRemoving] = useState("");
  const [working, setWorking] = useState(false);
  const [err, setErr] = useState("");
  const input = useRef<HTMLInputElement>(null);
  const change = canEdit && !version;

  async function run(work: () => Promise<unknown>) {
    setWorking(true);
    setErr("");
    try {
      await work();
      setRemoving("");
      onChanged?.();
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setWorking(false);
    }
  }
  function add(chosen: FileList | null) {
    if (!chosen?.length) return;
    const form = new FormData();
    form.append("folder", folder);
    for (const f of Array.from(chosen)) form.append("files", f);
    run(() => sendForm(`/skills/${skillId}/files`, form));
  }

  return (
    <div>
      {!files.length && (
        <p className="dim" style={{ marginTop: 0 }}>
          No files. {change && "Put long reference material in files instead of the instructions: an agent opens one only when the work calls for it."}
        </p>
      )}
      <ul className="sk-files">
        {files.map((f) => (
          <li key={f.path}>
            <div className="sk-file-row">
              <DocIcon size={14} />
              <button type="button" className="grow" onClick={() => setOpen(open === f.path ? "" : f.path)} aria-expanded={open === f.path}>{f.path}</button>
              <em>{sizeOf(f.size)}</em>
              {change && (
                removing === f.path ? (
                  <span className="sk-confirm">
                    <button className="btn btn-sm btn-danger" disabled={working} onClick={() => run(() => api(`/skills/${skillId}/files?${new URLSearchParams({ path: f.path })}`, { method: "DELETE" }))}>Remove</button>
                    <button className="btn btn-sm" onClick={() => setRemoving("")}>Keep</button>
                  </span>
                ) : (
                  <button className="icon-act" onClick={() => setRemoving(f.path)} title="Remove" aria-label={`Remove ${f.path}`}><TrashIcon size={13} /></button>
                )
              )}
            </div>
            {open === f.path && <FileText skillId={skillId} path={f.path} version={version} protect={protect} />}
          </li>
        ))}
      </ul>
      {files.some((f) => f.path.startsWith("scripts/")) && <p className="dim sk-small">Scripts are kept with the skill and are never run here.</p>}
      {err && <div className="error" role="alert">{err}</div>}
      {change && (
        <div className="sk-add-files">
          <select className="select-sm" value={folder} onChange={(e) => setFolder(e.target.value as keyof typeof FOLDERS)} aria-label="Folder">
            {Object.entries(FOLDERS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
          <button className="btn btn-sm" onClick={() => input.current?.click()} disabled={working}><UploadIcon size={13} /> {working ? "Saving…" : "Add files"}</button>
          <input ref={input} type="file" multiple hidden aria-label="Files to add" onChange={(e) => { add(e.target.files); e.target.value = ""; }} />
          <a className="sk-link" href={packageUrl(skillId)}>Download as a package (.zip)</a>
          <p className="dim sk-small">
            Adding or removing files makes a new version{usedBy ? `, which ${usedBy} ${usedBy === 1 ? "agent uses" : "agents use"} from the next run` : ""}. A file of the same name is replaced.
          </p>
        </div>
      )}
    </div>
  );
}

/* ---- versions --------------------------------------------------------------------- */

export function SkillVersions({
  skillId, versions, canEdit, usedBy, protect, onChanged,
}: {
  skillId: string; versions: SkillVersion[]; canEdit: boolean; usedBy: number; protect: Protect; onChanged: (note: string) => void;
}) {
  const [open, setOpen] = useState<{ version: number; description: string; instructions: string; files: SkillFile[] } | null>(null);
  const [asking, setAsking] = useState(0);
  const [working, setWorking] = useState(false);
  const [err, setErr] = useState("");
  const latest = versions[0]?.version;

  async function look(n: number) {
    if (open?.version === n) return setOpen(null);
    setErr("");
    try {
      setOpen((await api<any>(`/skills/${skillId}/versions/${n}`)).version);
    } catch (e) {
      setErr((e as Error).message);
    }
  }
  async function bringBack(n: number) {
    setWorking(true);
    setErr("");
    try {
      const j = await api<any>(`/skills/${skillId}/versions/${n}/restore`, { method: "POST" });
      setAsking(0);
      setOpen(null);
      onChanged(`Version ${n} of "${j.skill.label}" is back, as version ${j.skill.version}.`);
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setWorking(false);
    }
  }

  return (
    <div>
      {err && <div className="error" role="alert" style={{ marginBottom: 12 }}>{err}</div>}
      <ol className="sk-versions">
        {versions.map((v) => (
          <li key={v.version}>
            <div className="sk-version-row">
              <div className="grow">
                <b>Version {v.version}</b> {v.version === latest && <span className="sk-pill green">Latest</span>}
                {v.note && <p>{v.note}</p>}
                <span className="dim">
                  {v.author ?? "Agent Studio"} · {new Date(v.created_at).toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })}
                  {v.files > 0 && ` · ${v.files} ${v.files === 1 ? "file" : "files"}`}
                </span>
              </div>
              <button className="btn btn-sm" onClick={() => look(v.version)} aria-expanded={open?.version === v.version} aria-label={`View version ${v.version}`}><EyeIcon size={13} /> View</button>
              {canEdit && v.version !== latest && (
                <button className="btn btn-sm" onClick={() => setAsking(v.version)} aria-label={`Bring back version ${v.version}`}><RestoreIcon size={13} /> Bring back</button>
              )}
            </div>
            {asking === v.version && (
              <div className="sk-warn inline sk-ask">
                <span className="grow">
                  This makes a new version with what version {v.version} had.{usedBy ? ` ${usedBy} ${usedBy === 1 ? "agent uses" : "agents use"} it from the next run.` : ""} Nothing is lost.
                </span>
                <button className="btn btn-sm btn-primary" onClick={() => bringBack(v.version)} disabled={working}>{working ? "Working…" : "Bring it back"}</button>
                <button className="btn btn-sm" onClick={() => setAsking(0)} disabled={working}>Cancel</button>
              </div>
            )}
            {open?.version === v.version && (
              <div className="sk-version-text" {...protect}>
                <p><b>When an agent reaches for it:</b> {open.description || "No summary."}</p>
                <SkillMarkdown source={open.instructions} className="sk-md sm" />
                {open.files.length > 0 && <SkillFiles skillId={skillId} files={open.files} canEdit={false} usedBy={0} protect={protect} version={v.version} />}
              </div>
            )}
          </li>
        ))}
      </ol>
    </div>
  );
}
