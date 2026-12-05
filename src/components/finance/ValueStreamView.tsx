"use client";

import Link from "next/link";
import FinIcon from "./FinIcon";
import { useFinance } from "./FinanceProvider";
import { FinHead, OwnerTag, Signal, SignalLegend } from "./parts";
import { useState } from "react";
import { LastRun, QuickLook, statusOf } from "@/components/AgentList";
import { ChatIcon, DomainTags, EyeIcon, parseDomain, processColour } from "@/components/agent-ui";
import { inColumn, streamBox } from "@/lib/finance/stream";
import type { EmbeddedApp } from "@/lib/apps";
import { opensInNewTab, type MediaKind } from "@/lib/app-media";
import { AppTile, categoryOf } from "@/components/apps/AppVisuals";
import AppMediaViewer from "@/components/apps/AppMediaViewer";
import { NewTabIcon, OpenIcon, PlayIcon, SlidesIcon } from "@/components/AppsHub";
import {
  AGENTS, COMING_SOON_TOWERS, DEEPDIVES, DOMAIN, MATRICES, THEMES, THEME_L1_MAP,
  findBox, focusLevel, focusLevelSingle, streamHref, tilesFor,
  type MatrixConfig, type StreamParams, type Tower,
} from "@/lib/finance";

/** A workspace agent placed in the value stream by its Brief (spec.profile.streamBoxes). */
export type StreamAgent = {
  id: string;
  name: string;
  status: string;
  published_ver: number | null;
  purpose: string;
  /** The archetype chosen in its Brief. */
  archetype: string | null;
  /** Box keys, e.g. "p2p:5.9.2". */
  boxes: string[];
  companies: { name: string; logo: string | null }[];
  /** Client use cases it was built from; 1 for an agent built here. */
  implementations: number;
  domain: string | null;
  run_count: number;
  last_run_at: string | null;
  last_run_status: string | null;
};

/** An app (not a platform) placed in the value stream by its Brief (profile.streamBoxes). */
export type StreamApp = EmbeddedApp & { boxes: string[] };

/**
 * The finance value stream, from L1 towers down to L3 activities. Where you are
 * lives in the address (tower, area, activity, theme, box), so the browser's
 * back button and shared links work at every level.
 */
