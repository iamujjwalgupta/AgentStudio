"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { sameValue, type BriefOption } from "@/lib/brief-fields";

/**
 * Chooses one or more values from one of the workspace's lists (Admin › Brief
 * fields). The chosen values show as chips; the rest open in a searchable list,
 * with the values this agent's own use cases suggest at the top. Only listed
 * values can be added. One the list no longer has stays on the agent, marked,
 * until someone removes it.
 */
export default function OptionPicker({
  id,
  plural,
  values,
  options,
  suggested = [],
  empty,
  onChange,
}: {
  id: string;
  /** e.g. "personas", for the placeholder and the list headings. */
  plural: string;
  values: string[];
  options: BriefOption[];
  /** Values to offer first, e.g. the other values in this agent's source use cases. */
  suggested?: string[];
  /** Shown instead of the picker when the list is empty and nothing is chosen. */
  empty: string;
  onChange: (v: string[]) => void;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const wrap = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const list = useRef<HTMLUListElement>(null);

  useEffect(() => {
    if (!open) return;
    const away = (e: MouseEvent) => {
      if (!wrap.current?.contains(e.target as Node)) close();
    };
    document.addEventListener("mousedown", away);
    return () => document.removeEventListener("mousedown", away);
  }, [open]);

  const listed = (v: string) => options.some((o) => sameValue(o.value, v));
  const text = (o: BriefOption) => o.label ?? o.value;
  const labelOf = (v: string) => options.find((o) => sameValue(o.value, v))?.label ?? v;
  const needle = query.trim().toLowerCase();
  const { sugg, rest } = useMemo(() => {
    const avail = options.filter((o) => !values.some((v) => sameValue(v, o.value)) && (!needle || text(o).toLowerCase().includes(needle)));
    const isSugg = (o: BriefOption) => suggested.some((s) => sameValue(s, o.value));
    return { sugg: avail.filter(isSugg), rest: avail.filter((o) => !isSugg(o)) };
  }, [options, values, suggested, needle]);
  const flat = [...sugg, ...rest];
  const remaining = options.filter((o) => !values.some((v) => sameValue(v, o.value))).length;
  const suggestedLeft = options.filter((o) => suggested.some((s) => sameValue(s, o.value)) && !values.some((v) => sameValue(v, o.value))).length;

  function close() {
    setOpen(false);
    setQuery("");
    setActive(0);
  }
  function add(o: BriefOption) {
    onChange([...values, o.value]);
    setQuery("");
    setActive(0);
    input.current?.focus();
  }
  function move(to: number) {
    const n = Math.max(0, Math.min(flat.length - 1, to));
    setActive(n);
    list.current?.querySelector(`[data-i="${n}"]`)?.scrollIntoView({ block: "nearest" });
  }

  if (!options.length && !values.length) return <p className="ab-field-note">{empty}</p>;

  const mark = (v: string) => {
    if (!needle) return v;
    const i = v.toLowerCase().indexOf(needle);
    return i < 0 ? v : (
      <>
        {v.slice(0, i)}
        <mark>{v.slice(i, i + needle.length)}</mark>
        {v.slice(i + needle.length)}
      </>
    );
  };
  const item = (o: BriefOption, i: number) => (
    <li
      key={o.id}
      id={`op-${id}-${i}`}
      data-i={i}
      role="option"
      aria-selected={i === active}
      className={`op-opt${i === active ? " on" : ""}`}
      onMouseDown={(e) => {
        e.preventDefault();
        add(o);
      }}
      onMouseEnter={() => setActive(i)}
    >
      <span className="op-plus" aria-hidden="true">+</span>
      <span className="op-text">{mark(text(o))}</span>
    </li>
  );

  return (
    <div className="op" ref={wrap}>
      <div
        className={`op-field${open ? " open" : ""}`}
        onMouseDown={(e) => {
          if (e.target === e.currentTarget) {
            e.preventDefault();
            setOpen(true);
            input.current?.focus();
          }
        }}
      >
        {values.map((v) => (
          <span key={v} className={`ab-tag${listed(v) ? "" : " ab-tag-stale"}`} title={listed(v) ? labelOf(v) : "Not in this list any more"}>
            <span className="op-chip-text">{labelOf(v)}</span>
            <button type="button" onClick={() => onChange(values.filter((x) => x !== v))} aria-label={`Remove ${labelOf(v)}`}>×</button>
          </span>
        ))}
        {remaining > 0 && (
          <input
            ref={input}
            className="op-input"
            role="combobox"
            aria-expanded={open}
            aria-controls={`op-${id}-list`}
            aria-activedescendant={open && flat.length ? `op-${id}-${active}` : undefined}
            aria-autocomplete="list"
            value={query}
            placeholder={values.length ? `Add another${suggestedLeft ? ` · ${suggestedLeft} suggested` : ""}…` : `Choose ${plural}…`}
            onFocus={() => setOpen(true)}
            onChange={(e) => {
              setQuery(e.target.value);
              setOpen(true);
              setActive(0);
            }}
            onKeyDown={(e) => {
              if (e.key === "ArrowDown") {
                e.preventDefault();
                open ? move(active + 1) : setOpen(true);
              } else if (e.key === "ArrowUp") {
                e.preventDefault();
                move(active - 1);
              } else if (e.key === "Enter") {
                e.preventDefault();
                if (open && flat[active]) add(flat[active]);
              } else if (e.key === "Escape") {
                close();
              } else if (e.key === "Backspace" && !query && values.length) {
                onChange(values.slice(0, -1));
              }
            }}
          />
        )}
        {remaining > 0 && (
          <button
            type="button"
            className="op-caret"
            tabIndex={-1}
            aria-label={open ? "Close the list" : "Open the list"}
            onMouseDown={(e) => {
              e.preventDefault();
              if (open) close();
              else {
                setOpen(true);
                input.current?.focus();
              }
            }}
          >
            <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true">
              <path d="M2.5 4.5 6 8l3.5-3.5" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
          </button>
        )}
      </div>

      {open && remaining > 0 && (
        <div className="op-pop">
          <ul ref={list} id={`op-${id}-list`} role="listbox" aria-label={plural}>
            {sugg.length > 0 && (
              <li className="op-group" role="presentation">
                Suggested for this agent <span>{sugg.length}</span>
              </li>
            )}
            {sugg.map((o, i) => item(o, i))}
            {rest.length > 0 && (
              <li className="op-group" role="presentation">
                {sugg.length ? `All ${plural}` : needle ? "Matches" : `All ${plural}`} <span>{rest.length}</span>
              </li>
            )}
            {rest.map((o, i) => item(o, sugg.length + i))}
            {!flat.length && (
              <li className="op-empty" role="presentation">
                Nothing matches “{query}”. An admin can add it under Admin › Config.
              </li>
            )}
          </ul>
        </div>
      )}
    </div>
  );
}
