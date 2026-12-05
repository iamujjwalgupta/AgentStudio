import { q } from "./db";

/**
 * One page of the Agents list, filtered, searched and sorted in the database.
 *
 * The list used to receive every agent with its full spec (about 1.7 MB for 500
 * agents) and filter in the browser. It needs a handful of small fields per row,
 * and only the rows on screen, so that is all this returns.
 *
 * Domains are written "Industry · CODE (function)", e.g. "Automobile · P2P (Vendor
 * Payment Excise)". They are split here into industry, process code and function,
 * which is what the list shows and filters on; a free-text domain ("financial
 * close") has no industry or code and is shown as written.
 */

export type AgentRow = {
  id: string;
  name: string;
  description: string;
  archetype: string;
  status: string;
  published_ver: number | null;
  run_count: number;
  domain: string | null;
  industry: string | null;
  process: string | null;
  process_name: string | null;
  next_run_at: string | null;
  schedule_caveat: string;
  last_run_at: string | null;
  last_run_status: string | null;
  pending_approvals: number;
  /** Who created it: they may delete it while it has never been published. */
  owner_id: string | null;
  /** The archetype chosen in its Brief, e.g. "Pattern Identifiers"; null when none is. */
  biz_archetype: string | null;
};

export type AgentListQuery = {
  q?: string;
  archetype?: string;
  status?: string;
  industry?: string;
  /** A Function from the Brief, e.g. "Finance & Accounting". */
  fn?: string;
  /** A Persona from the Brief. */
  persona?: string;
  process?: string;
  /** A Value Stream column ("p2p:5.9"), or "none" for agents in no box. */
  stream?: string;
  /** A summary-bar shortcut: scheduled, recent (ran in the last 7 days) or awaiting (approval). */
  flag?: string;
  sort?: string;
  page?: number;
  pageSize?: number;
  /** Include the summary bar and filter counts. Off when only paging or filtering. */
  meta?: boolean;
};

export type AgentListSummary = {
  /**
   * Where the workspace's agents are in use: a library agent counts once per
   * client use case it was built from, any other agent once. Retired ones are left out.
   */
  implementations: number;
  /** Agents that are not retired. */
  agents: number;
  /** Distinct client companies behind the library agents. */
  clients: number;
  live: number;
  drafts: number;
  scheduled: number;
  ranThisWeek: number;
  awaiting: number;
  retired: number;
};

export type AgentListFacets = {
  /** Agents per Brief archetype; "" counts those without one. */
  types: Record<string, number>;
  industries: { name: string; count: number }[];
  /** Agents per Brief Function and Persona, most agents first. */
  functions: { name: string; count: number }[];
  personas: { name: string; count: number }[];
  processes: { code: string; count: number; live: number; functions: string[]; industries: string[] }[];
  /** Agents with no value chain. */
  otherProcess: number;
  /** Agents per Value Stream column ("p2p:5.9"), from their Briefs; "" counts those in no box. */
  stream: Record<string, number>;
};

export type AgentListPage = {
  agents: AgentRow[];
  /** Rows matching the filters, across all pages. */
  total: number;
  /** Every agent in the workspace, for "n of N". */
  totalAll: number;
  retiredCount: number;
  page: number;
  pageSize: number;
  /** Present when requested with meta (the default); the list keeps the last ones otherwise. */
  summary?: AgentListSummary;
  facets?: AgentListFacets;
};

const STATUSES = ["published", "draft", "retired", "all"];
const FLAGS = ["scheduled", "recent", "awaiting"];
export const PAGE_SIZES = [10, 25, 50, 100];
export const DEFAULT_PAGE_SIZE = 25;

const ORDER: Record<string, string> = {
  updated: "b.updated_at desc",
  name: "lower(b.name) asc, b.updated_at desc",
  lastrun: "lr.started_at desc nulls last, b.updated_at desc",
  runs: "run_count desc, b.updated_at desc",
  domain: "lower(coalesce(b.domain, '')) asc, b.updated_at desc",
};

