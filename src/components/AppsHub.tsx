"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import type { EmbeddedApp } from "@/lib/apps";
import Pagination from "@/components/Pagination";
import AddAppModal from "./AddAppModal";
import { AppTile, MODES, categoryOf, hostOf, modeOf, type EmbedMode } from "./apps/AppVisuals";
import AppMediaViewer from "./apps/AppMediaViewer";
import { opensInNewTab, type MediaKind } from "@/lib/app-media";
import { APP_SECTIONS, sectionOf, type AppSection } from "@/lib/app-sections";
import { DEFAULT_FUNCTION, sameValue, type AgentProfile, type BriefOptions } from "@/lib/brief-fields";
import { streamLabel } from "@/lib/finance/stream";
import { ArrowLeftIcon, ArrowRightIcon, CheckIcon, CopyIcon, CrossIcon, EyeIcon, GridIcon, ListIcon, MoreIcon, PencilIcon, TrashIcon } from "./agent-ui";

interface AppsHubProps {
  /** Which page this is: Apps or Platforms. Both look and work the same. */
  section?: AppSection;
  initialApps: EmbeddedApp[];
  timezone?: string;
  /** The workspace's Brief lists (Admin › Config), for the Add / Edit dialog. */
  briefOptions?: BriefOptions;
}

type View = "list" | "grid";

// v2: grid became the default, so earlier saved choices start again from grid.
const STORE_KEY = "agent-studio.apps.view.v2";
const PAGE_SIZE_OPTIONS = [10, 25, 50, 100];

export function NewTabIcon({ size = 14 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M9 2.5h4.5V7M13.5 2.5L7.5 8.5M12 9.5v3a1 1 0 0 1-1 1H3.5a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1h3" />
    </svg>
  );
}
export function OpenIcon() {
  return (
    <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <rect x="2" y="3" width="12" height="10" rx="1.5" /><path d="M2 6h12" />
    </svg>
  );
}
export function PlayIcon({ size = 13 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
      <path d="M5 3.2v9.6a.6.6 0 0 0 .9.5l7.6-4.8a.6.6 0 0 0 0-1L5.9 2.7a.6.6 0 0 0-.9.5z" />
    </svg>
  );
}
export function SlidesIcon({ size = 13 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <rect x="1.8" y="2.5" width="12.4" height="8.6" rx="1.2" />
      <path d="M8 11.1v2.4M5.5 13.5h5M4.6 8.4l2.1-2.2 1.7 1.5 2.9-3" />
    </svg>
  );
}
function GripIcon() {
  return (
    <svg width="14" height="14" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
      {[4, 8, 12].flatMap((y) => [6, 10].map((x) => <circle key={`${x}-${y}`} cx={x} cy={y} r="1.2" />))}
    </svg>
  );
}

function ModeLabel({ mode }: { mode: EmbedMode }) {
  return (
    <span className="al-lastrun" title={MODES[mode].body}>
      <span className={`al-dot ap-dot-${mode}`} />
      <span className="al-small">{MODES[mode].label}</span>
    </span>
  );
}
/** The Brief fields the toolbar filters on, in the order they are shown. */
type BriefFilter = "industry" | "fn" | "persona" | "chain" | "archetype";
const BRIEF_FILTERS: { key: BriefFilter; all: string; aria: string; values: (p: Partial<AgentProfile>) => string[] }[] = [
  { key: "industry", all: "All industries", aria: "Industry", values: (p) => p.industries ?? [] },
  { key: "fn", all: "All functions", aria: "Function", values: (p) => p.functions ?? [] },
  { key: "persona", all: "All personas", aria: "Persona", values: (p) => p.personas ?? [] },
  { key: "chain", all: "All value streams", aria: "Value Stream", values: (p) => p.valueChains ?? [] },
  { key: "archetype", all: "All archetypes", aria: "Archetype", values: (p) => (p.archetype ? [p.archetype] : []) },
];
const NO_BRIEF: Record<BriefFilter, string> = { industry: "", fn: "", persona: "", chain: "", archetype: "" };