export default function ValueStreamView(p: StreamParams & { agents: StreamAgent[]; apps: StreamApp[]; timezone: string }) {
  const towers = (() => {
    const allowed = p.theme ? THEME_L1_MAP[p.theme] : null;
    return allowed ? DOMAIN.filter((d) => allowed.includes(d.id)) : DOMAIN;
  })();
  const theme = p.theme ? THEMES.find((t) => t.id === p.theme) : null;
  const tower = DOMAIN.find((d) => d.id === p.tower) || towers[0] || DOMAIN[0];
  const area = p.area ? tower.l2.find((a) => a.id === p.area) || null : null;
  const activity = area && p.activity ? area.l3.find((a) => a.id === p.activity) || null : null;
  const matrix = MATRICES[tower.id];
  const keep = { theme: p.theme };

  return (
    <div className="page fin">
      <FinHead
        eyebrow="Finance"
        title="Value stream"
        sub="The finance value chain from L1 towers down to L3 activities. Signals show where automation creates the most value first."
      />

      <div className="fin-toolbar">
        <div className="chips fin-towers" role="tablist" aria-label="Finance towers">
          {towers.map((t) => {
            const soon = COMING_SOON_TOWERS.has(t.id);
            const on = t.id === tower.id;
            const dot = <span className={`fin-dot ${focusLevelSingle(t.priority)}`} aria-hidden="true" />;
            return soon ? (
              <span key={t.id} className="chip fin-chip-off" aria-disabled="true" title={`${t.name}: coming soon`}>
                {dot}
                {t.name}
                <span className="fin-soon">Soon</span>
              </span>
            ) : (
              <Link key={t.id} href={streamHref({ ...keep, tower: t.id })} role="tab" aria-selected={on} className={`chip${on ? " on" : ""}`}>
                {dot}
                {t.name}
              </Link>
            );
          })}
        </div>
        <SignalLegend />
      </div>

      {theme && (
        <div className="fin-filter">
          <span>Showing towers linked to <b>{theme.name}</b></span>
          <Link href={streamHref({ tower: tower.id })} className="icon-btn" aria-label="Show all towers">
            <FinIcon name="x" size={13} />
          </Link>
        </div>
      )}

      <nav className="fin-crumbs" aria-label="Where you are">
        <Link href={streamHref(keep)}>Finance landscape</Link>
        <span aria-hidden="true">›</span>
        {area ? <Link href={streamHref({ ...keep, tower: tower.id })}>{tower.name}</Link> : <b aria-current="page">{tower.name}</b>}
        {area && (
          <>
            <span aria-hidden="true">›</span>
            {activity ? <Link href={streamHref({ ...keep, tower: tower.id, area: area.id })}>{area.name}</Link> : <b aria-current="page">{area.name}</b>}
          </>
        )}
        {activity && (
          <>
            <span aria-hidden="true">›</span>
            <b aria-current="page">{activity.name}</b>
          </>
        )}
      </nav>

      {!area && (matrix ? <Matrix tower={tower} m={matrix} box={p.box} keep={keep} agents={p.agents} apps={p.apps} timezone={p.timezone} /> : <AreaGrid tower={tower} keep={keep} />)}

      {area && !activity && (
        <div className="fin-grid fin-grid-3">
          {area.l3.map((act) => (
            <Link key={act.id} href={streamHref({ ...keep, tower: tower.id, area: area.id, activity: act.id })} className="fin-card fin-heat">
              <Signal level={focusLevel(act.potential, act.impact)} />
              <b className="fin-heat-name">
                {act.name}
                {act.flagship && <span className="fin-star"><FinIcon name="star" size={11} filled /> Deep dive ready</span>}
              </b>
              <span className="fin-small dim">
                Automation potential <b>{act.potential}</b> · Business impact <b>{act.impact}</b>
              </span>
              <span className="fin-more">Open deep dive <FinIcon name="arrow-right" size={12} /></span>
            </Link>
          ))}
        </div>
      )}

      {activity && <DeepDiveView id={activity.id} />}
    </div>
  );
}

/* ── towers without a matrix: a grid of L2 areas ────────────────────────── */

function AreaGrid({ tower, keep }: { tower: Tower; keep: StreamParams }) {
  return (
    <div className="fin-grid fin-grid-3">
      {tower.l2.map((area) => (
        <div key={area.id} className="fin-card fin-heat">
          <Signal level={focusLevel(area.potential, area.impact)} />
          <Link href={streamHref({ ...keep, tower: tower.id, area: area.id })} className="fin-heat-name fin-stretch">
            {area.name}
          </Link>
          <div className="fin-l3s">
            {area.l3.slice(0, 5).map((act) => (
              <Link key={act.id} href={streamHref({ ...keep, tower: tower.id, area: area.id, activity: act.id })} className="fin-l3">
                <span className={`fin-dot ${focusLevel(act.potential, act.impact)}`} aria-hidden="true" />
                {act.name}
                {act.flagship && <FinIcon name="star" size={10} filled />}
              </Link>
            ))}
          </div>
          {area.l3.some((x) => x.flagship) && (
            <span className="fin-star"><FinIcon name="star" size={11} filled /> Deep dive ready</span>
          )}
        </div>
      ))}
    </div>
  );
}

/* ── P2P, O2C and R2R: the value-chain matrix ───────────────────────────── */

