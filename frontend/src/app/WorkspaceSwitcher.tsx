import { useEffect, useRef, useState, type FormEvent } from "react";
import { useNavigate } from "react-router-dom";
import type { Me, Membership } from "@/api/client";
import { startSso } from "@/api/identity";
import { useWorkspace } from "@/api/queries";
import { HERE, offsetText } from "@/lib/time";

const roleText = (m: Membership) => (m.is_owner ? "Owner" : m.role ? m.role[0]!.toUpperCase() + m.role.slice(1) : "Member");
const underName = (m: Membership) =>
  m.blocked === "suspended" ? "Suspended" : m.blocked === "sso" ? "Opens with its own sign-in" : roleText(m);
const mark = (name: string) => name.trim()[0]?.toUpperCase() || "W";

/**
 * The workspace you are looking at, and your role in it. The card opens a menu of
 * every workspace you belong to, and is where admins start another one. A port of
 * the Next.js app's WorkspaceSwitcher, with the same classes (styles/rail.css).
 */
export function WorkspaceSwitcher({ me }: { me: Me }) {
  const navigate = useNavigate();
  const workspace = useWorkspace();
  const [open, setOpen] = useState(false);
  const [creating, setCreating] = useState(false);
  const [name, setName] = useState("");
  const [kind, setKind] = useState<"" | "switch" | "create">("");
  const root = useRef<HTMLDivElement>(null);
  const canCreate = me.permissions.includes("create_workspace");
  const active = me.memberships.find((m) => m.org_id === me.org_id) ?? me.memberships[0];
  const manages = me.is_owner || me.role === "admin";
  const busy = workspace.isPending ? kind : "";
  const err = workspace.isError ? workspace.error.message : null;

  const close = () => {
    setOpen(false);
    setCreating(false);
    setName("");
    workspace.reset();
  };

  useEffect(() => {
    if (!open) return;
    const onDown = (e: PointerEvent) => !root.current?.contains(e.target as Node) && close();
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && close();
    document.addEventListener("pointerdown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("pointerdown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  if (!active) return null;

  const go = (change: { orgId: string } | { name: string }, k: "switch" | "create") => {
    setKind(k);
    workspace.mutate(change, {
      onSuccess: () => {
        close();
        navigate("/");
      },
    });
  };
  const switchTo = (m: Membership) =>
    m.org_id === me.org_id ? close() : m.blocked === "sso" && m.sso ? startSso(m.sso) : go({ orgId: m.org_id }, "switch");
  const create = (e: FormEvent) => {
    e.preventDefault();
    if (name.trim()) go({ name: name.trim() }, "create");
  };

  return (
    <div className="ws-switch rl-ws-wrap" ref={root}>
      <button
        type="button"
        className={`rl-ws many${busy ? " busy" : ""}${open ? " open" : ""}`}
        onClick={() => (open ? close() : setOpen(true))}
        aria-haspopup="menu"
        aria-expanded={open}
        title="Switch or create a workspace"
      >
        <span className="rl-ws-mark" aria-hidden="true">
          {mark(active.org_name)}
        </span>
        <span className="rl-ws-text">
          <b>{active.org_name}</b>
          <span>
            {busy === "switch"
              ? "Switching…"
              : `${roleText(active)}${me.memberships.length > 1 ? ` · ${me.memberships.length} workspaces` : ""}`}
          </span>
        </span>
        <svg className="rl-ws-chev" width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M5 6l3-3 3 3M5 10l3 3 3-3" />
        </svg>
      </button>
      {open && (
        <div className="rl-ws-menu" role="menu" aria-label="Workspaces">
          <div className="rl-ws-menu-head">Your workspaces</div>
          {me.memberships.map((m) => (
            <button
              key={m.org_id}
              type="button"
              role="menuitemradio"
              aria-checked={m.org_id === me.org_id}
              className={`rl-ws-item${m.org_id === me.org_id ? " on" : ""}`}
              disabled={Boolean(busy) || m.blocked === "suspended"}
              onClick={() => switchTo(m)}
            >
              <span className="rl-ws-mark" aria-hidden="true">
                {mark(m.org_name)}
              </span>
              <span className="rl-ws-item-text">
                <b>{m.org_name}</b>
                <span>{underName(m)}</span>
              </span>
              {m.org_id === me.org_id && (
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                  <path d="M5 12.5l4.5 4.5L19 7.5" />
                </svg>
              )}
            </button>
          ))}
          <div className="rl-ws-sep" />
          {!canCreate ? (
            <p className="rl-ws-note">{me.limited
                ? "You came through this workspace's own sign-in, which opens this one only."
                : manages
                  ? "Your platform administrator creates the workspaces here."
                  : "Only workspace admins can create a workspace."}</p>
          ) : creating ? (
            <form className="rl-ws-new" onSubmit={create}>
              <label htmlFor="rl-ws-name">New workspace name</label>
              <input
                id="rl-ws-name"
                autoFocus
                value={name}
                maxLength={80}
                placeholder="e.g. Acme Finance"
                onChange={(e) => setName(e.target.value)}
                disabled={busy === "create"}
              />
              <p>
                You&apos;ll be its owner and can invite people from Members. It starts in your time zone ({offsetText(HERE)}), which you can change
                under Time zone.
              </p>
              {err && (
                <div className="rl-ws-err" role="alert">
                  {err}
                </div>
              )}
              <div className="rl-ws-new-actions">
                <button
                  type="button"
                  className="btn"
                  onClick={() => {
                    setCreating(false);
                    workspace.reset();
                  }}
                  disabled={busy === "create"}
                >
                  Cancel
                </button>
                <button type="submit" className="btn btn-primary" disabled={!name.trim() || busy === "create"}>
                  {busy === "create" ? "Creating…" : "Create"}
                </button>
              </div>
            </form>
          ) : (
            <>
              {err && (
                <div className="rl-ws-err" role="alert">
                  {err}
                </div>
              )}
              <button
                type="button"
                role="menuitem"
                className="rl-ws-item rl-ws-add"
                onClick={() => {
                  setCreating(true);
                  workspace.reset();
                }}
                disabled={Boolean(busy)}
              >
                <span className="rl-ws-plus" aria-hidden="true">
                  +
                </span>
                <span className="rl-ws-item-text">
                  <b>New workspace</b>
                </span>
              </button>
            </>
          )}
        </div>
      )}
    </div>
  );
}