const CategoryTag = ({ category }: { category: string }) => {
  const c = categoryOf(category);
  return <span className="al-tag al-proc ap-cat-tag" style={{ ["--pc" as any]: c.colour }}>{c.short}</span>;
};

export default function AppsHub({ section = "apps", initialApps, timezone = "UTC", briefOptions }: AppsHubProps) {
  const router = useRouter();
  const S = APP_SECTIONS[section];
  const [apps, setApps] = useState<EmbeddedApp[]>(initialApps);
  const [view, setView] = useState<View>("grid");
  const [term, setTerm] = useState("");
  // Industry, Function, Persona, Value Stream (value chain) and Archetype, from each app's Brief.
  // Opens on Finance & Accounting when any app here carries it; otherwise unfiltered.
  const [brief, setBrief] = useState<Record<BriefFilter, string>>(() => {
    const used = initialApps.flatMap((a) => a.profile?.functions ?? []).find((v) => sameValue(v, DEFAULT_FUNCTION));
    return used ? { ...NO_BRIEF, fn: used.trim() } : NO_BRIEF;
  });
  const setBriefFilter = (k: BriefFilter, v: string) => setBrief((b) => ({ ...b, [k]: v }));
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(25);
  const [arranging, setArranging] = useState(false);
  const [menuFor, setMenuFor] = useState<string | null>(null);
  const [peekId, setPeekId] = useState<string | null>(null);
  // The app whose demo video or presentation is open.
  const [viewing, setViewing] = useState<{ app: EmbeddedApp; kind: MediaKind } | null>(null);
  // SharePoint and OneDrive links open in a new tab; everything else shows over the page.
  const show = (app: EmbeddedApp, kind: MediaKind) => {
    const m = app[kind];
    if (opensInNewTab(m)) window.open(m.url, "_blank", "noopener,noreferrer");
    else setViewing({ app, kind });
  };
  const [modalOpen, setModalOpen] = useState(false);
  const [editing, setEditing] = useState<EmbeddedApp | null>(null);
  const [removing, setRemoving] = useState<EmbeddedApp | null>(null);
  const [note, setNote] = useState("");
  const [saving, setSaving] = useState(false);
  const [dragId, setDragId] = useState<string | null>(null);
  const [overId, setOverId] = useState<string | null>(null);

  useEffect(() => setApps(initialApps), [initialApps]);
  useEffect(() => {
    try {
      const v = localStorage.getItem(STORE_KEY);
      if (v === "grid" || v === "list") setView(v);
    } catch {
      /* private windows and blocked site data: the default stands */
    }
  }, []);
  function choose(next: View) {
    setView(next);
    try {
      localStorage.setItem(STORE_KEY, next);
    } catch {}
  }
  useEffect(() => setPage(1), [term, brief, pageSize]);

  useEffect(() => {
    if (!menuFor) return;
    const close = () => setMenuFor(null);
    window.addEventListener("click", close);
    return () => window.removeEventListener("click", close);
  }, [menuFor]);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      if (menuFor) setMenuFor(null);
      else if (peekId) setPeekId(null);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  const dateFmt = useMemo(() => new Intl.DateTimeFormat("en-GB", { timeZone: timezone, day: "numeric", month: "short", year: "numeric" }), [timezone]);
  const day = (iso?: string | null) => (iso ? dateFmt.format(new Date(iso)) : "—");
  const isBuiltin = (a: EmbeddedApp) => a.is_builtin || a.id.startsWith("builtin-");

  // Each Brief filter's values in use, most apps first.
  const briefFacets = useMemo(() => {
    const out = {} as Record<BriefFilter, { name: string; count: number }[]>;
    for (const f of BRIEF_FILTERS) {
      const m = new Map<string, { name: string; count: number }>();
      for (const a of apps) {
        for (const v of f.values(a.profile ?? {})) {
          const k = v.trim().toLowerCase();
          const e = m.get(k) ?? { name: v.trim(), count: 0 };
          e.count++;
          m.set(k, e);
        }
      }
      out[f.key] = [...m.values()].sort((x, y) => y.count - x.count || x.name.localeCompare(y.name));
    }
    return out;
  }, [apps]);

  // ---- filtering ------------------------------------------------------------------
  const shown = useMemo(() => {
    const needle = term.trim().toLowerCase();
    // Always in the order set with Arrange.
    return apps.filter(
      (a) =>
        BRIEF_FILTERS.every((f) => !brief[f.key] || f.values(a.profile ?? {}).some((v) => sameValue(v, brief[f.key]))) &&
        (!needle ||
          [a.name, a.description, a.url, ...Object.values(a.profile ?? {}).flat()].some((v) => String(v || "").toLowerCase().includes(needle))),
    );
  }, [apps, term, brief]);

  const total = shown.length;
  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  const validPage = Math.min(page, totalPages);
  const rows = arranging ? shown : shown.slice((validPage - 1) * pageSize, validPage * pageSize);

  function clearAll() {
    setTerm("");
    setBrief(NO_BRIEF);
  }
  const chips: { label: string; clear: () => void }[] = [
    ...(term.trim() ? [{ label: `“${term.trim()}”`, clear: () => setTerm("") }] : []),
    ...BRIEF_FILTERS.filter((f) => brief[f.key]).map((f) => ({ label: brief[f.key], clear: () => setBriefFilter(f.key, "") })),
  ];

  // ---- order ----------------------------------------------------------------------
  async function persistOrder(next: EmbeddedApp[]) {
    const appIds = next.map((a) => a.id);
    try {
      localStorage.setItem(`agent-studio.${section}.order`, JSON.stringify(appIds));
    } catch {}
    setSaving(true);
    try {
      await fetch("/api/apps/reorder", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ appIds }) });
    } catch {
      /* the local order still applies */
    } finally {
      setSaving(false);
    }
  }
  function move(fromId: string, toIndex: number) {
    const from = apps.findIndex((a) => a.id === fromId);
    if (from < 0 || toIndex < 0 || toIndex >= apps.length || from === toIndex) return;
    const next = [...apps];
    const [m] = next.splice(from, 1);
    next.splice(toIndex, 0, m);
    const withPos = next.map((a, i) => ({ ...a, position: i }));
    setApps(withPos);
    persistOrder(withPos);
  }
  function toggleArrange() {
    if (!arranging) {
      clearAll();
      setPeekId(null);
    }
    setArranging(!arranging);
  }

  function saved(app: EmbeddedApp) {
    // Moved to the other page in its Edit dialog: it leaves this list.
    const to = sectionOf(app.section);
    if (to !== section) {
      setApps((prev) => prev.filter((a) => a.id !== app.id));
      if (peekId === app.id) setPeekId(null);
      setNote(`Moved “${app.name}” to ${APP_SECTIONS[to].label}.`);
      return;
    }
    setApps((prev) => {
      const i = prev.findIndex((a) => a.id === app.id);
      if (i < 0) return [app, ...prev];
      const next = [...prev];
      next[i] = { ...prev[i], ...app };
      return next;
    });
    setNote(editing ? `Saved “${app.name}”.` : `Added “${app.name}” to ${S.label}. Open it to check it loads inside Agent Studio.`);
  }
  const startEdit = (a: EmbeddedApp) => {
    setMenuFor(null);
    setEditing(a);
    setModalOpen(true);
  };
  const copyAddress = (a: EmbeddedApp) => {
    setMenuFor(null);
    navigator.clipboard?.writeText(a.url).then(() => setNote(`Copied the address of “${a.name}”.`)).catch(() => {});
  };

  // ---- row pieces -------------------------------------------------------------------
  const openPeek = (e: React.MouseEvent, a: EmbeddedApp) => {
    if (arranging || (e.target as HTMLElement).closest("a, button")) return;
    setPeekId(a.id);
  };

  function moreMenu(a: EmbeddedApp) {
    const open = menuFor === a.id;
    return (
      <div className="al-menu-wrap">
        <button
          className="icon-act"
          aria-label={`More actions for ${a.name}`}
          aria-haspopup="menu"
          aria-expanded={open}
          title="More actions"
          onClick={(e) => {
            e.stopPropagation();
            setMenuFor(open ? null : a.id);
          }}
        >
          <MoreIcon />
        </button>
        {open && (
          <div className="al-menu" role="menu" onClick={(e) => e.stopPropagation()}>
            <button role="menuitem" onClick={() => { setMenuFor(null); window.open(a.url, "_blank", "noopener"); }}>
              <NewTabIcon /> Open in a new tab
            </button>
            <button role="menuitem" onClick={() => copyAddress(a)}>
              <CopyIcon /> Copy address
            </button>
            <button role="menuitem" onClick={() => startEdit(a)}>
              <PencilIcon /> Edit
            </button>
            <div className="al-menu-sep" />
            <button role="menuitem" className="danger" onClick={() => { setMenuFor(null); setRemoving(a); }}>
              <TrashIcon /> Remove…
            </button>
          </div>
        )}
      </div>
    );
  }

  function actions(a: EmbeddedApp) {
    if (arranging) {
      const i = apps.findIndex((x) => x.id === a.id);
      return (
        <div className="al-actions">
          <span className="ap-grip" title="Drag to move"><GripIcon /></span>
          <button className={`icon-act ${view === "list" ? "ap-vertical" : ""}`} onClick={() => move(a.id, i - 1)} disabled={i === 0} title={view === "list" ? "Move up" : "Move earlier"} aria-label="Move earlier"><ArrowLeftIcon size={13} /></button>
          <button className={`icon-act ${view === "list" ? "ap-vertical" : ""}`} onClick={() => move(a.id, i + 1)} disabled={i === apps.length - 1} title={view === "list" ? "Move down" : "Move later"} aria-label="Move later"><ArrowRightIcon size={13} /></button>
        </div>
      );
    }
    return (
      <div className="al-actions">
        <Link href={`${S.path}/${a.id}`} className="btn sm al-run" title={`Open ${a.name} in Agent Studio`}>
          <OpenIcon /> Open
        </Link>
        <a
          className="icon-act"
          href={a.url}
          target="_blank"
          rel="noopener noreferrer"
          aria-label={`Open ${a.name} in a new tab`}
          title="Open in a new tab"
        >
          <NewTabIcon size={13} />
        </a>
        {a.video && (
          <button className="icon-act ap-play" onClick={() => show(a, "video")} aria-label={`Watch the ${a.name} demo video`} title="Watch the demo video">
            <PlayIcon />
          </button>
        )}
        {a.deck && (
          <button className="icon-act ap-play" onClick={() => show(a, "deck")} aria-label={`View the ${a.name} presentation`} title="View the presentation">
            <SlidesIcon />
          </button>
        )}
        <button className="icon-act" onClick={() => setPeekId(a.id)} aria-label={`Quick look at ${a.name}`} title="Quick look">
          <EyeIcon />
        </button>
        {moreMenu(a)}
      </div>
    );
  }

  const dragProps = (a: EmbeddedApp) =>
    arranging
      ? {
          draggable: true,
          onDragStart: (e: React.DragEvent) => {
            e.dataTransfer.effectAllowed = "move";
            e.dataTransfer.setData("text/plain", a.id);
            setDragId(a.id);
          },
          onDragOver: (e: React.DragEvent) => {
            e.preventDefault();
            if (overId !== a.id) setOverId(a.id);
          },
          onDrop: (e: React.DragEvent) => {
            e.preventDefault();
            const src = dragId || e.dataTransfer.getData("text/plain");
            setDragId(null);
            setOverId(null);
            if (src && src !== a.id) move(src, apps.findIndex((x) => x.id === a.id));
          },
          onDragEnd: () => {
            setDragId(null);
            setOverId(null);
          },
        }
      : {};

  const peek = peekId ? apps.find((a) => a.id === peekId) ?? null : null;

  return (
    <div className="page ap">
      <header className="page-head">
        <div>
          <div className="eyebrow">Agent Studio</div>
          <h1>{S.label}</h1>
          <p className="sub" style={{ maxWidth: "none" }}>
            {S.blurb}
          </p>
        </div>
        <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
          <button className="btn btn-primary" onClick={() => { setEditing(null); setModalOpen(true); }}>+ Add {S.one}</button>
        </div>
      </header>

      {note && (
        <div className="ap-note">
          <CheckIcon size={13} />
          <span className="grow">{note}</span>
          <button onClick={() => setNote("")} aria-label="Dismiss"><CrossIcon size={11} /></button>
        </div>
      )}

      {apps.length === 0 ? (
        <div className="empty">
          <h3>No {S.many} yet</h3>
          <p>{S.empty}</p>
          <div style={{ display: "flex", gap: 8, justifyContent: "center" }}>
            <button className="btn btn-primary" onClick={() => { setEditing(null); setModalOpen(true); }}>+ Add {S.one}</button>
          </div>
        </div>
      ) : (
        <>
          <div className="al-toolbar">
            <div className="al-toolbar-row">
              <input
                className="input search al-search"
                value={term}
                placeholder="Search by name or description"
                onChange={(e) => setTerm(e.target.value)}
                aria-label={`Search ${S.many}`}
                disabled={arranging}
              />
              {BRIEF_FILTERS.map((f) => (
                <select key={f.key} className="select-sm" value={brief[f.key]} onChange={(e) => setBriefFilter(f.key, e.target.value)} aria-label={f.aria} disabled={arranging}>
                  <option value="">{f.all}</option>
                  {briefFacets[f.key].map((v) => (
                    <option key={v.name} value={v.name}>
                      {v.name} ({v.count})
                    </option>
                  ))}
                </select>
              ))}
              <button
                type="button"
                className={`al-cycle-btn ${arranging ? "on" : ""}`}
                onClick={toggleArrange}
                aria-pressed={arranging}
                title={arranging ? "Finish arranging" : "Set the order everyone in the workspace sees"}
              >
                {arranging ? <><CheckIcon size={13} /> Done arranging</> : <><GripIcon /> Arrange</>}
              </button>
              <div className="seg" role="group" aria-label="Layout">
                {(["list", "grid"] as View[]).map((v) => {
                  const label = v === "list" ? "List" : "Grid";
                  return (
                    <button key={v} className={`seg-opt icon ${view === v ? "on" : ""}`} onClick={() => choose(v)} aria-pressed={view === v} aria-label={label} title={label}>
                      {v === "list" ? <ListIcon size={16} /> : <GridIcon size={16} />}
                    </button>
                  );
                })}
              </div>
            </div>
            <div className="al-toolbar-row">
              <span />
              <span className="al-count">
                {total} {total === 1 ? S.one : S.many}
                {chips.length > 0 && <span className="dim"> of {apps.length}</span>}
                {!arranging && totalPages > 1 && <span className="dim"> · page {validPage} of {totalPages}</span>}
                {saving && <span className="spin" style={{ marginLeft: 8 }} aria-label="Saving" />}
              </span>
            </div>
            {chips.length > 0 && (
              <div className="al-active">
                {chips.map((c) => (
                  <button key={c.label} className="al-chip" onClick={c.clear} aria-label={`Remove filter ${c.label}`}>
                    {c.label} <span aria-hidden="true">×</span>
                  </button>
                ))}
                <button className="link-btn" onClick={clearAll}>Clear all</button>
              </div>
            )}
            {arranging && (
              <div className="ap-arrange-bar">Drag {S.many}, or use the arrows, to set the order everyone in the workspace sees. Changes save as you go.</div>
            )}
          </div>

          {total === 0 ? (
            <div className="empty">
              <h3>Nothing matches</h3>
              <p>No {S.one} matches those filters. Widen the search or clear them.</p>
              <button className="btn mt-s" onClick={clearAll}>Clear all filters</button>
            </div>
          ) : view === "list" ? (
            <div className="al-table ap-table" role="table">
              <div className="al-row al-head" role="row">
                <div>{S.one[0].toUpperCase() + S.one.slice(1)}</div>
                <div>Category</div>
                <div />
              </div>
              {rows.map((a) => (
                <div
                  key={a.id}
                  className={`al-row ${peekId === a.id ? "peeked" : ""} ${arranging ? "ap-arranging" : ""} ${dragId === a.id ? "ap-dragging" : ""} ${overId === a.id && dragId !== a.id ? "ap-over" : ""}`}
                  role="row"
                  onClick={(e) => openPeek(e, a)}
                  {...dragProps(a)}
                >
                  <div className="al-main ap-main">
                    <AppTile icon={a.icon} category={a.category} size={34} />
                    <div className="ap-main-text">
                      <Link href={`${S.path}/${a.id}`} className="al-name" title={a.name} onClick={(e) => arranging && e.preventDefault()}>{a.name}</Link>
                      <div className="al-desc" title={a.description || undefined}>{a.description || "No description yet"}</div>
                    </div>
                  </div>
                  <div><CategoryTag category={a.category} /></div>
                  {actions(a)}
                </div>
              ))}
            </div>
          ) : (
            <div className="al-cards">
              {rows.map((a) => {
                const c = categoryOf(a.category);
                return (
                  <div
                    key={a.id}
                    className={`al-card ap-card-agent ${arranging ? "ap-arranging" : ""} ${dragId === a.id ? "ap-dragging" : ""} ${overId === a.id && dragId !== a.id ? "ap-over" : ""}`}
                    style={{ ["--pc" as any]: c.colour }}
                    onClick={(e) => openPeek(e, a)}
                    {...dragProps(a)}
                  >
                    <div className="al-card-head">
                      <CategoryTag category={a.category} />
                    </div>
                    <div className="ap-card-name-row">
                      <AppTile icon={a.icon} category={a.category} size={36} />
                      <Link href={`${S.path}/${a.id}`} className="al-card-name" title={a.name} onClick={(e) => arranging && e.preventDefault()}>{a.name}</Link>
                    </div>
                    <p className="al-card-desc" title={a.description || undefined}>{a.description || "No description yet"}</p>
                    <div className="al-card-foot">
                      <span className="al-small dim">{isBuiltin(a) ? "Sample app" : ""}</span>
                      {actions(a)}
                    </div>
                  </div>
                );
              })}
            </div>
          )}

          {!arranging && total > 0 && (
            <Pagination
              currentPage={validPage}
              totalItems={total}
              pageSize={pageSize}
              onPageChange={setPage}
              onPageSizeChange={setPageSize}
              pageSizeOptions={PAGE_SIZE_OPTIONS}
              itemLabel={S.one}
              itemLabelPlural={S.many}
            />
          )}
        </>
      )}

      {peek && (
        <QuickLook
          app={peek}
          position={apps.findIndex((a) => a.id === peek.id) + 1}
          count={apps.length}
          day={day}
          sample={isBuiltin(peek)}
          onPlay={peek.video ? () => show(peek, "video") : undefined}
          onSlides={peek.deck ? () => show(peek, "deck") : undefined}
          onClose={() => setPeekId(null)}
          onEdit={() => {
            // The dialog takes over from the side panel, so it closes rather than sitting behind it.
            setPeekId(null);
            startEdit(peek);
          }}
          onOpen={() => router.push(`${S.path}/${peek.id}`)}
        />
      )}

      {viewing && viewing.app[viewing.kind] && (
        <AppMediaViewer
          appId={viewing.app.id}
          appName={viewing.app.name}
          kind={viewing.kind}
          media={viewing.app[viewing.kind]!}
          onClose={() => setViewing(null)}
        />
      )}

      <AddAppModal
        isOpen={modalOpen}
        onClose={() => { setModalOpen(false); setEditing(null); }}
        onCreated={saved}
        editingApp={editing}
        section={section}
        briefOptions={briefOptions}
      />

      {removing && (
        <RemoveDialog
          app={removing}
          page={S.label}
          onClose={() => setRemoving(null)}
          onDone={() => {
            const next = apps.filter((a) => a.id !== removing.id);
            setApps(next);
            persistOrder(next);
            if (peekId === removing.id) setPeekId(null);
            setNote(`Removed “${removing.name}” from ${S.label}. The app itself is untouched.`);
            setRemoving(null);
          }}
        />
      )}
    </div>
  );
}