// Parsing the domain once, in SQL, so filters and facets agree with what is shown.
//
// The filters read what the Brief says: the archetype, industries and value
// chains chosen there (spec.profile). An agent from before those fields falls
// back to the industry and value chain written in its domain.
const BASE = `
  select x.*,
         case when jsonb_typeof(x.profile->'industries') = 'array' and jsonb_array_length(x.profile->'industries') > 0
                then x.profile->'industries'
              when x.industry is not null then jsonb_build_array(x.industry)
              else '[]'::jsonb end as industries,
         case when jsonb_typeof(x.profile->'valueChains') = 'array' and jsonb_array_length(x.profile->'valueChains') > 0
                then x.profile->'valueChains'
              when x.process is not null then jsonb_build_array(x.process)
              else '[]'::jsonb end as value_chains,
         case when jsonb_typeof(x.profile->'functions') = 'array' then x.profile->'functions' else '[]'::jsonb end as functions,
         case when jsonb_typeof(x.profile->'personas') = 'array' then x.profile->'personas' else '[]'::jsonb end as personas,
         nullif(trim(x.profile->>'archetype'), '') as biz_archetype,
         case when jsonb_typeof(x.profile->'streamBoxes') = 'array' then x.profile->'streamBoxes' else '[]'::jsonb end as stream_boxes
    from (
  select a.id, a.name, a.description, a.archetype, a.status, a.published_ver, a.next_run_at,
         a.schedule_caveat, a.updated_at, a.owner_id,
         a.catalog,
         a.draft_spec->'profile' as profile,
         a.draft_spec->>'domain' as domain,
         nullif(split_part(a.draft_spec->>'domain', ' · ', 1), coalesce(a.draft_spec->>'domain', '')) as industry,
         substring(a.draft_spec->>'domain' from '· *([A-Za-z0-9]{2,6}) *(?:\\(|$)') as process,
         substring(a.draft_spec->>'domain' from '· *[A-Za-z0-9]{2,6} *\\(([^)]*)\\)') as process_name
    from agents a
   where a.org_id = $1) x`;

/** Escapes LIKE wildcards so a search for "50%" means the text, not a pattern. */
const likeEscape = (s: string) => s.replace(/[\\%_]/g, (c) => `\\${c}`);

export async function listAgentsPage(orgId: string, query: AgentListQuery): Promise<AgentListPage> {
  const status = STATUSES.includes(query.status ?? "") ? query.status! : "all";
  // A business archetype from the Brief ("Pattern Identifiers"), "none" for agents without one, or "all".
  const archetype = String(query.archetype ?? "").trim().slice(0, 120) || "all";
  const flag = FLAGS.includes(query.flag ?? "") ? query.flag! : "";
  const sort = ORDER[query.sort ?? ""] ? query.sort! : "updated";
  const pageSize = PAGE_SIZES.includes(Number(query.pageSize)) ? Number(query.pageSize) : DEFAULT_PAGE_SIZE;
  const needle = String(query.q ?? "").trim().slice(0, 200);
  const industry = String(query.industry ?? "").trim().slice(0, 100);
  const fn = String(query.fn ?? "").trim().slice(0, 200);
  const persona = String(query.persona ?? "").trim().slice(0, 200);
  const process = String(query.process ?? "").trim().slice(0, 20);
  const stream = /^[a-z0-9]{2,12}:\d+(\.\d+)*$/.test(String(query.stream ?? "")) || query.stream === "none" ? String(query.stream) : "";

  const where: string[] = [];
  const params: any[] = [orgId];
  const add = (v: any) => {
    params.push(v);
    return `$${params.length}`;
  };
  if (status !== "all") where.push(`b.status = ${add(status)}`);
  if (archetype === "none") where.push("b.biz_archetype is null");
  else if (archetype !== "all") where.push(`lower(b.biz_archetype) = lower(${add(archetype)})`);
  if (industry) where.push(`b.industries ? ${add(industry)}`);
  if (fn) where.push(`b.functions ? ${add(fn)}`);
  if (persona) where.push(`b.personas ? ${add(persona)}`);
  if (stream === "none") where.push("jsonb_array_length(b.stream_boxes) = 0");
  else if (stream) {
    const s = add(stream);
    // In the column itself or any box under it: "p2p:5.9" holds "p2p:5.9.2" but not "p2p:5.10".
    where.push(`exists (select 1 from jsonb_array_elements_text(b.stream_boxes) k where k = ${s} or k like ${s} || '.%')`);
  }
  if (process === "other") where.push("jsonb_array_length(b.value_chains) = 0");
  else if (process) where.push(`b.value_chains ? ${add(process)}`);
  if (flag === "scheduled") where.push("b.next_run_at is not null and b.status = 'published'");
  if (flag === "recent") where.push("exists (select 1 from runs r where r.agent_id = b.id and r.started_at > now() - interval '7 days')");
  if (flag === "awaiting") {
    where.push(`exists (select 1 from approvals ap join runs r on r.id = ap.run_id
                         where r.agent_id = b.id and ap.status = 'pending')`);
  }
  if (needle) {
    const p = add(`%${likeEscape(needle)}%`);
    // A library agent is also found by anything in its catalogue record: company,
    // persona, integration, theme, feature …
    where.push(
      `(b.name ilike ${p} or b.description ilike ${p} or coalesce(b.domain, '') ilike ${p} or b.archetype ilike ${p}
        or coalesce(b.biz_archetype, '') ilike ${p} or coalesce(b.profile::text, '') ilike ${p}
        or coalesce(b.catalog::text, '') ilike ${p})`,
    );
  }
  const filter = where.length ? where.join(" and ") : "true";

  const counts = await q<any>(
    `with b as (${BASE})
     select count(*) filter (where ${filter})::int as total,
            count(*)::int as total_all,
            count(*) filter (where b.status = 'retired')::int as retired
       from b`,
    params,
  );
  const total = counts[0]?.total ?? 0;
  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  const page = Math.min(Math.max(1, Math.floor(Number(query.page) || 1)), totalPages);

  const limit = add(pageSize);
  const offset = add((page - 1) * pageSize);
  const agents = await q<AgentRow>(
    `with b as (${BASE})
     select b.id, b.name, b.description, b.archetype, b.biz_archetype, b.status, b.published_ver, b.next_run_at, b.owner_id,
            b.schedule_caveat, b.domain, b.industry, b.process, b.process_name,
            (select count(*)::int from runs r where r.agent_id = b.id) as run_count,
            lr.started_at as last_run_at, lr.status as last_run_status,
            (select count(*)::int from approvals ap join runs r on r.id = ap.run_id
              where r.agent_id = b.id and ap.status = 'pending') as pending_approvals
       from b
       left join lateral (
         select r.started_at, r.status from runs r where r.agent_id = b.id order by r.started_at desc limit 1
       ) lr on true
      where ${filter}
      order by ${ORDER[sort]}
      limit ${limit} offset ${offset}`,
    params,
  );

  const [summary, facets] =
    query.meta === false ? [undefined, undefined] : await Promise.all([summaryFor(orgId), facetsFor(orgId)]);
  return {
    agents,
    total,
    totalAll: counts[0]?.total_all ?? 0,
    retiredCount: counts[0]?.retired ?? 0,
    page,
    pageSize,
    summary,
    facets,
  };
}