function Matrix({
  tower, m, box, keep, agents, apps, timezone,
}: { tower: Tower; m: MatrixConfig; box?: string | null; keep: StreamParams; agents: StreamAgent[]; apps: StreamApp[]; timezone: string }) {
  const here = { ...keep, tower: tower.id };
  const found = box ? findBox(m, box) : null;
  if (found) return <AppTiles tower={tower} m={m} code={box!} found={found} here={here} agents={agents} apps={apps} timezone={timezone} />;

  // How many agents, and how many apps, work in each column and box, from their Briefs.
  const colOf = (list: { boxes: string[] }[], code: string) => list.filter((a) => a.boxes.some((k) => inColumn(k, `${tower.id}:${code}`))).length;
  const boxOf = (list: { boxes: string[] }[], code: string) => list.filter((a) => a.boxes.includes(`${tower.id}:${code}`)).length;
  const inCol = (code: string) => colOf(agents, code);
  const inBox = (code: string) => boxOf(agents, code);
  // Each count shows only where there is something to count.
  const counted = m.columns.some((c) => inCol(c.code) > 0);
  const appsCounted = m.columns.some((c) => colOf(apps, c.code) > 0);

  return (
    <div className="panel fin-matrix">
      <div className="fin-matrix-legend">
        {counted && <span><span className="fin-count-key" aria-hidden="true">n</span> No. of agents</span>}
        {appsCounted && <span><span className="fin-count-key app" aria-hidden="true">n</span> No. of apps</span>}
        <span><span className="fin-star-key" aria-hidden="true">★</span> {m.starLabel}</span>
      </div>
      <div className="fin-matrix-scroll">
        <div className="fin-matrix-inner" style={{ ["--cols" as string]: m.columns.length }}>
          <div className="fin-phases">
            {m.phases.map((ph) => (
              <div key={ph.id} className="fin-phase" style={{ gridColumn: `span ${ph.columnIds.length}` }}>
                {ph.name}
              </div>
            ))}
          </div>
          <div className="fin-cols">
            {m.columns.map((col) => {
              const n = inCol(col.code);
              const na = colOf(apps, col.code);
              return (
              <div key={col.code} className="fin-col">
                <Link href={streamHref({ ...here, box: col.code })} className="fin-col-head" title={`${col.code} ${col.name}: see its agents and apps`}>
                  {(n > 0 || na > 0) && (
                    <span className="fin-col-counts">
                      {n > 0 && <span className="fin-col-count" title={`${n} ${n === 1 ? "agent works" : "agents work"} in ${col.name}`}>{n}</span>}
                      {na > 0 && <span className="fin-col-count app" title={`${na} ${na === 1 ? "app serves" : "apps serve"} ${col.name}`}>{na}</span>}
                    </span>
                  )}
                  <span className="fin-code">{col.code}</span>
                  <span className="fin-col-name">{col.name}</span>
                </Link>
                {col.items.map((it) => {
                  const b = inBox(it.code);
                  const ba = boxOf(apps, it.code);
                  return (
                    <Link key={it.code} href={streamHref({ ...here, box: it.code })} className={`fin-box${m.starred(col, it) ? " starred" : ""}`} title={`${it.code} ${it.name}`}>
                      <span className="fin-code">{it.code}</span>
                      <span className="fin-box-name">{it.name}</span>
                      {(b > 0 || ba > 0) && (
                        <span className="fin-box-counts">
                          {b > 0 && <span className="fin-box-count" title={`${b} ${b === 1 ? "agent" : "agents"}`}>{b}</span>}
                          {ba > 0 && <span className="fin-box-count app" title={`${ba} ${ba === 1 ? "app" : "apps"}`}>{ba}</span>}
                        </span>
                      )}
                    </Link>
                  );
                })}
              </div>
              );
            })}
          </div>
        </div>
      </div>
    </div>
  );
}

