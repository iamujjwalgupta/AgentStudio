// Loads a built use-case library (build.py) into a workspace: the Brief field
// lists, then the agents, published, each carrying its catalogue record.
//
//   node --env-file=.env scripts/usecase-library/import.mjs <library.json> --org "<workspace>" --owner <email> [--dry-run]
//
// Refuses when the workspace already has library agents or an agent with one of
// the names, so nothing is loaded twice. Each agent is checked the way the
// publish route checks it before anything is written, and the whole load is
// one transaction: it all lands or none of it does.
import fs from "fs";
import pg from "pg";

const args = process.argv.slice(2);
const opt = (name) => {
  const i = args.indexOf(name);
  return i >= 0 ? args[i + 1] : undefined;
};
const file = args.find((a, i) => !a.startsWith("--") && !["--org", "--owner"].includes(args[i - 1]));
const orgName = opt("--org");
const ownerEmail = opt("--owner");
const dryRun = args.includes("--dry-run");
if (!file || !orgName || !ownerEmail) {
  console.error('Usage: node --env-file=.env scripts/usecase-library/import.mjs <library.json> --org "<workspace>" --owner <email> [--dry-run]');
  process.exit(1);
}
if (!process.env.DATABASE_URL) {
  console.error("DATABASE_URL is not set.");
  process.exit(1);
}

// Tools a library agent may hold: low risk and needing no connection (src/lib/tools.ts).
const ALLOWED_TOOLS = new Set(["read_document", "write_file", "web_search", "fetch_url"]);
const FIELDS = ["persona", "archetype", "value_chain", "industry", "function", "sub_function"];
const BEHAVIOURS = ["analyst", "author", "operator", "sentinel"];

const { options, agents } = JSON.parse(fs.readFileSync(file, "utf8"));

function problems(spec) {
  const fails = [];
  if (!spec.name?.trim()) fails.push("no name");
  if (!spec.steps?.length || spec.steps.some((s) => !String(s).trim())) fails.push("an empty instruction step");
  if (!spec.tools?.length) fails.push("no tools");
  for (const t of spec.tools || []) {
    if (!ALLOWED_TOOLS.has(t.id)) fails.push(`tool ${t.id} is not allowed for library agents`);
    if (t.gate !== "auto" && t.gate !== "approval") fails.push(`tool ${t.id} has no gate`);
  }
  if (!BEHAVIOURS.includes(spec.archetype)) fails.push(`unknown behaviour ${spec.archetype}`);
  if (spec.trigger?.type !== "manual") fails.push("trigger must be manual");
  return fails;
}
const bad = agents.map((a) => [a.spec.name, problems(a.spec)]).filter(([, p]) => p.length);
if (bad.length) {
  for (const [n, p] of bad) console.error(`  ${n}: ${p.join("; ")}`);
  console.error(`${bad.length} agent(s) would not pass the publish checks. Nothing was written.`);
  process.exit(1);
}
const names = agents.map((a) => a.spec.name.trim().toLowerCase());
if (new Set(names).size !== names.length) {
  console.error("Two agents share a name. Nothing was written.");
  process.exit(1);
}
for (const f of FIELDS) {
  if (!Array.isArray(options?.[f])) {
    console.error(`The library has no list for ${f}. Nothing was written.`);
    process.exit(1);
  }
}

const client = new pg.Client({ connectionString: process.env.DATABASE_URL });
await client.connect();
try {
  const org = (await client.query(`select id, name, ai_key is not null as has_key from orgs where name = $1`, [orgName])).rows;
  if (org.length !== 1) throw new Error(`Expected one workspace named "${orgName}", found ${org.length}.`);
  const orgId = org[0].id;
  const owner = (
    await client.query(
      `select u.id, u.name from users u
        where lower(u.email) = lower($1)
          and (u.org_id = $2 or exists (select 1 from memberships m where m.user_id = u.id and m.org_id = $2))`,
      [ownerEmail, orgId],
    )
  ).rows[0];
  if (!owner) throw new Error(`No member ${ownerEmail} in "${orgName}".`);

  const existing = (await client.query(`select count(*)::int as n from agents where org_id = $1 and catalog is not null`, [orgId])).rows[0].n;
  if (existing) throw new Error(`"${orgName}" already has ${existing} library agents. Nothing was written.`);
  const clash = (await client.query(`select name from agents where org_id = $1 and lower(trim(name)) = any($2::text[])`, [orgId, names])).rows;
  if (clash.length) throw new Error(`Agents with these names already exist: ${clash.map((r) => r.name).join(", ")}. Nothing was written.`);

  const optionCount = FIELDS.reduce((n, f) => n + options[f].length, 0);
  console.log(
    `${agents.length} agents and ${optionCount} Brief field values → "${orgName}", owner ${owner.name}` +
      (org[0].has_key ? "" : " (warning: the workspace has no AI key, so the agents cannot run yet)"),
  );
  if (dryRun) {
    console.log("Dry run: nothing written.");
    process.exit(0);
  }

  await client.query("begin");
  let added = 0;
  for (const f of FIELDS) {
    for (const o of options[f]) {
      const r = await client.query(
        `insert into brief_options (org_id, field, value, behaviour, created_by) values ($1, $2, $3, $4, $5) on conflict do nothing`,
        [orgId, f, o.value, f === "archetype" ? o.behaviour : null, owner.id],
      );
      added += r.rowCount;
    }
  }
  for (const { spec, catalog } of agents) {
    const { rows } = await client.query(
      `insert into agents (org_id, name, description, archetype, status, owner_id, draft_spec, published_ver, catalog)
       values ($1, $2, $3, $4, 'published', $5, $6, 1, $7) returning id`,
      [orgId, spec.name, spec.purpose || "", spec.archetype, owner.id, JSON.stringify(spec), JSON.stringify(catalog)],
    );
    const note =
      catalog.sources.length > 1
        ? `Use case library ${catalog.agentCode}: consolidated from ${catalog.sources.length} use cases (S.No ${catalog.sources.map((s) => s.sNo).join(", ")}).`
        : `Use case library ${catalog.agentCode}: from use case S.No ${catalog.sources[0].sNo}.`;
    await client.query(`insert into agent_versions (agent_id, version, spec, note, created_by) values ($1, 1, $2, $3, $4)`, [
      rows[0].id,
      JSON.stringify(spec),
      note,
      owner.id,
    ]);
  }
  await client.query(
    `insert into audit_events (org_id, actor_id, actor_name, action, entity, entity_id, detail)
     values ($1::uuid, $2, $3, 'Imported use case library', 'workspace', $1::text, $4)`,
    [orgId, owner.id, owner.name, JSON.stringify({ agents: agents.length, briefValues: added, file: file.split(/[\\/]/).pop() })],
  );
  await client.query("commit");
  const n = (await client.query(`select count(*)::int as n from agents where org_id = $1 and catalog is not null`, [orgId])).rows[0].n;
  console.log(`Done: ${n} library agents published and ${added} Brief field values added in "${orgName}".`);
} catch (e) {
  await client.query("rollback").catch(() => {});
  console.error(e.message);
  process.exitCode = 1;
} finally {
  await client.end();
}