/** The numbers in the summary bar, across the whole workspace. */
async function summaryFor(orgId: string): Promise<AgentListSummary> {
  const r = await q<any>(
    `select count(*) filter (where a.status = 'published')::int as live,
            count(*) filter (where a.status = 'draft')::int as drafts,
            count(*) filter (where a.status = 'published' and a.next_run_at is not null)::int as scheduled,
            count(*) filter (where a.status = 'retired')::int as retired,
            count(*) filter (where exists (
              select 1 from runs r where r.agent_id = a.id and r.started_at > now() - interval '7 days'))::int as ran_this_week,
            count(*) filter (where exists (
              select 1 from approvals ap join runs r on r.id = ap.run_id
               where r.agent_id = a.id and ap.status = 'pending'))::int as awaiting,
            count(*) filter (where a.status <> 'retired')::int as agents,
            coalesce(sum(case when jsonb_typeof(a.catalog->'sources') = 'array'
                              then greatest(jsonb_array_length(a.catalog->'sources'), 1) else 1 end)
                     filter (where a.status <> 'retired'), 0)::int as implementations,
            (select count(distinct lower(trim(c->>'name')))::int
               from agents a2
               cross join lateral jsonb_array_elements(
                 case when jsonb_typeof(a2.catalog->'companies') = 'array' then a2.catalog->'companies' else '[]'::jsonb end) c
              where a2.org_id = $1 and a2.status <> 'retired') as clients
       from agents a where a.org_id = $1`,
    [orgId],
  );
  const s = r[0] ?? {};
  return {
    implementations: s.implementations ?? 0,
    agents: s.agents ?? 0,
    clients: s.clients ?? 0,
    live: s.live ?? 0,
    drafts: s.drafts ?? 0,
    scheduled: s.scheduled ?? 0,
    ranThisWeek: s.ran_this_week ?? 0,
    awaiting: s.awaiting ?? 0,
    retired: s.retired ?? 0,
  };
}

