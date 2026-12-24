import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import type { Connection, ConnectionType, ConnectionTypes, LastTest } from "@/api/client";
import {
  useConnectionActivity,
  useConnections,
  useConnectionTypes,
  useRemoveConnection,
  useSaveConnection,
  useSetWorkspaceAiKey,
  useTestConnection,
  useWorkspaceAiKey,
} from "@/api/queries";
import { useCurrentUser } from "@/app/RequireAuth";
import { KindIcon } from "@/components/ConnectorIcons";
import { AlertIcon, CheckIcon, ClockIcon, CrossIcon, GridIcon, ListIcon, PencilIcon, SearchIcon, TrashIcon } from "@/components/icons";
import { McpServerPanel } from "@/components/McpServerPanel";
import { HEALTH_LABEL, type Health, asked, healthOf, problemOf, whereOf } from "@/lib/connections";
import { hasTools, SIGN_IN_RESULT } from "@/lib/mcp";
import { Time } from "@/components/Time";

/**
 * Connections: the systems agents reach through their actions, and the model keys
 * that run them. The Next.js app's ConnectionsManager. Credentials are encrypted and
 * never come back; the workspace AI key card is for the owner and admins.
 */

const VIEW_KEY = "agent-studio.connections.view";

export function ConnectionsPage() {
  const me = useCurrentUser();
  const mayManage = me.permissions.includes("manage_connections");
  const kinds = useConnectionTypes();
  const conns = useConnections();
  const tester = useTestConnection();
  const [params, setParams] = useSearchParams();
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState<"all" | Health | "unused">("all");
  const [view, setView] = useState<"cards" | "table">(() => {
    try {
      const v = localStorage.getItem(VIEW_KEY);
      return v === "table" ? "table" : "cards";
    } catch {
      return "cards";
    }
  });
  const [selected, setSelected] = useState<string | null>(null);
  const [testing, setTesting] = useState<Record<string, boolean>>({});
  const [catalogOpen, setCatalogOpen] = useState(false);
  const [form, setForm] = useState<{ type: ConnectionType; conn: Connection | null } | null>(null);
  const [removing, setRemoving] = useState<Connection | null>(null);

  const types = kinds.data;
  const typeOf = (kind: string) => types?.types.find((t) => t.kind === kind);
  const single = (kind: string) => !!types?.single.includes(kind);
  const list = useMemo(() => conns.data ?? [], [conns.data]);

  const chooseView = (v: "cards" | "table") => {
    setView(v);
    try {
      localStorage.setItem(VIEW_KEY, v);
    } catch {
      /* fine for this visit */
    }
  };

  // /connections?add=jira, from the builder's "Add a Jira connection" or Usage's "Add the key". Opened once.
  const addHandled = useRef(false);
  useEffect(() => {
    const kind = params.get("add");
    const t = kind ? types?.types.find((x) => x.kind === kind) : undefined;
    if (t && conns.data && !addHandled.current) {
      addHandled.current = true;
      const existing = single(t.kind) ? (conns.data.find((c) => c.kind === t.kind) ?? null) : null;
      if (mayManage) setForm({ type: t, conn: existing });
      setParams({}, { replace: true });
    }
  }, [params, types, conns.data, setParams]);

  // /connections?open=<id>&signin=done: back from an MCP server's sign-in page.
  const [signIn, setSignIn] = useState<{ id: string | null; ok: boolean; text: string } | null>(null);
  useEffect(() => {
    const open = params.get("open");
    const result = params.get("signin");
    if (!open && !result) return;
    const said = result ? SIGN_IN_RESULT[result] : undefined;
    if (said) setSignIn({ id: open, ...said });
    if (open) setSelected(open);
    setParams({}, { replace: true });
  }, [params, setParams]);

  function test(c: { id: string }) {
    setTesting((t) => ({ ...t, [c.id]: true }));
    tester.mutate(c.id, { onSettled: () => setTesting((t) => ({ ...t, [c.id]: false })) });
  }

  const stats = useMemo(() => {
    const agents = new Set(list.flatMap((c) => c.used_by.map((a) => a.id)));
    const weekAgo = Date.now() - 7 * 864e5;
    const health = (c: Connection) => healthOf(c, types?.types.find((t) => t.kind === c.kind));
    return {
      total: list.length,
      ready: list.filter((c) => health(c) === "ready").length,
      attention: list.filter((c) => health(c) !== "ready").length,
      agents: agents.size,
      tested: list.filter((c) => c.config?.lastTest?.at && new Date(c.config.lastTest.at).getTime() > weekAgo).length,
    };
  }, [list, types]);

  if (kinds.isError || conns.isError)
    return (
      <div className="page">
        <div className="error" role="alert">
          {(kinds.error ?? conns.error)?.message || "Connections could not be loaded."}
        </div>
      </div>
    );
  if (!types)
    return (
      <div className="page">
        <div className="note">Loading connections…</div>
      </div>
    );

  const q = query.trim().toLowerCase();
  const shown = list.filter((c) => {
    const t = typeOf(c.kind);
    const h = healthOf(c, t);
    if (status === "unused" && (c.used_by.length || t?.group === "model")) return false;
    if (status !== "all" && status !== "unused" && h !== status && !(status === "attention" && h === "failing")) return false;
    if (q && ![c.name, t?.label ?? c.kind, whereOf(c)].some((s) => s.toLowerCase().includes(q))) return false;
    return true;
  });
  const groups = types.groups
    .map((g) => ({ ...g, conns: shown.filter((c) => typeOf(c.kind)?.group === g.id) }))
    .filter((g) => g.conns.length);
  const stray = shown.filter((c) => !typeOf(c.kind));
  const modelKinds = types.types.filter((t) => t.group === "model").map((t) => t.kind);
  const hasModelKey = list.some((c) => modelKinds.includes(c.kind) && (c.has_secret || c.kind === "openai_compatible"));
  const current = list.find((c) => c.id === selected) ?? null;

  const card = (c: Connection) => {
    const t = typeOf(c.kind);
    const h = healthOf(c, t);
    const lt = c.config?.lastTest as LastTest | undefined;
    return (
      <button key={c.id} type="button" className={`cx-card ${h}`} onClick={() => setSelected(c.id)}>
        <div className="cx-card-top">
          <span className="cx-ic">
            <KindIcon kind={c.kind} size={24} />
          </span>
          <span className="cx-name">
            <b>{c.name}</b>
            <span>{t?.label ?? c.kind}</span>
          </span>
          <span className={`cx-status ${h}`}>{HEALTH_LABEL[h]}</span>
        </div>
        {whereOf(c) && <div className="cx-where mono">{whereOf(c)}</div>}
        {h === "attention" && (
          <div className="cx-problem">
            <AlertIcon size={12} /> {problemOf(c, t)}
          </div>
        )}
        <div className="cx-card-foot">
          <span>
            {t?.group === "model"
              ? "Workspace model key"
              : c.used_by.length
                ? `${c.used_by.length} ${c.used_by.length === 1 ? "agent" : "agents"}`
                : "No agents yet"}
          </span>
          <span className={lt ? (lt.ok ? "ok" : "bad") : ""}>
            {testing[c.id] ? (
              "Testing…"
            ) : lt ? (
              <>
                <ClockIcon size={11} /> {lt.ok ? "Worked" : "Failed"} <Time at={lt.at} as="ago" />
              </>
            ) : (
              "Never tested"
            )}
          </span>
        </div>
      </button>
    );
  };

  return (
    <div className="page cx">
      <header className="page-head">
        <div>
          <div className="eyebrow">Workspace</div>
          <h1>Connections</h1>
          <p className="sub" style={{ maxWidth: "none" }}>
            The systems agents reach through their actions, and the model keys that run them. Credentials are encrypted and
            never shown to agents.
          </p>
        </div>
        {mayManage && (
          <button className="btn btn-primary" onClick={() => setCatalogOpen(true)}>
            + Add connection
          </button>
        )}
      </header>

      {signIn && !signIn.id && (
        <div className={signIn.ok ? "note" : "error"} role="status" style={{ marginBottom: 14 }}>
          {signIn.text}
        </div>
      )}
      {!mayManage && (
        <p className="note" role="note">
          The workspace owner and admins add and change connections. You can attach them to your agents and test them.
        </p>
      )}

      {me.can_manage_members && conns.data && <WorkspaceKeyCard />}
      {conns.data && !hasModelKey && (
        <div className="cx-alert" role="status">
          <AlertIcon />
          <span className="grow">
            No AI model key yet: agents cannot run until one is added. Gemini is the default; Anthropic, OpenAI and others can
            be added too.
          </span>
          {mayManage && (
            <button className="btn btn-primary" onClick={() => setForm({ type: typeOf("gemini")!, conn: null })}>
              Add the key
            </button>
          )}
        </div>
      )}

      <div className="cx-stats" role="group" aria-label="Connections at a glance">
        <button type="button" className={`cx-stat ${status === "all" ? "on" : ""}`} onClick={() => setStatus("all")}>
          <span className="v">{stats.total}</span>
          <span className="l">Connections</span>
        </button>
        <button
          type="button"
          className={`cx-stat ok ${status === "ready" ? "on" : ""}`}
          onClick={() => setStatus(status === "ready" ? "all" : "ready")}
        >
          <span className="v">{stats.ready}</span>
          <span className="l">Ready</span>
        </button>
        <button
          type="button"
          className={`cx-stat warn ${status === "attention" ? "on" : ""}`}
          onClick={() => setStatus(status === "attention" ? "all" : "attention")}
        >
          <span className="v">{stats.attention}</span>
          <span className="l">Need attention</span>
        </button>
        <div className="cx-stat static">
          <span className="v">{stats.agents}</span>
          <span className="l">Agents relying on them</span>
        </div>
        <div className="cx-stat static">
          <span className="v">
            {stats.tested}
            <small>/{stats.total}</small>
          </span>
          <span className="l">Tested in the last 7 days</span>
        </div>
      </div>

      <div className="cx-toolbar">
        <label className="cx-search">
          <SearchIcon size={14} />
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search by name, type or address"
            aria-label="Search connections"
          />
        </label>
        <div className="cx-chips">
          {(["all", "ready", "attention", "unused"] as const).map((s) => (
            <button key={s} type="button" className={`chip ${status === s ? "on" : ""}`} onClick={() => setStatus(s)}>
              {s === "all" ? "All" : s === "ready" ? "Ready" : s === "attention" ? "Needs attention" : "Unused"}
            </button>
          ))}
        </div>
        <div className="seg cx-view" role="group" aria-label="Layout">
          <button className={`seg-opt ${view === "cards" ? "on" : ""}`} onClick={() => chooseView("cards")} aria-label="Cards" title="Cards">
            <GridIcon size={15} />
          </button>
          <button className={`seg-opt ${view === "table" ? "on" : ""}`} onClick={() => chooseView("table")} aria-label="Table" title="Table">
            <ListIcon size={15} />
          </button>
        </div>
      </div>

      {conns.isPending ? (
        <div className="note">Loading connections…</div>
      ) : list.length === 0 ? (
        <div className="cx-empty">
          <b>No connections yet</b>
          <span>Add an AI model key first (Gemini is the default), then the systems your agents need.</span>
          {mayManage && (
            <button className="btn btn-primary" onClick={() => setCatalogOpen(true)}>
              + Add connection
            </button>
          )}
        </div>
      ) : shown.length === 0 ? (
        <div className="note">
          No connections match.{" "}
          <button
            className="link-btn"
            onClick={() => {
              setQuery("");
              setStatus("all");
            }}
          >
            Clear filters
          </button>
        </div>
      ) : view === "table" ? (
        <div className="cx-table" role="table" aria-label="Connections">
          <div className="cx-tr head" role="row">
            <span>Connection</span>
            <span>Address</span>
            <span>Status</span>
            <span>Agents</span>
            <span>Last tested</span>
            <span>Added</span>
          </div>
          {shown.map((c) => {
            const t = typeOf(c.kind);
            const h = healthOf(c, t);
            const lt = c.config?.lastTest as LastTest | undefined;
            return (
              <button key={c.id} type="button" className="cx-tr" role="row" onClick={() => setSelected(c.id)}>
                <span className="cx-tname">
                  <span className="cx-ic sm">
                    <KindIcon kind={c.kind} size={18} />
                  </span>
                  <span>
                    <b>{c.name}</b>
                    <span>{t?.label ?? c.kind}</span>
                  </span>
                </span>
                <span className="mono dim cx-trunc">{whereOf(c) || "—"}</span>
                <span>
                  <span className={`cx-status ${h}`}>{HEALTH_LABEL[h]}</span>
                </span>
                <span>{t?.group === "model" ? "—" : c.used_by.length}</span>
                <span className={lt ? (lt.ok ? "cx-ok" : "cx-bad") : "dim"}>
                  {lt ? <>{lt.ok ? "Worked" : "Failed"} <Time at={lt.at} as="ago" /></> : "Never"}
                </span>
                <span className="dim">
                  {c.created_by_name ? `${c.created_by_name} · ` : ""}
                  <Time at={c.created_at} as="ago" />
                </span>
              </button>
            );
          })}
        </div>
      ) : (
        <>
          {groups.map((g) => (
            <section key={g.id} className="cx-group" aria-label={g.title}>
              <div className="cx-group-head">
                <b>{g.title}</b>
                <span>{g.note}</span>
                <em>{g.conns.length}</em>
              </div>
              <div className="cx-cards">{g.conns.map(card)}</div>
            </section>
          ))}
          {stray.length > 0 && (
            <section className="cx-group" aria-label="Not usable by agents">
              <div className="cx-group-head">
                <b>Not usable by agents</b>
                <span>No action can use these; remove them</span>
              </div>
              <div className="cx-cards">{stray.map(card)}</div>
            </section>
          )}
        </>
      )}

      {current && (
        <ConnectionDrawer
          conn={current}
          type={typeOf(current.kind)}
          powers={types.powers[current.kind] ?? []}
          signIn={signIn?.id === current.id ? signIn : null}
          testing={!!testing[current.id]}
          canEdit={mayManage}
          onClose={() => {
            setSelected(null);
            setSignIn(null);
          }}
          onTest={() => test(current)}
          onEdit={() => {
            const t = typeOf(current.kind);
            if (t) setForm({ type: t, conn: current });
          }}
          onRemove={() => setRemoving(current)}
        />
      )}

      {catalogOpen && (
        <CatalogDialog
          types={types}
          conns={list}
          single={single}
          onClose={() => setCatalogOpen(false)}
          onPick={(t, existing) => {
            setCatalogOpen(false);
            setForm({ type: t, conn: existing });
          }}
        />
      )}

      {form && (
        <ConnectionForm
          type={form.type}
          conn={form.conn}
          canManage={me.can_manage_members}
          onClose={() => setForm(null)}
          onSaved={(saved, andTest) => {
            setForm(null);
            setSelected(saved.id);
            if (andTest) test(saved);
          }}
        />
      )}

      {removing && (
        <RemoveDialog
          conn={removing}
          onClose={() => setRemoving(null)}
          onRemoved={() => {
            setRemoving(null);
            setSelected(null);
          }}
        />
      )}
    </div>
  );
}

