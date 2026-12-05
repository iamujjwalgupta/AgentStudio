// Places library agents in the finance Value Stream: sets each agent's Brief
// Value Stream boxes (spec.profile.streamBoxes) from a reviewed mapping, on the
// draft and the live version alike, so publishing is not needed.
//
//   node --env-file=.env scripts/usecase-library/apply-value-stream.mjs <mapping.json> --org "<workspace>" [--dry-run]
//
// mapping.json: { "<agent id, e.g. AGT-FIN-001-01>": ["p2p:5.12.2", ...], ... }.
// Box keys are checked against the matrices; agents not in the file are left as
// they are. One transaction: it all lands or none of it does.
import fs from "fs";
import pg from "pg";
import { P2P_MATRIX_COLUMNS } from "../../src/lib/finance/data/p2pMatrix.js";
import { O2C_MATRIX_COLUMNS } from "../../src/lib/finance/data/o2cMatrix.js";
import { R2R_MATRIX_COLUMNS } from "../../src/lib/finance/data/r2rMatrix.js";

const args = process.argv.slice(2);
const file = args.find((a, i) => !a.startsWith("--") && args[i - 1] !== "--org");
const orgName = args[args.indexOf("--org") + 1];
const dryRun = args.includes("--dry-run");
if (!file || !args.includes("--org") || !orgName) {
  console.error('Usage: node --env-file=.env scripts/usecase-library/apply-value-stream.mjs <mapping.json> --org "<workspace>" [--dry-run]');
  process.exit(1);
}

const known = new Set(
  [["p2p", P2P_MATRIX_COLUMNS], ["o2c", O2C_MATRIX_COLUMNS], ["r2r", R2R_MATRIX_COLUMNS]].flatMap(([t, cols]) =>
    cols.flatMap((c) => c.items.map((i) => `${t}:${i.code}`)),
  ),
);
const mapping = JSON.parse(fs.readFileSync(file, "utf8"));
const unknown = Object.entries(mapping).flatMap(([a, keys]) => keys.filter((k) => !known.has(k)).map((k) => `${a} → ${k}`));
if (unknown.length) {
  console.error(`These boxes are not in the matrices: ${unknown.join(", ")}. Nothing was written.`);
  process.exit(1);
}

const client = new pg.Client({ connectionString: process.env.DATABASE_URL });
await client.connect();
try {
  const org = (await client.query(`select id from orgs where name = $1`, [orgName])).rows;
  if (org.length !== 1) throw new Error(`Expected one workspace named "${orgName}", found ${org.length}.`);
  const agents = (
    await client.query(
      `select a.id, a.name, a.published_ver, a.catalog->>'agentCode' as code from agents a
        where a.org_id = $1 and a.catalog->>'agentCode' = any($2::text[])`,
      [org[0].id, Object.keys(mapping)],
    )
  ).rows;
  const missing = Object.keys(mapping).filter((c) => !agents.some((a) => a.code === c));
  if (missing.length) throw new Error(`No agent with these ids in "${orgName}": ${missing.join(", ")}. Nothing was written.`);
  console.log(`${agents.length} agents → ${Object.values(mapping).flat().length} Value Stream boxes in "${orgName}"`);
  if (dryRun) {
    console.log("Dry run: nothing written.");
    process.exit(0);
  }
  await client.query("begin");
  for (const a of agents) {
    const boxes = JSON.stringify(mapping[a.code]);
    await client.query(
      `update agents set draft_spec = jsonb_set(draft_spec, '{profile,streamBoxes}', $2::jsonb, true) where id = $1 and draft_spec ? 'profile'`,
      [a.id, boxes],
    );
    if (a.published_ver != null) {
      await client.query(
        `update agent_versions set spec = jsonb_set(spec, '{profile,streamBoxes}', $3::jsonb, true)
          where agent_id = $1 and version = $2 and spec ? 'profile'`,
        [a.id, a.published_ver, boxes],
      );
    }
  }
  await client.query("commit");
  console.log("Done.");
} catch (e) {
  await client.query("rollback").catch(() => {});
  console.error(e.message);
  process.exitCode = 1;
} finally {
  await client.end();
}