// ---- quick look ----------------------------------------------------------------

/** A side panel with what an app is and how it loads, without leaving the list. */
function QuickLook({
  app: a, position, count, day, sample, onClose, onEdit, onOpen, onPlay, onSlides,
}: {
  app: EmbeddedApp; position: number; count: number; day: (iso?: string | null) => string; sample: boolean;
  onClose: () => void; onEdit: () => void; onOpen: () => void;
  /** Present when the app has a demo video. */
  onPlay?: () => void;
  /** Present when the app has a presentation. */
  onSlides?: () => void;
}) {
  const [views, setViews] = useState<{ id: string; title: string; url: string }[]>([]);
  useEffect(() => {
    try {
      const saved = JSON.parse(localStorage.getItem(`agent_studio_bookmarks_${a.id}`) || "[]");
      setViews(Array.isArray(saved) ? saved.filter((b: any) => !(b.id === "b1" && b.url === a.url)) : []);
    } catch {
      setViews([]);
    }
  }, [a.id, a.url]);
  const m = modeOf(a.permissions);
  return (
    <>
      <div className="al-peek-back" onClick={onClose} />
      <aside className="al-peek" role="dialog" aria-label="App quick look">
        <div className="al-peek-head">
          <div className="eyebrow">Quick look</div>
          <button className="icon-act" onClick={onClose} aria-label="Close quick look" title="Close">✕</button>
        </div>
        <div className="al-peek-body">
          <div className="ap-peek-title">
            <AppTile icon={a.icon} category={a.category} size={44} />
            <h2 className="al-peek-title">{a.name}</h2>
          </div>
          <div className="al-peek-line">
            <CategoryTag category={a.category} />
            <ModeLabel mode={m} />
          </div>
          {a.description ? <p className="al-peek-desc">{a.description}</p> : <p className="al-peek-desc dim">No description yet. Add one so people know what it&apos;s for.</p>}

          <BriefFacts profile={a.profile} />

          <dl className="al-peek-facts">
            <dt>Address</dt>
            <dd><a href={a.url} target="_blank" rel="noreferrer" className="ap-peek-url">{a.url}</a></dd>
            <dt>Loads</dt>
            <dd>{MODES[m].label}<div className="al-small dim">{MODES[m].body}</div></dd>
            <dt>Added</dt>
            <dd>{sample ? "Sample app" : `${day(a.created_at)}${a.created_by_name ? ` by ${a.created_by_name}` : ""}`}</dd>
            <dt>Updated</dt>
            <dd>{day(a.updated_at)}</dd>
            <dt>Position</dt>
            <dd>{position} of {count}</dd>
          </dl>

          <div className="eyebrow al-peek-h">Your saved views ({views.length})</div>
          {views.length ? (
            <ul className="al-peek-list">
              {views.map((v) => (
                <li key={v.id}>
                  <span>{v.title}</span>
                  <span className="al-small dim ap-peek-url-short">{v.url.replace(/^https?:\/\/[^/]+/, "") || "/"}</span>
                </li>
              ))}
            </ul>
          ) : (
            <p className="al-small dim">None yet. Save a view from inside the app to jump back to a page in it.</p>
          )}

          {(onPlay || onSlides) && (
            <div className="ap-peek-media">
              {onPlay && <button className="btn" onClick={onPlay}><PlayIcon /> Watch demo</button>}
              {onSlides && <button className="btn" onClick={onSlides}><SlidesIcon /> View presentation</button>}
            </div>
          )}
          <div className="al-peek-foot">
            <button className="btn" onClick={onEdit}><PencilIcon size={13} /> Edit</button>
            <a className="btn" href={a.url} target="_blank" rel="noopener noreferrer"><NewTabIcon size={13} /> New tab</a>
            <button className="btn btn-primary" onClick={onOpen}><OpenIcon /> Open</button>
          </div>
        </div>
      </aside>
    </>
  );
}