/** Counts for the type, industry and process filters, over every agent, as the default list shows retired ones too. */
async function facetsFor(orgId: string): Promise<AgentListFacets> {
  // Agents per value of one of the Brief's list fields, most agents first.
  const perValue = (col: "industries" | "functions" | "personas") =>
    q<any>(
      `with b as (${BASE}) select i as name, count(*)::int as count
         from b cross join jsonb_array_elements_text(b.${col}) as i group by 1 order by 2 desc, 1`,
      [orgId],
    );
  const [types, industries, functions, personas, processes, other, stream] = await Promise.all([
    q<any>(`with b as (${BASE}) select coalesce(biz_archetype, '') as archetype, count(*)::int as n from b group by 1`, [orgId]),
    perValue("industries"),
    perValue("functions"),
    perValue("personas"),
    // Each value chain's most common sub-functions and industries, not the first ones alphabetically.
    q<any>(
      `with b as (${BASE}),
            vc as (select b.*, v.code from b cross join jsonb_array_elements_text(b.value_chains) as v(code))
       select p.code, count(*)::int as count,
              count(*) filter (where p.status = 'published')::int as live,
              (select array_agg(x.process_name order by x.n desc, x.process_name) from (
                 select l.process_name, count(*) as n from vc l
                  where l.code = p.code and l.process_name is not null
                  group by 1 order by 2 desc, 1 limit 3) x) as functions,
              (select array_agg(y.i order by y.n desc, y.i) from (
                 select i, count(*) as n from vc l cross join jsonb_array_elements_text(l.industries) as i
                  where l.code = p.code
                  group by 1 order by 2 desc, 1 limit 4) y) as industries
         from vc p group by p.code order by 2 desc, 1`,
      [orgId],
    ),
    q<any>(`with b as (${BASE}) select count(*)::int as n from b where jsonb_array_length(b.value_chains) = 0`, [orgId]),
    // Agents per Value Stream column: each box key cut back to "<tower>:<a>.<b>".
    q<any>(
      `with b as (${BASE})
       select coalesce(substring(k from '^([a-z0-9]+:[0-9]+[.][0-9]+)'), '') as col, count(distinct b.id)::int as n
         from b left join lateral jsonb_array_elements_text(b.stream_boxes) k on true
        group by 1`,
      [orgId],
    ),
  ]);
  return {
    types: Object.fromEntries(types.map((t) => [t.archetype, t.n])),
    industries,
    functions,
    personas,
    processes: processes.map((p) => ({ ...p, functions: p.functions ?? [], industries: p.industries ?? [] })),
    otherProcess: other[0]?.n ?? 0,
    stream: Object.fromEntries(stream.map((r) => [r.col, r.n])),
  };
}

/* ── for the Brief step's pickers ──────────────────────────── */

export type TaxonomyRow = { industry: string | null; process: string | null; process_name: string | null; n: number };

/**
 * Every industry, process and function combination in use, with how many agents
 * use it. The Brief step builds its Industry, Process and Function choices from
 * this, so a new agent is described the way the list already parses.
 */
export async function domainTaxonomy(orgId: string): Promise<TaxonomyRow[]> {
  return q<TaxonomyRow>(
    `with b as (${BASE})
     select industry, process, process_name, count(*)::int as n
       from b
      where b.status <> 'retired' and (industry is not null or process is not null)
      group by 1, 2, 3
      order by n desc`,
    [orgId],
  );
}

/** Live agents in the same industry and/or process, whose brief can be copied. */
export async function similarAgents(
  orgId: string,
  { industry, process, exclude }: { industry?: string; process?: string; exclude?: string },
): Promise<{ id: string; name: string; brief: string; domain: string | null }[]> {
  const params: any[] = [orgId];
  const where = ["b.status = 'published'", "coalesce(a2.draft_spec->>'brief', '') <> ''"];
  if (industry) {
    params.push(industry);
    where.push(`b.industry = $${params.length}`);
  }
  if (process) {
    params.push(process);
    where.push(`b.process = $${params.length}`);
  }
  if (exclude) {
    params.push(exclude);
    where.push(`b.id <> $${params.length}::uuid`);
  }
  return q<any>(
    `with b as (${BASE})
     select b.id, b.name, a2.draft_spec->>'brief' as brief, b.domain
       from b join agents a2 on a2.id = b.id
      where ${where.join(" and ")}
      order by b.updated_at desc
      limit 12`,
    params,
  );
}

/** Another agent in the workspace with this name, ignoring case and outer spaces. */
export async function agentNamed(orgId: string, name: string, exclude?: string): Promise<{ id: string; name: string } | null> {
  const rows = await q<any>(
    `select id, name from agents
      where org_id = $1 and lower(trim(name)) = lower(trim($2)) and ($3::uuid is null or id <> $3::uuid)
      limit 1`,
    [orgId, name, exclude || null],
  );
  return rows[0] ?? null;
}

/* ── for the Instructions step's skill suggestions ─────────── */

export type SkillUsageRow = { skill_id: string; process: string | null; n: number };

/**
 * How many agents that are not retired hold each skill, split by process code.
 * Summed it is "used by N agents"; for one process it is what agents doing the
 * same work reach for, which is the best hint for a new one.
 */
export async function skillUsage(orgId: string): Promise<SkillUsageRow[]> {
  return q<SkillUsageRow>(
    `with b as (${BASE})
     select s.skill_id, b.process, count(*)::int as n
       from b
       join agents a2 on a2.id = b.id
       cross join lateral jsonb_array_elements_text(
         case when jsonb_typeof(a2.draft_spec->'skills') = 'array' then a2.draft_spec->'skills' else '[]'::jsonb end
       ) as s(skill_id)
      where b.status <> 'retired'
      group by 1, 2`,
    [orgId],
  );
}
