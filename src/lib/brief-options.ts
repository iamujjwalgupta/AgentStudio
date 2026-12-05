import { pool, q } from "./db";
import { BRIEF_FIELDS, domainFromProfile, emptyOptions, sameValue, type AgentProfile, type BriefFieldId, type BriefOptions } from "./brief-fields";

/**
 * A workspace's Brief field choices, each list in alphabetical order. With
 * withUsage, each value also carries how many agents use it, for the admin page.
 */
export async function briefOptions(orgId: string, withUsage = false): Promise<BriefOptions> {
  const rows = await q<any>(
    `select id, field, value, behaviour from brief_options where org_id = $1 order by field, lower(value)`,
    [orgId],
  );
  const out = emptyOptions();
  for (const r of rows) (out as any)[r.field]?.push({ id: r.id, value: r.value, behaviour: r.behaviour ?? null });

  if (withUsage) {
    // One pass over the workspace's agents: every profile value, counted per field.
    const used = await q<any>(
      `select f.field, lower(v.value) as value, count(distinct a.id)::int as n
         from agents a
         cross join lateral (values
           ('persona', 'personas'), ('value_chain', 'valueChains'), ('industry', 'industries'),
           ('function', 'functions'), ('sub_function', 'subFunctions')) as f(field, key)
         cross join lateral jsonb_array_elements_text(
           case when jsonb_typeof(a.draft_spec->'profile'->f.key) = 'array' then a.draft_spec->'profile'->f.key else '[]'::jsonb end
         ) as v(value)
        where a.org_id = $1 and a.status <> 'retired'
        group by 1, 2
       union all
       select 'archetype', lower(a.draft_spec->'profile'->>'archetype'), count(*)::int
         from agents a
        where a.org_id = $1 and a.status <> 'retired' and coalesce(a.draft_spec->'profile'->>'archetype', '') <> ''
        group by 2`,
      [orgId],
    );
    const count = new Map(used.map((u) => [`${u.field}|${u.value}`, u.n]));
    for (const f of BRIEF_FIELDS) {
      for (const o of out[f.id]) o.agents = count.get(`${f.id}|${o.value.toLowerCase()}`) ?? 0;
    }
  }
  return out;
}

const PROFILE_KEY: Record<BriefFieldId, keyof AgentProfile> = {
  persona: "personas",
  archetype: "archetype",
  value_chain: "valueChains",
  industry: "industries",
  function: "functions",
  sub_function: "subFunctions",
};

/** Tidies a typed value; a value chain is a short code like P2P, because the Agents list reads it out of the domain. */
export function cleanOptionValue(field: BriefFieldId, raw: unknown): { value: string } | { error: string } {
  const value = String(raw ?? "").trim().replace(/\s+/g, " ").slice(0, 200);
  if (!value) return { error: "Type a value." };
  if (field === "value_chain") {
    const code = value.toUpperCase();
    if (!/^[A-Z0-9]{2,6}$/.test(code)) return { error: "A value chain is a code of 2 to 6 letters or digits, such as P2P or O2C." };
    return { value: code };
  }
  return { value };
}

/** A profile with one value swapped for another, or null when it does not hold the old value. */
function swapped(profile: AgentProfile | undefined, key: keyof AgentProfile, from: string, to: string): AgentProfile | null {
  if (!profile) return null;
  const cur = profile[key];
  if (typeof cur === "string") return sameValue(cur, from) ? { ...profile, [key]: to } : null;
  if (!Array.isArray(cur) || !cur.some((v) => sameValue(v, from))) return null;
  const next: string[] = [];
  for (const v of cur) {
    const w = sameValue(v, from) ? to : v;
    if (!next.some((x) => sameValue(x, w))) next.push(w);
  }
  return { ...profile, [key]: next };
}

/** A spec with the value renamed in its profile, and its domain rewritten when the domain came from the profile. */
function renamedSpec(spec: any, key: keyof AgentProfile, from: string, to: string): any | null {
  const profile = swapped(spec?.profile, key, from, to);
  if (!profile) return null;
  const domainFollows = (spec.domain ?? "") === domainFromProfile(spec.profile);
  return { ...spec, profile, ...(domainFollows ? { domain: domainFromProfile(profile) } : {}) };
}

/**
 * Renames a value in a workspace's list and on every agent that uses it, both
 * the draft and the live version, in one transaction.
 */
export async function renameBriefOption(
  orgId: string,
  id: string,
  raw: unknown,
): Promise<{ ok: true; field: BriefFieldId; from: string; to: string; agents: number } | { ok: false; status: number; error: string }> {
  const client = await pool.connect();
  try {
    await client.query("begin");
    const opt = (await client.query(`select field, value from brief_options where id = $1 and org_id = $2 for update`, [id, orgId])).rows[0];
    if (!opt) {
      await client.query("rollback");
      return { ok: false, status: 404, error: "Not found" };
    }
    const field = opt.field as BriefFieldId;
    const cleaned = cleanOptionValue(field, raw);
    if ("error" in cleaned) {
      await client.query("rollback");
      return { ok: false, status: 400, error: cleaned.error };
    }
    const from: string = opt.value;
    const to = cleaned.value;
    if (from === to) {
      await client.query("rollback");
      return { ok: true, field, from, to, agents: 0 };
    }
    try {
      await client.query(`update brief_options set value = $3 where id = $1 and org_id = $2`, [id, orgId, to]);
    } catch (e: any) {
      await client.query("rollback");
      if (e.code === "23505") return { ok: false, status: 409, error: `“${to}” is already in the list.` };
      throw e;
    }

    const key = PROFILE_KEY[field];
    const agents = (
      await client.query(
        `select a.id, a.draft_spec, a.published_ver, v.spec as live_spec
           from agents a
           left join agent_versions v on v.agent_id = a.id and v.version = a.published_ver
          where a.org_id = $1 and a.draft_spec ? 'profile'`,
        [orgId],
      )
    ).rows;
    let changed = 0;
    for (const a of agents) {
      const draft = renamedSpec(a.draft_spec, key, from, to);
      const live = a.live_spec ? renamedSpec(a.live_spec, key, from, to) : null;
      if (draft) {
        await client.query(`update agents set draft_spec = $2 where id = $1`, [a.id, JSON.stringify(draft)]);
      }
      if (live) {
        await client.query(`update agent_versions set spec = $3 where agent_id = $1 and version = $2`, [a.id, a.published_ver, JSON.stringify(live)]);
      }
      if (draft || live) changed++;
    }
    await client.query("commit");
    return { ok: true, field, from, to, agents: changed };
  } catch (e) {
    await client.query("rollback").catch(() => {});
    throw e;
  } finally {
    client.release();
  }
}