/** The app's Brief values, laid out as on an agent's quick look. */
function BriefFacts({ profile: p }: { profile?: Partial<AgentProfile> | null }) {
  const rows: [string, string[]][] = [
    ["Personas", p?.personas ?? []],
    ["Archetype", p?.archetype ? [p.archetype] : []],
    ["Value Chain", p?.valueChains ?? []],
    ["Industry", p?.industries ?? []],
    ["Function", p?.functions ?? []],
    ["Sub-Function", p?.subFunctions ?? []],
    ["Value Stream", (p?.streamBoxes ?? []).map(streamLabel)],
  ];
  if (!rows.some(([, v]) => v.length)) {
    return <p className="al-small dim">No Brief values yet. Edit it to choose its personas, archetype, industry and the rest.</p>;
  }
  return (
    <>
      <div className="eyebrow al-peek-h">Brief</div>
      <dl className="al-peek-facts al-peek-brief">
        {rows.map(([label, values]) => (
          <div key={label} style={{ display: "contents" }}>
            <dt>{label}</dt>
            <dd>
              {values.length ? (
                <span className="al-peek-vals">
                  {values.map((v) => <span key={v} className="al-tag">{v}</span>)}
                </span>
              ) : (
                <span className="dim">—</span>
              )}
            </dd>
          </div>
        ))}
      </dl>
    </>
  );
}