/**
 * The workspace AI key, for the owner and admins: the one key drafting runs on. A
 * choice is tested before it is saved. Read again whenever the connections change,
 * so a key just added is offered straight away.
 */
function WorkspaceKeyCard() {
  const key = useWorkspaceAiKey(true);
  const save = useSetWorkspaceAiKey();
  const [pick, setPick] = useState("");
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const data = key.data;
  useEffect(() => {
    if (data) setPick((p) => p || data.value || data.options[0]?.value || "");
  }, [data]);

  if (!data)
    return key.isError ? (
      <div className="error" role="alert" style={{ marginBottom: 14 }}>
        {key.error.message || "The workspace AI key could not be loaded."}
      </div>
    ) : null;
  const current = data.options.find((o) => o.value === data.value);
  const off = !data.value || data.broken;
  const busy = save.isPending;
  return (
    <section className={`cx-wskey ${off ? "off" : ""}`} aria-labelledby="cx-wskey-title">
      <div className="cx-wskey-text">
        <b id="cx-wskey-title">
          Workspace AI key <span className="cx-wskey-tag">Admins only</span>
        </b>
        <span>
          Drafting agents and skills runs on this key and no other: if it stops working, drafting stops until it is changed.
          New agents start on it, and anyone can switch an agent to another key they add here.
        </span>
        {off ? (
          <span className="cx-wskey-warn">
            <AlertIcon size={12} />{" "}
            {data.broken
              ? "The chosen key has been removed, so drafting is off. Choose another."
              : data.options.length
                ? "No key is chosen, so drafting is off."
                : "Add an AI model key below, then choose it here. Drafting is off until then."}
          </span>
        ) : (
          current && (
            <span className="cx-wskey-now">
              In use: <strong>{current.label}</strong>
              {current.model ? ` · ${current.model}` : ""}
            </span>
          )
        )}
        {msg && (
          <span className={msg.ok ? "cx-ok" : "cx-bad"} role="status">
            {msg.text}
          </span>
        )}
      </div>
      {data.options.length > 0 && (
        <div className="cx-wskey-pick">
          <select
            className="input"
            value={pick}
            onChange={(e) => {
              setPick(e.target.value);
              setMsg(null);
            }}
            disabled={busy}
            aria-label="Workspace AI key"
          >
            {!pick && <option value="">Choose a key…</option>}
            {data.options.map((o) => (
              <option key={o.value} value={o.value}>
                {o.label}
                {o.model ? ` · ${o.model}` : ""}
              </option>
            ))}
          </select>
          <button
            className="btn btn-primary"
            onClick={() => {
              setMsg(null);
              save.mutate(pick, {
                onSuccess: (j) => setMsg({ ok: true, text: `Saved. ${j.test?.detail ?? ""}`.trim() }),
                onError: (e) => setMsg({ ok: false, text: e.message || "It could not be saved." }),
              });
            }}
            disabled={busy || !pick || (pick === data.value && !data.broken)}
          >
            {busy ? "Testing…" : "Test and save"}
          </button>
        </div>
      )}
    </section>
  );
}

