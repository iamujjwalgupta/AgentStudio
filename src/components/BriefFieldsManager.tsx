"use client";

import { useEffect, useMemo, useState } from "react";
import { ARCHETYPES, type Archetype } from "@/lib/types";
import { BRIEF_FIELDS, emptyOptions, type BriefFieldId, type BriefOption, type BriefOptions } from "@/lib/brief-fields";

/**
 * Admin > Config: the values the Brief step offers for Personas, Archetype,
 * Value Chain, Industry, Function and Sub-Function. Editing a value renames it
 * on every agent that uses it too. Removing one takes it off the list only;
 * agents already using it keep it.
 */
export default function BriefFieldsManager() {
  const [options, setOptions] = useState<BriefOptions>(emptyOptions());
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [field, setField] = useState<BriefFieldId>("persona");
  const [filter, setFilter] = useState("");
  const [draft, setDraft] = useState("");
  const [behaviour, setBehaviour] = useState<Archetype>("analyst");
  const [busy, setBusy] = useState("");
  const [removing, setRemoving] = useState<BriefOption | null>(null);
  const [editing, setEditing] = useState<{ id: string; draft: string } | null>(null);

  useEffect(() => {
    fetch("/api/brief-options", { cache: "no-store" })
      .then(async (r) => {
        const j = await r.json();
        if (!r.ok) throw new Error(j.error || "The lists could not be loaded.");
        setOptions(j.options);
      })
      .catch((e) => setError(e.message))
      .finally(() => setLoading(false));
  }, []);

  const def = BRIEF_FIELDS.find((f) => f.id === field)!;
  const list = useMemo(() => {
    const n = filter.trim().toLowerCase();
    return options[field].filter((o) => !n || o.value.toLowerCase().includes(n));
  }, [options, field, filter]);

  const add = async () => {
    const value = draft.trim();
    if (!value) return;
    setBusy("add");
    setError("");
    setNotice("");
    try {
      const r = await fetch("/api/brief-options", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ field, value, behaviour }),
      });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error || "The value could not be added.");
      setOptions((o) => ({ ...o, [field]: [...o[field], j.option].sort((a, b) => a.value.localeCompare(b.value)) }));
      setDraft("");
      setNotice(`Added “${j.option.value}” to ${def.label}.`);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy("");
    }
  };

  const remove = async (o: BriefOption) => {
    setBusy(o.id);
    setError("");
    setNotice("");
    try {
      const r = await fetch(`/api/brief-options/${o.id}`, { method: "DELETE" });
      const j = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(j.error || "The value could not be removed.");
      setOptions((x) => ({ ...x, [field]: x[field].filter((y) => y.id !== o.id) }));
      setNotice(`Removed “${o.value}” from ${def.label}.${o.agents ? ` The ${o.agents} ${o.agents === 1 ? "agent" : "agents"} using it keep it.` : ""}`);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy("");
      setRemoving(null);
    }
  };

  const rename = async (o: BriefOption, draft: string) => {
    const value = draft.trim();
    if (!value || value === o.value) {
      setEditing(null);
      return;
    }
    setBusy(o.id);
    setError("");
    setNotice("");
    try {
      const r = await fetch(`/api/brief-options/${o.id}`, {
        method: "PATCH",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ value }),
      });
      const j = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(j.error || "The value could not be changed.");
      setOptions((x) => ({
        ...x,
        [field]: x[field].map((y) => (y.id === o.id ? { ...y, value: j.value } : y)).sort((a, b) => a.value.localeCompare(b.value)),
      }));
      setEditing(null);
      setNotice(
        `Renamed “${o.value}” to “${j.value}”.` +
          (j.agents ? ` ${j.agents} ${j.agents === 1 ? "agent was" : "agents were"} updated to match.` : ""),
      );
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy("");
    }
  };

  const setRun = async (o: BriefOption, b: Archetype) => {
    setBusy(o.id);
    setError("");
    try {
      const r = await fetch(`/api/brief-options/${o.id}`, {
        method: "PATCH",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ behaviour: b }),
      });
      const j = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(j.error || "The behaviour could not be changed.");
      setOptions((x) => ({ ...x, archetype: x.archetype.map((y) => (y.id === o.id ? { ...y, behaviour: b } : y)) }));
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy("");
    }
  };

  return (
    <div className="page bf">
      <header className="page-head">
        <div>
          <div className="eyebrow">Workspace</div>
          <h1>Config</h1>
          <p className="sub" style={{ maxWidth: "none" }}>
            The choices people get for an agent's Personas, Archetype, Value Chain, Industry, Function and Sub-Function in its Brief.
          </p>
        </div>
      </header>

      {error && <div className="error">{error}</div>}
      {notice && <div className="ok-note" role="status">{notice}</div>}

      <nav className="bf-fields" aria-label="Fields">
        {BRIEF_FIELDS.map((f) => (
          <button
            key={f.id}
            className={`chip${field === f.id ? " on" : ""}`}
            onClick={() => {
              setField(f.id);
              setFilter("");
              setDraft("");
              setEditing(null);
            }}
            aria-current={field === f.id}
          >
            {f.label}
            <span className="al-n">{options[f.id].length}</span>
          </button>
        ))}
      </nav>

      <section className="bf-card">
        <div className="bf-head">
          <div>
            <h2>{def.label}</h2>
            <p className="al-small dim">{def.blurb}. {def.multi ? "An agent can have several." : "An agent has one."}</p>
          </div>
          <input className="input bf-filter" placeholder={`Find in ${def.plural}…`} value={filter} onChange={(e) => setFilter(e.target.value)} />
        </div>

        <form
          className="bf-add"
          onSubmit={(e) => {
            e.preventDefault();
            add();
          }}
        >
          <input className="input" placeholder={`New ${def.label.toLowerCase().replace(/s$/, "")}`} value={draft} onChange={(e) => setDraft(e.target.value)} maxLength={200} />
          {field === "archetype" && (
            <select className="input bf-run" value={behaviour} onChange={(e) => setBehaviour(e.target.value as Archetype)} aria-label="Runs as">
              {ARCHETYPES.map((a) => (
                <option key={a.id} value={a.id}>Runs as {a.label}</option>
              ))}
            </select>
          )}
          <button className="btn btn-primary" disabled={!draft.trim() || busy === "add"}>
            {busy === "add" && <span className="spin" />}Add
          </button>
        </form>

        {loading ? (
          <p className="al-small dim">Loading…</p>
        ) : list.length === 0 ? (
          <p className="al-small dim bf-empty">
            {options[field].length ? "Nothing matches." : `No ${def.plural} yet. Until there are, the Brief step has nothing to offer for this field.`}
          </p>
        ) : (
          <ul className="bf-list">
            {list.map((o) => (
              <li key={o.id} className={editing?.id === o.id ? "editing" : ""}>
                {editing?.id === o.id ? (
                  <form
                    className="bf-edit"
                    onSubmit={(e) => {
                      e.preventDefault();
                      rename(o, editing.draft);
                    }}
                  >
                    <input
                      className="input"
                      autoFocus
                      value={editing.draft}
                      maxLength={200}
                      aria-label={`New name for ${o.value}`}
                      onChange={(e) => setEditing({ id: o.id, draft: e.target.value })}
                      onKeyDown={(e) => e.key === "Escape" && setEditing(null)}
                    />
                    <button className="btn btn-primary btn-sm" disabled={!editing.draft.trim() || busy === o.id}>
                      {busy === o.id && <span className="spin" />}Save
                    </button>
                    <button type="button" className="btn btn-sm" onClick={() => setEditing(null)}>Cancel</button>
                  </form>
                ) : (
                  <span className="bf-value">{o.value}</span>
                )}
                {editing?.id === o.id && o.agents ? (
                  <span className="al-small dim">{`Also renames it on ${o.agents} ${o.agents === 1 ? "agent" : "agents"}`}</span>
                ) : editing?.id !== o.id ? (
                  <span className="al-small dim">{o.agents ? `${o.agents} ${o.agents === 1 ? "agent" : "agents"}` : "unused"}</span>
                ) : null}
                {field === "archetype" && (
                  <select
                    className="input bf-run"
                    value={o.behaviour ?? "analyst"}
                    disabled={busy === o.id}
                    onChange={(e) => setRun(o, e.target.value as Archetype)}
                    aria-label={`How ${o.value} agents run`}
                  >
                    {ARCHETYPES.map((a) => (
                      <option key={a.id} value={a.id}>Runs as {a.label}</option>
                    ))}
                  </select>
                )}
                {editing?.id !== o.id && (
                  <>
                    <button
                      className="icon-act"
                      onClick={() => setEditing({ id: o.id, draft: o.value })}
                      disabled={busy === o.id}
                      aria-label={`Edit ${o.value}`}
                      title="Edit"
                    >
                      <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                        <path d="M11.2 2.3a1.6 1.6 0 0 1 2.3 2.3L5.4 12.7l-3 .8.8-3z" />
                      </svg>
                    </button>
                    <button className="icon-act" onClick={() => setRemoving(o)} disabled={busy === o.id} aria-label={`Remove ${o.value}`} title="Remove from the list">
                      ✕
                    </button>
                  </>
                )}
              </li>
            ))}
          </ul>
        )}
      </section>

      {removing && (
        <div className="modal-back" onMouseDown={() => setRemoving(null)}>
          <div className="panel modal" role="dialog" aria-modal="true" aria-labelledby="bf-rm" onMouseDown={(e) => e.stopPropagation()}>
            <h2 id="bf-rm" style={{ margin: "0 0 8px", fontSize: 17 }}>Remove “{removing.value}”?</h2>
            <p className="al-small">
              It will no longer be offered in the Brief.{" "}
              {removing.agents
                ? `The ${removing.agents} ${removing.agents === 1 ? "agent" : "agents"} already using it keep it until someone changes their Brief.`
                : "No agent uses it."}
            </p>
            <div style={{ display: "flex", gap: 8, justifyContent: "flex-end", marginTop: 14 }}>
              <button className="btn" onClick={() => setRemoving(null)}>Cancel</button>
              <button className="btn btn-danger" onClick={() => remove(removing)} disabled={busy === removing.id}>
                {busy === removing.id && <span className="spin" />}Remove
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