// ---- dialogs ----------------------------------------------------------------------

function useEscape(onClose: () => void, busy: boolean) {
  useEffect(() => {
    const esc = (e: KeyboardEvent) => e.key === "Escape" && !busy && onClose();
    window.addEventListener("keydown", esc);
    return () => window.removeEventListener("keydown", esc);
  }, [onClose, busy]);
}

function RemoveDialog({ app, page, onClose, onDone }: { app: EmbeddedApp; page: string; onClose: () => void; onDone: () => void }) {
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  useEscape(onClose, busy);
  async function go() {
    setBusy(true);
    setErr("");
    try {
      const res = await fetch(`/api/apps/${app.id}`, { method: "DELETE" });
      if (!res.ok) {
        const j = await res.json().catch(() => ({}));
        throw new Error(j.error || "The app could not be removed.");
      }
      onDone();
    } catch (e: any) {
      setErr(e.message);
      setBusy(false);
    }
  }
  return (
    <div className="modal-back" onMouseDown={() => !busy && onClose()}>
      <div className="panel modal" role="dialog" aria-modal="true" aria-labelledby="ap-rm-title" onMouseDown={(e) => e.stopPropagation()}>
        <div className="eyebrow">Remove app</div>
        <h2 id="ap-rm-title" style={{ margin: "2px 0 8px", fontSize: 17 }}>Remove “{app.name}”?</h2>
        <p className="help" style={{ marginTop: 0 }}>
          It disappears from {page} for everyone in this workspace. The app itself, at <code>{hostOf(app.url)}</code>, is not affected, and you can add it again at any time.
        </p>
        {err && <div className="error" style={{ marginTop: 10 }}>{err}</div>}
        <div className="panel-foot">
          <button className="btn" onClick={onClose} disabled={busy}>Cancel</button>
          <button className="btn btn-danger-solid" onClick={go} disabled={busy}>{busy ? "Removing…" : "Remove app"}</button>
        </div>
      </div>
    </div>
  );
}