/** Everything about one connection: settings, health, the agents on it, and its history. */
function ConnectionDrawer({
  conn,
  type: t,
  powers,
  signIn,
  testing,
  canEdit,
  onClose,
  onTest,
  onEdit,
  onRemove,
}: {
  conn: Connection;
  type: ConnectionType | undefined;
  powers: string[];
  /** What came of the sign-in the person is just back from. */
  signIn: { ok: boolean; text: string } | null;
  testing: boolean;
  canEdit: boolean;
  onClose: () => void;
  onTest: () => void;
  onEdit: () => void;
  onRemove: () => void;
}) {
  const h = healthOf(conn, t);
  const lt = conn.config?.lastTest as LastTest | undefined;
  const activity = useConnectionActivity(conn.id, lt?.at);
  const [agentQuery, setAgentQuery] = useState("");

  useEffect(() => {
    const esc = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", esc);
    return () => window.removeEventListener("keydown", esc);
  }, [onClose]);

  const settings = (t?.fields ?? [])
    .filter((f) => asked(f, conn.config ?? {}))
    .map((f) => {
      const v = conn.config?.[f.key];
      if (f.kind === "checkbox") return { label: f.label, value: v ? "Yes" : "No" };
      return { label: f.label, value: f.options?.find((o) => o.value === v)?.label ?? String(v ?? "") };
    })
    .filter((s) => s.value);
  const aq = agentQuery.trim().toLowerCase();
  const agents = conn.used_by.filter((a) => !aq || a.name.toLowerCase().includes(aq));

  return (
    <div className="cx-drawer-back" onMouseDown={onClose}>
      <aside className="cx-drawer" role="dialog" aria-modal="true" aria-labelledby="cx-drawer-title" onMouseDown={(e) => e.stopPropagation()}>
        <header className="cx-drawer-head">
          <span className="cx-ic">
            <KindIcon kind={conn.kind} size={26} />
          </span>
          <div className="grow">
            <h2 id="cx-drawer-title">{conn.name}</h2>
            <span>{t?.label ?? conn.kind}</span>
          </div>
          <button type="button" className="cx-x" onClick={onClose} aria-label="Close">
            <CrossIcon size={14} />
          </button>
        </header>

        <div className="cx-drawer-body">
          <div className={`cx-health ${h}`}>
            <span className="cx-health-ic">{h === "ready" ? <CheckIcon size={16} /> : <AlertIcon size={16} />}</span>
            <div className="grow">
              <b>{HEALTH_LABEL[h]}</b>
              <span>
                {h === "attention"
                  ? problemOf(conn, t)
                  : lt
                    ? <>{lt.ok ? "Worked" : "Failed"} <Time at={lt.at} as="ago" />{lt.by ? ` · tested by ${lt.by}` : ""}{lt.detail ? ` · ${lt.detail}` : ""}</>
                    : "Not tested yet."}
              </span>
            </div>
            {t?.test && (
              <button type="button" className="btn btn-sm" onClick={onTest} disabled={testing || h === "attention"}>
                {testing ? "Testing…" : t.test}
              </button>
            )}
          </div>

          <section className="cx-dsec">
            <h3>Settings</h3>
            <dl className="cx-kv">
              {settings.map((s) => (
                <div key={s.label}>
                  <dt>{s.label}</dt>
                  <dd className="mono">{s.value}</dd>
                </div>
              ))}
              {t && asked(t.secret, conn.config ?? {}) && (
                <div>
                  <dt>{t.secret.label}</dt>
                  <dd>
                    {conn.has_secret ? (
                      <span className="cx-ok">Stored, encrypted</span>
                    ) : (
                      <span className={t.secret.optional ? "dim" : "cx-bad"}>{t.secret.optional ? "None" : "Missing"}</span>
                    )}
                  </dd>
                </div>
              )}
              <div>
                <dt>Added</dt>
                <dd>
                  {conn.created_by_name ? `${conn.created_by_name}, ` : ""}
                  <Time at={conn.created_at} as="date" />
                </dd>
              </div>
            </dl>
            {powers.length > 0 && (
              <p className="sub-line" style={{ margin: "10px 0 0" }}>
                Powers: {powers.join(" · ")}
              </p>
            )}
          </section>

          {hasTools(conn.kind) && <McpServerPanel conn={conn} canEdit={canEdit} result={signIn} />}

          {t?.group !== "model" && (
            <section className="cx-dsec">
              <h3>
                Used by {conn.used_by.length} {conn.used_by.length === 1 ? "agent" : "agents"}
              </h3>
              {conn.used_by.length === 0 ? (
                <p className="sub-line" style={{ margin: 0 }}>
                  No agent has it attached yet. Agents get it in the Data &amp; inputs step.
                </p>
              ) : (
                <>
                  {conn.used_by.length > 8 && (
                    <input
                      className="input cx-agent-search"
                      value={agentQuery}
                      onChange={(e) => setAgentQuery(e.target.value)}
                      placeholder={`Search ${conn.used_by.length} agents`}
                    />
                  )}
                  <ul className="cx-agents">
                    {agents.slice(0, 100).map((a) => (
                      <li key={a.id}>
                        <Link to={`/agents/${a.id}`}>{a.name}</Link>
                        <span className={`cx-agent-st ${a.status}`}>
                          {a.status === "published" ? "Live" : a.status === "retired" ? "Retired" : "Draft"}
                        </span>
                      </li>
                    ))}
                    {agents.length > 100 && <li className="dim">and {agents.length - 100} more</li>}
                  </ul>
                </>
              )}
            </section>
          )}

          <section className="cx-dsec">
            <h3>Activity</h3>
            {activity.data == null ? (
              <p className="sub-line" style={{ margin: 0 }}>
                {activity.isError ? "Nothing recorded yet." : "Loading…"}
              </p>
            ) : activity.data.length === 0 ? (
              <p className="sub-line" style={{ margin: 0 }}>
                Nothing recorded yet.
              </p>
            ) : (
              <ol className="cx-activity">
                {activity.data.map((a, i) => (
                  <li key={i} className={a.action.includes("failed") ? "bad" : a.action.includes("working") ? "ok" : ""}>
                    <b>
                      {a.action
                        .replace(/ connection:? ?/, " ")
                        .replace(/^Tested working$/, "Tested · worked")
                        .replace(/^Tested failed$/, "Tested · failed")}
                    </b>
                    <span>
                      {a.actor_name} · <Time at={a.at} as="ago" />
                    </span>
                  </li>
                ))}
              </ol>
            )}
          </section>
        </div>

        {canEdit ? (
          <footer className="cx-drawer-foot">
            <button type="button" className="btn btn-danger" onClick={onRemove}>
              <TrashIcon size={13} /> Remove
            </button>
            {t && (
              <button type="button" className="btn btn-primary" onClick={onEdit}>
                <PencilIcon size={13} /> Edit settings
              </button>
            )}
          </footer>
        ) : (
          <footer className="cx-drawer-foot">
            <span className="sub-line">Only the workspace owner and admins can change this connection.</span>
          </footer>
        )}
      </aside>
    </div>
  );
}