function AppTiles({
  tower, m, code, found, here, agents, apps, timezone,
}: {
  tower: Tower; m: MatrixConfig; code: string; found: NonNullable<ReturnType<typeof findBox>>; here: StreamParams; agents: StreamAgent[]; apps: StreamApp[]; timezone: string;
}) {
  const { openAgent, runAgent } = useFinance();
  // The agent open in the side panel, as on the Agents page.
  const [peekId, setPeekId] = useState<string | null>(null);
  const data = tilesFor(m, code);
  const name = found.item ? found.item.name : found.column.name;
  // A box shows its own agents; a column shows every agent in any of its boxes.
  const key = `${tower.id}:${code}`;
  const placed = (a: { boxes: string[] }) => (found.item ? a.boxes.includes(key) : a.boxes.some((k) => inColumn(k, key)));
  const mine = agents.filter(placed);
  const myApps = apps.filter(placed);
  // The app whose demo video or presentation is open.
  const [viewing, setViewing] = useState<{ app: StreamApp; kind: MediaKind } | null>(null);
  // SharePoint and OneDrive links open in a new tab; everything else shows over the page.
  const show = (app: StreamApp, kind: MediaKind) => {
    const m = app[kind];
    if (opensInNewTab(m)) window.open(m.url, "_blank", "noopener,noreferrer");
    else setViewing({ app, kind });
  };
  const blueprint = data.flagship ? streamHref({ theme: here.theme, tower: tower.id, area: data.subProcessId, activity: data.l3Id }) : null;

  return (
    <div className="fin-stack">
      <Link href={streamHref(here)} className="fin-back" title={`Back to the ${m.label} matrix`}>
        <FinIcon name="arrow-left" size={13} /> Back
      </Link>
      <div className="panel fin-app-head">
        <div>
          <div className="fin-tags">
            <span className="tag static">{found.column.phase}</span>
            {myApps.length > 0 && <span className="tag static">{myApps.length} {myApps.length === 1 ? "app" : "apps"}</span>}
            {mine.length > 0 && <span className="tag static">{mine.length} {mine.length === 1 ? "agent" : "agents"}</span>}
            {m.starred(found.column, found.item) && <span className="fin-star"><FinIcon name="star" size={11} filled /> {m.starLabel}</span>}
          </div>
          <h2 className="fin-app-title"><span className="fin-code">{code}</span> {name}</h2>
          <p className="sub">{data.description} Part of <b>{found.column.name}</b>.</p>
        </div>
      </div>

      <div className="fin-section-head">
        <h2>Apps</h2>
        <span className="fin-count">{myApps.length} {myApps.length === 1 ? "app" : "apps"}</span>
      </div>
      {myApps.length === 0 ? (
        <div className="panel fin-app-empty">
          <b>No apps serve this yet.</b>
          <p className="sub">An app appears here when its Brief places it in {found.item ? `${code} ${name}` : `a box of ${code} ${name}`} (Apps › Edit › Brief › Value Stream).</p>
        </div>
      ) : (
        // The same card as the Apps page's grid.
        <div className="al-cards">
          {myApps.map((a) => {
            const c = categoryOf(a.category);
            const boxes = found.item ? [] : a.boxes.filter((k) => inColumn(k, key)).map((k) => streamBox(k)).filter(Boolean);
            return (
              <div key={a.id} className="al-card ap-card-agent" style={{ ["--pc" as string]: c.colour }}>
                <div className="al-card-head">
                  <span className="al-tag al-proc ap-cat-tag" style={{ ["--pc" as string]: c.colour }}>{c.short}</span>
                </div>
                <div className="ap-card-name-row">
                  <AppTile icon={a.icon} category={a.category} size={36} />
                  <Link href={`/apps/${a.id}`} className="al-card-name" title={a.name}>{a.name}</Link>
                </div>
                <p className="al-card-desc" title={a.description || undefined}>{a.description || "No description yet"}</p>
                <div className="al-card-meta">
                  {boxes.map((b) => <span key={b!.key} className="al-type" title={b!.name}>{b!.code}</span>)}
                </div>
                <div className="al-card-foot">
                  <span />
                  <div className="al-actions">
                    <Link href={`/apps/${a.id}`} className="btn sm al-run" title={`Open ${a.name} in Agent Studio`}>
                      <OpenIcon /> Open
                    </Link>
                    <a className="icon-act" href={a.url} target="_blank" rel="noopener noreferrer" aria-label={`Open ${a.name} in a new tab`} title="Open in a new tab">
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
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}

      <div className="fin-section-head">
        <h2>Agents</h2>
        <span className="fin-count">{mine.length} {mine.length === 1 ? "agent" : "agents"}</span>
      </div>
      {mine.length === 0 ? (
        <div className="panel fin-app-empty">
          <b>No agents work here yet.</b>
          <p className="sub">An agent appears here when its Brief places it in {found.item ? `${code} ${name}` : `a box of ${code} ${name}`} (Brief › Value Stream).</p>
        </div>
      ) : (
        // The same card as the Agents page's grid.
        <div className="al-cards">
          {mine.map((a) => {
            const st = statusOf(a);
            const d = parseDomain(a.domain);
            const boxes = found.item ? [] : a.boxes.filter((k) => inColumn(k, key)).map((k) => streamBox(k)).filter(Boolean);
            return (
              <div
                key={a.id}
                className="al-card"
                style={{ ["--pc" as string]: processColour(d.process) }}
                onClick={(e) => !(e.target as HTMLElement).closest("a, button") && setPeekId(a.id)}
              >
                <div className="al-card-head">
                  <DomainTags a={d} />
                  <span className={`pill ${st.cls}`}>{st.label}</span>
                </div>
                <Link href={`/agents/${a.id}`} className="al-card-name" title={a.name}>{a.name}</Link>
                <p className="al-card-desc" title={a.purpose || undefined}>{a.purpose || "No description yet"}</p>
                <div className="al-card-meta">
                  {boxes.map((b) => <span key={b!.key} className="al-type" title={b!.name}>{b!.code}</span>)}
                  <LastRun a={a} tz={timezone} />
                </div>
                <div className="al-card-foot">
                  <span />
                  <div className="al-actions">
                    <Link href={`/agents/${a.id}/chat`} className="btn sm al-run" title={`Talk to ${a.name}`}>
                      <ChatIcon /> Chat
                    </Link>
                    <button className="icon-act" onClick={() => setPeekId(a.id)} aria-label={`Quick look at ${a.name}`} title="Quick look">
                      <EyeIcon />
                    </button>
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}
      {peekId && <QuickLook id={peekId} timezone={timezone} onClose={() => setPeekId(null)} />}
      {viewing && viewing.app[viewing.kind] && (
        <AppMediaViewer
          appId={viewing.app.id}
          appName={viewing.app.name}
          kind={viewing.kind}
          media={viewing.app[viewing.kind]!}
          onClose={() => setViewing(null)}
        />
      )}

      {data.applicationTiles.length > 0 && (
        <div className="fin-section-head">
          <h2>Applications &amp; automation engines</h2>
          <span className="fin-count">{data.applicationTiles.length} {data.applicationTiles.length === 1 ? "solution" : "solutions"}</span>
        </div>
      )}
      <div className="fin-grid fin-grid-2">
        {data.applicationTiles.map((app) => {
          const flagship = !!app.maturity?.includes("★");
          return (
            <article key={app.id} className={`panel fin-app${flagship ? " flagship" : ""}`}>
              <header className="fin-app-top">
                <div>
                  <div className="fin-tags">
                    <span className="tag static">{app.type}</span>
                    {flagship && <span className="fin-star"><FinIcon name="star" size={11} filled /> Flagship blueprint</span>}
                  </div>
                  <h3>{app.name}</h3>
                </div>
                <span className={`tag ${/prod|active/i.test(app.status) ? "green" : "static"}`}>{app.status}</span>
              </header>

              <ul className="fin-checks">
                {app.features.map((f, i) => (
                  <li key={i}><FinIcon name="check" size={13} />{f}</li>
                ))}
              </ul>

              {app.metrics && (
                <div className="fin-app-kpis">
                  {Object.entries(app.metrics).map(([k, v]) => (
                    <div key={k}>
                      <span>{k.replace(/([A-Z])/g, " $1").toLowerCase()}</span>
                      <b>{v}</b>
                    </div>
                  ))}
                </div>
              )}

              {!!app.agents?.length && (
                <div className="fin-app-agents">
                  <div className="eyebrow bare">Agents inside</div>
                  <div className="fin-agent-chips">
                    {app.agents.map((aid) => {
                      const a = AGENTS.find((x) => x.id === aid);
                      return (
                        <span key={aid} className="fin-agent-chip">
                          <FinIcon name="bot" size={13} />
                          <button className="fin-agent-name" onClick={() => openAgent(aid)} title="See this agent's profile">{a ? a.name : aid}</button>
                          <button className="fin-run" onClick={() => runAgent(aid)} aria-label={`Run ${a ? a.name : aid}`} title="Run in the test sandbox (demo)">
                            <FinIcon name="play" size={10} filled />
                          </button>
                        </span>
                      );
                    })}
                  </div>
                </div>
              )}

              <footer className="fin-row fin-app-foot">
                {app.agentUrl ? (
                  <a href={app.agentUrl} target="_blank" rel="noopener noreferrer" className="btn btn-primary btn-sm" title={`Open the live ${app.name} application in a new tab`}>
                    <FinIcon name="bot" size={13} /> Launch agent <FinIcon name="external" size={12} />
                  </a>
                ) : (
                  <button className="btn btn-primary btn-sm" onClick={() => runAgent(app.agents?.[0] || app.id)}>
                    <FinIcon name="bot" size={13} /> Launch agent
                  </button>
                )}
                {blueprint && <Link href={blueprint} className="btn btn-sm">Process deep dive</Link>}
              </footer>
            </article>
          );
        })}
      </div>
    </div>
  );
}

/* ── L3 deep dive ───────────────────────────────────────────────────────── */

function DeepDiveView({ id }: { id: string }) {
  const { openAgent, runAgent, notify } = useFinance();
  const dd = DEEPDIVES[id];
  if (!dd) {
    return (
      <div className="empty fin-empty">
        <h3>Deep dive in progress</h3>
        <p>This activity is scored on the heatmap, but its automation blueprint is still being written.</p>
        <button className="btn" onClick={() => notify("Request noted. We'll let you know when this blueprint is ready.", "ok")}>
          Request this blueprint
        </button>
      </div>
    );
  }

  return (
    <div className="fin-stack">
      <div className="fin-theme">
        <span className="eyebrow bare">Value theme</span>
        <p><b>{dd.theme}.</b> {dd.gap}.</p>
      </div>

      <section className="fin-section">
        <div className="fin-section-head">
          <h2>Agent-based solution</h2>
          <span className="fin-count">each step and who does it</span>
        </div>
        <div className="panel fin-flush">
          <ol className="fin-flow">
            {dd.steps.map((s, i) => {
              const a = s.agent ? AGENTS.find((x) => x.id === s.agent) : null;
              return (
                <li key={i} className="fin-flow-row">
                  <span className="fin-step-n">{i + 1}</span>
                  <b>{s.t}</b>
                  <OwnerTag type={s.o} />
                  <span className="fin-flow-act">
                    {a ? (
                      <>
                        <button className="btn btn-ghost btn-sm" onClick={() => openAgent(a.id)}>{a.name}</button>
                        <button className="btn btn-sm" onClick={() => runAgent(a.id)} title="Run in the test sandbox (demo)">
                          <FinIcon name="play" size={10} filled /> Run
                        </button>
                      </>
                    ) : (
                      <span className="fin-small dim">{s.o === "Human" ? "A person decides" : "No agent assigned yet"}</span>
                    )}
                  </span>
                </li>
              );
            })}
          </ol>
        </div>
      </section>

      <div className="fin-two">
        <section className="fin-section">
          <div className="fin-section-head"><h2>Today&rsquo;s friction</h2></div>
          <div className="panel">
            <ul className="fin-bullets">
              {dd.challenges.map((c, i) => <li key={i}>{c}</li>)}
            </ul>
          </div>
        </section>
        <section className="fin-section">
          <div className="fin-section-head"><h2>Solution features</h2></div>
          <div className="panel">
            <ul className="fin-checks">
              {dd.features.map((f, i) => <li key={i}><FinIcon name="check" size={13} />{f}</li>)}
            </ul>
          </div>
        </section>
      </div>

      <section className="fin-section">
        <div className="fin-section-head"><h2>Business case</h2></div>
        <div className="fin-benefit">
          <div className="fin-stat big"><span>Estimated impact</span><b>{dd.benefit.k1}</b><span>{dd.benefit.l1}</span></div>
          <div className="fin-stat big"><span>Operational improvement</span><b>{dd.benefit.k2}</b><span>{dd.benefit.l2}</span></div>
        </div>
        <div className="subcard fin-calc-note">
          <p><b>How it&rsquo;s calculated:</b> {dd.benefit.calc}</p>
          <ul className="fin-bullets">
            {dd.benefit.assumptions.map((x, i) => <li key={i}>{x}</li>)}
          </ul>
        </div>
      </section>

      <section className="fin-section">
        <div className="fin-section-head"><h2>Case study</h2></div>
        <div className="subcard fin-case">
          <span className="fin-avatar" aria-hidden="true">{dd.india.tag}</span>
          <div>
            <b>{dd.india.co}</b>
            <p>{dd.india.text}</p>
            <span className="fin-small dim">Source: {dd.india.src}</span>
          </div>
        </div>
      </section>
    </div>
  );
}
