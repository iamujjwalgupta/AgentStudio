import "../../agents/agents.css";
import "../../apps/apps.css";
import { requireUser } from "@/lib/auth";
import { q } from "@/lib/db";
import { listApps } from "@/lib/apps";
import ValueStreamView, { type StreamAgent, type StreamApp } from "@/components/finance/ValueStreamView";

export const dynamic = "force-dynamic";

type Q = Record<string, string | string[] | undefined>;
const one = (v: string | string[] | undefined) => (Array.isArray(v) ? v[0] : v) || null;

/** The finance value stream; where you are is kept in the address. */
export default async function ValueStreamPage({ searchParams }: { searchParams: Q }) {
  const u = await requireUser();
  // The workspace's agents placed in the value stream by their Brief, with what each box shows of them.
  const agents = await q<StreamAgent>(
    `select a.id, a.name, a.status, a.published_ver,
            coalesce(a.draft_spec->>'purpose', a.description) as purpose,
            a.draft_spec->>'domain' as domain,
            (select count(*)::int from runs r where r.agent_id = a.id) as run_count,
            lr.started_at as last_run_at, lr.status as last_run_status,
            nullif(trim(a.draft_spec->'profile'->>'archetype'), '') as archetype,
            a.draft_spec->'profile'->'streamBoxes' as boxes,
            coalesce((select jsonb_agg(jsonb_build_object('name', c->>'name', 'logo', c->>'logo'))
                        from jsonb_array_elements(case when jsonb_typeof(a.catalog->'companies') = 'array'
                                                       then a.catalog->'companies' else '[]'::jsonb end) c), '[]'::jsonb) as companies,
            case when jsonb_typeof(a.catalog->'sources') = 'array' then greatest(jsonb_array_length(a.catalog->'sources'), 1) else 1 end as implementations
       from agents a
       left join lateral (
         select r.started_at, r.status from runs r where r.agent_id = a.id order by r.started_at desc limit 1
       ) lr on true
      where a.org_id = $1 and a.status <> 'retired'
        and jsonb_typeof(a.draft_spec->'profile'->'streamBoxes') = 'array'
        and jsonb_array_length(a.draft_spec->'profile'->'streamBoxes') > 0
      order by lower(a.name)`,
    [u.orgId],
  ).catch(() => [] as StreamAgent[]);
  // Apps (not Platforms) placed in the value stream by their Brief, the same way.
  const apps: StreamApp[] = (await listApps(u.orgId, "apps").catch(() => []))
    .map((a) => ({ ...a, boxes: a.profile?.streamBoxes ?? [] }))
    .filter((a) => a.boxes.length > 0)
    .sort((a, b) => a.name.localeCompare(b.name));

  return (
    <ValueStreamView
      theme={one(searchParams.theme)}
      tower={one(searchParams.tower)}
      area={one(searchParams.area)}
      activity={one(searchParams.activity)}
      box={one(searchParams.box)}
      agents={agents}
      apps={apps}
      timezone={u.timezone}
    />
  );
}
