import { useEffect, useId, useState, type ReactNode } from "react";
import { CheckIcon, CopyIcon, CrossIcon } from "./icons";

// Small parts the sign-on, account and platform pages share, in the app's own classes.

export function Notice({ children, onClose }: { children: ReactNode; onClose?: () => void }) {
  return (
    <div className="mb-notice" role="status">
      <CheckIcon size={13} /> <span className="grow">{children}</span>
      {onClose && (
        <button onClick={onClose} aria-label="Dismiss">
          <CrossIcon size={11} />
        </button>
      )}
    </div>
  );
}

export function Problem({ children }: { children: ReactNode }) {
  return children ? (
    <div className="error" role="alert" style={{ margin: "10px 0" }}>
      {children}
    </div>
  ) : null;
}

export function Skeleton() {
  return (
    <div className="mb-skel" aria-label="Loading">
      <span />
      <span />
    </div>
  );
}

/** Something to copy into another system, such as an address or a token. */
export function CopyLine({ value, label }: { value: string; label: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="mb-link">
      <code>{value}</code>
      <button
        type="button"
        className="btn btn-sm"
        aria-label={`Copy ${label}`}
        onClick={() =>
          navigator.clipboard?.writeText(value).then(() => {
            setCopied(true);
            setTimeout(() => setCopied(false), 1400);
          })
        }
      >
        {copied ? <CheckIcon size={12} /> : <CopyIcon size={12} />} {copied ? "Copied" : "Copy"}
      </button>
    </div>
  );
}

export function Toggle({ title, note, on, disabled, onChange }: {
  title: string;
  note: string;
  on: boolean;
  disabled?: boolean;
  onChange: (on: boolean) => void;
}) {
  return (
    <label className={`ab-toggle ${on ? "on" : ""}`}>
      <span className="ab-switch small">
        <input type="checkbox" aria-label={title} checked={on} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
        <span className="track" />
      </span>
      <span>
        <b>{title}</b>
        <span>{note}</span>
      </span>
    </label>
  );
}

export function Choices<T extends string>({ label, value, options, disabled, onChange }: {
  label: string;
  value: T;
  options: { value: T; title: string; note: string }[];
  disabled?: boolean;
  onChange: (v: T) => void;
}) {
  return (
    <div className="mb-role-pick" role="radiogroup" aria-label={label}>
      {options.map((o) => (
        <button
          key={o.value}
          type="button"
          role="radio"
          aria-checked={value === o.value}
          className={value === o.value ? "on" : ""}
          disabled={disabled}
          onClick={() => onChange(o.value)}
        >
          <span className="mb-radio" />
          <span className="grow">
            <b>{o.title}</b>
            <span>{o.note}</span>
          </span>
        </button>
      ))}
    </div>
  );
}

export function Field({ label, hint, children }: { label: string; hint?: ReactNode; children: ReactNode }) {
  return (
    <label className="id-field">
      <span className="eyebrow">{label}</span>
      {children}
      {hint && <small>{hint}</small>}
    </label>
  );
}

/** A question over the page. `onSend` runs when its button is pressed; Escape and the backdrop close it. */
export function Dialog({ kicker, title, children, send, busy, disabled, danger, error, onSend, onClose }: {
  kicker: string;
  title: string;
  children?: ReactNode;
  /** The button's words; leave it out for a dialog with only Done. */
  send?: string;
  busy?: boolean;
  disabled?: boolean;
  danger?: boolean;
  error?: string | null;
  onSend?: () => void;
  onClose: () => void;
}) {
  const id = useId();
  useEffect(() => {
    // With nothing to send it holds something shown once: only its button closes it.
    const esc = (e: KeyboardEvent) => e.key === "Escape" && !busy && send && onClose();
    window.addEventListener("keydown", esc);
    return () => window.removeEventListener("keydown", esc);
  }, [onClose, busy, send]);
  return (
    <div className="modal-back" onMouseDown={() => !busy && send && onClose()}>
      <form
        className="panel modal"
        style={{ width: "min(540px, 100%)" }}
        role="dialog"
        aria-modal="true"
        aria-labelledby={id}
        onMouseDown={(e) => e.stopPropagation()}
        onSubmit={(e) => {
          e.preventDefault();
          if (send && !busy && !disabled) onSend?.();
        }}
      >
        <div className="eyebrow">{kicker}</div>
        <h2 id={id} style={{ margin: "2px 0 8px", fontSize: 17 }}>
          {title}
        </h2>
        {children}
        <Problem>{error}</Problem>
        <div className="panel-foot">
          <span />
          <div style={{ display: "flex", gap: 8 }}>
            {send ? (
              <>
                <button type="button" className="btn" onClick={onClose} disabled={busy}>
                  Cancel
                </button>
                <button type="submit" className={`btn ${danger ? "btn-danger-solid" : "btn-primary"}`} disabled={busy || disabled}>
                  {busy ? "Working…" : send}
                </button>
              </>
            ) : (
              <button type="button" className="btn btn-primary" onClick={onClose}>
                Done
              </button>
            )}
          </div>
        </div>
      </form>
    </div>
  );
}

/** "acme.com, acme.co.uk" or one per line, as a list. */
export const domainList = (text: string) => text.split(/[\s,;]+/).filter(Boolean);
/** One per line: names of groups may have commas and spaces in them. */
export const lineList = (text: string) => text.split("\n").map((l) => l.trim()).filter(Boolean);