/** Choosing what to add: only the kinds agents can use, grouped, with what each powers. */
function CatalogDialog({
  types,
  conns,
  single,
  onClose,
  onPick,
}: {
  types: ConnectionTypes;
  conns: Connection[];
  single: (kind: string) => boolean;
  onClose: () => void;
  onPick: (t: ConnectionType, existing: Connection | null) => void;
}) {
  useEffect(() => {
    const esc = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", esc);
    return () => window.removeEventListener("keydown", esc);
  }, [onClose]);
  return (
    <div className="modal-back" onMouseDown={onClose}>
      <div className="panel modal cx-catalog" role="dialog" aria-modal="true" aria-labelledby="cx-cat-title" onMouseDown={(e) => e.stopPropagation()}>
        <div className="cx-catalog-head">
          <div>
            <div className="eyebrow">Add connection</div>
            <h2 id="cx-cat-title">What should agents connect to?</h2>
            <p className="help" style={{ margin: 0 }}>
              Only the kinds an agent action can use are offered.
            </p>
          </div>
          <button type="button" className="cx-x" onClick={onClose} aria-label="Close">
            <CrossIcon size={14} />
          </button>
        </div>
        {types.groups.map((g) => (
          <div key={g.id} className="cx-group">
            <div className="cx-group-head">
              <b>{g.title}</b>
              <span>{g.note}</span>
            </div>
            <div className="cx-types">
              {types.types
                .filter((t) => t.group === g.id)
                .map((t) => {
                  const existing = single(t.kind) ? (conns.find((c) => c.kind === t.kind) ?? null) : null;
                  const count = conns.filter((c) => c.kind === t.kind).length;
                  const powers = types.powers[t.kind] ?? [];
                  return (
                    <button key={t.kind} type="button" className="cx-type" onClick={() => onPick(t, existing)}>
                      <span className="cx-ic">
                        <KindIcon kind={t.kind} size={24} />
                      </span>
                      <span className="cx-type-body">
                        <b>
                          {t.label}
                          {count > 0 && <em>{count} added</em>}
                        </b>
                        <span>{t.description}</span>
                        {powers.length > 0 && <span className="cx-powers">Powers: {powers.join(" · ")}</span>}
                      </span>
                      <span className="cx-type-cta">{existing ? "Edit" : "+ Add"}</span>
                    </button>
                  );
                })}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

function ConnectionForm({
  type,
  conn,
  canManage,
  onClose,
  onSaved,
}: {
  type: ConnectionType;
  conn: Connection | null;
  canManage: boolean;
  onClose: () => void;
  onSaved: (c: { id: string }, andTest: boolean) => void;
}) {
  const save = useSaveConnection();
  const [name, setName] = useState(conn?.name ?? type.label);
  const [config, setConfig] = useState<Record<string, any>>(() => {
    const c: Record<string, any> = {};
    for (const f of type.fields) c[f.key] = conn?.config?.[f.key] ?? (f.kind === "checkbox" ? false : "");
    return c;
  });
  const [secret, setSecret] = useState("");
  const busy = save.isPending;

  useEffect(() => {
    const esc = (e: KeyboardEvent) => e.key === "Escape" && !busy && onClose();
    window.addEventListener("keydown", esc);
    return () => window.removeEventListener("keydown", esc);
  }, [busy, onClose]);

  function submit(andTest: boolean) {
    // A field's value as saved: a checkbox is on or off, an empty field is no value (null).
    const valueOf = (f: (typeof type.fields)[number], v: unknown) =>
      f.kind === "checkbox" ? !!v : String(v ?? "").trim() ? (f.kind === "number" ? Number(v) : String(v).trim()) : null;
    const cleaned: Record<string, unknown> = {};
    for (const f of type.fields) {
      // Settings only an admin may change are not sent by anyone else: they stay as they are.
      if (f.admin && !canManage) continue;
      const now = valueOf(f, config[f.key]);
      if (!conn) {
        if (now !== null && now !== false) cleaned[f.key] = now;
      } else if (now !== valueOf(f, conn.config?.[f.key])) {
        // An edit sends only what changed, so a save from a form opened earlier cannot put back
        // what someone else changed meanwhile. Emptied is null: removed, not kept.
        cleaned[f.key] = now;
      }
    }
    save.mutate(
      { id: conn?.id, name, kind: type.kind, config: cleaned, secret },
      { onSuccess: (j) => onSaved(j.connection, andTest) },
    );
  }

  return (
    <div className="modal-back" onMouseDown={() => !busy && onClose()}>
      <div className="panel modal cx-modal" role="dialog" aria-modal="true" aria-labelledby="cx-form-title" onMouseDown={(e) => e.stopPropagation()}>
        <div className="cx-modal-head">
          <span className="cx-ic">
            <KindIcon kind={type.kind} size={26} />
          </span>
          <div>
            <div className="eyebrow">{conn ? "Edit connection" : "New connection"}</div>
            <h2 id="cx-form-title">{type.label}</h2>
          </div>
        </div>
        <p className="help" style={{ marginTop: 0 }}>
          {type.description}
        </p>
        <div className="stack-sm">
          <label className="field">
            <span className="cx-label">Name</span>
            <input className="input" value={name} onChange={(e) => setName(e.target.value)} placeholder="How it is listed, e.g. SAP ERP ledger" />
          </label>
          {type.fields.filter((f) => asked(f, config)).map((f) => {
            const locked = !!f.admin && !canManage;
            const lockNote = locked && <small className="cx-check-hint">Set by a workspace owner or admin.</small>;
            // A preset picker (its choices fill other fields) also names the connection after the choice.
            const preset = !!f.options?.some((x) => x.fill);
            return f.kind === "select" ? (
              <label key={f.key} className="field">
                <span className="cx-label">{f.label}</span>
                <select
                  className="input"
                  value={config[f.key] ?? ""}
                  disabled={locked}
                  onChange={(e) => {
                    const o = f.options?.find((x) => x.value === e.target.value);
                    setConfig({ ...config, ...(o?.fill ?? {}), [f.key]: e.target.value });
                    if (preset && o && (!name.trim() || name === type.label || f.options!.some((x) => x.label === name)))
                      setName(o.value === "custom" ? type.label : o.label);
                  }}
                >
                  <option value="">{preset || !f.optional ? "Choose…" : "Not set"}</option>
                  {f.options?.map((o) => (
                    <option key={o.value} value={o.value}>
                      {o.label}
                    </option>
                  ))}
                </select>
                {f.hint && <small className="cx-check-hint">{f.hint}</small>}
                {lockNote}
              </label>
            ) : f.kind === "checkbox" ? (
              <label key={f.key} className="cx-check">
                <input
                  type="checkbox"
                  checked={!!config[f.key]}
                  disabled={locked}
                  onChange={(e) => setConfig({ ...config, [f.key]: e.target.checked })}
                />
                <span>
                  {f.label}
                  {f.hint && <small className="cx-check-hint">{f.hint}</small>}
                  {lockNote}
                </span>
              </label>
            ) : (
              <label key={f.key} className="field">
                <span className="cx-label">
                  {f.label}
                  {f.optional && <em> — optional</em>}
                </span>
                <input
                  className="input"
                  type={f.kind === "number" ? "number" : "text"}
                  value={config[f.key] ?? ""}
                  placeholder={f.hint}
                  disabled={locked}
                  onChange={(e) => setConfig({ ...config, [f.key]: e.target.value })}
                />
                {lockNote}
              </label>
            );
          })}
          {asked(type.secret, config) && <label className="field">
            <span className="cx-label">
              {type.secret.label}
              {type.secret.optional && <em> — optional</em>}
            </span>
            <input
              className="input mono"
              type="password"
              autoComplete="new-password"
              value={secret}
              placeholder={conn?.has_secret ? "Stored. Leave empty to keep it." : type.secret.hint}
              onChange={(e) => setSecret(e.target.value)}
            />
            <span className="sub-line" style={{ marginTop: 4, display: "block" }}>
              Stored encrypted. Nobody, including agents, can read it back.
            </span>
          </label>}
        </div>
        {save.isError && (
          <div className="error" role="alert" style={{ marginTop: 12 }}>
            {save.error.message || "The connection could not be saved."}
          </div>
        )}
        <div className="panel-foot">
          <button className="btn" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <div style={{ display: "flex", gap: 8 }}>
            {type.test && (
              <button className="btn" onClick={() => submit(true)} disabled={busy}>
                Save and {type.test.toLowerCase()}
              </button>
            )}
            <button className="btn btn-primary" onClick={() => submit(false)} disabled={busy}>
              {busy && <span className="spin" />} {conn ? "Save changes" : "Add connection"}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

function RemoveDialog({ conn, onClose, onRemoved }: { conn: Connection; onClose: () => void; onRemoved: () => void }) {
  const remove = useRemoveConnection();
  const busy = remove.isPending;
  const n = conn.used_by?.length ?? 0;
  return (
    <div className="modal-back" onMouseDown={() => !busy && onClose()}>
      <div className="panel modal" role="dialog" aria-modal="true" aria-labelledby="cx-rm-title" onMouseDown={(e) => e.stopPropagation()}>
        <div className="eyebrow">Remove connection</div>
        <h2 id="cx-rm-title" style={{ margin: "2px 0 6px", fontSize: 17 }}>
          Remove “{conn.name}”?
        </h2>
        <p className="help" style={{ marginTop: 0 }}>
          {n ? (
            <>
              <strong>
                {n} {n === 1 ? "agent uses" : "agents use"} it.
              </strong>{" "}
              Their actions that need it will fail until they are given another connection. This cannot be undone.
            </>
          ) : (
            "No agent uses it. This cannot be undone."
          )}
        </p>
        {remove.isError && (
          <div className="error" role="alert">
            {remove.error.message || "It could not be removed."}
          </div>
        )}
        <div className="panel-foot">
          <button className="btn" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <button className="btn btn-danger-solid" onClick={() => remove.mutate(conn.id, { onSuccess: onRemoved })} disabled={busy}>
            {busy ? "Removing…" : "Remove"}
          </button>
        </div>
      </div>
    </div>
  );
}
