-- Agent Studio schema. Idempotent: safe to re-run.

create extension if not exists "pgcrypto";

create table if not exists orgs (
  id          uuid primary key default gen_random_uuid(),
  name        text not null,
  created_at  timestamptz not null default now()
);

create table if not exists users (
  id            uuid primary key default gen_random_uuid(),
  org_id        uuid not null references orgs(id) on delete cascade,
  email         text not null unique,
  name          text not null,
  password_hash text not null,
  role          text not null default 'builder' check (role in ('admin','builder','approver')),
  created_at    timestamptz not null default now()
);

-- The workspace owner: the account that created it. Distinct from the 'admin'
-- role, of which there may eventually be several. Only the owner may delete an
-- agent. Backfilled to the earliest admin, else the earliest member.
alter table orgs add column if not exists owner_id uuid references users(id);
update orgs o set owner_id = (
  select u.id from users u where u.org_id = o.id
   order by (u.role = 'admin') desc, u.created_at asc limit 1
) where o.owner_id is null;

-- Who may see a workspace, and as what. This is the authority for access and
-- role; users.org_id is only the workspace that person originally created.
-- A person may belong to several workspaces and switch between them.
create table if not exists memberships (
  id         uuid primary key default gen_random_uuid(),
  user_id    uuid not null references users(id) on delete cascade,
  org_id     uuid not null references orgs(id) on delete cascade,
  role       text not null default 'builder' check (role in ('admin','builder','approver')),
  created_at timestamptz not null default now(),
  unique (user_id, org_id)
);

-- Everyone who existed before memberships keeps exactly the access they had.
insert into memberships (user_id, org_id, role)
  select u.id, u.org_id, u.role from users u
  on conflict (user_id, org_id) do nothing;

-- Which of their workspaces the person is currently looking at.
alter table users add column if not exists active_org_id uuid references orgs(id) on delete set null;
update users set active_org_id = org_id where active_org_id is null;

create index if not exists idx_memberships_user on memberships (user_id);
create index if not exists idx_memberships_org  on memberships (org_id);

-- An invitation to join a workspace. Works whether or not the address already
-- has an account: with one, they accept in the app; without, the token carries
-- them through sign-up into this workspace instead of a new one.
create table if not exists invitations (
  id              uuid primary key default gen_random_uuid(),
  org_id          uuid not null references orgs(id) on delete cascade,
  email           text not null,
  role            text not null default 'builder' check (role in ('admin','builder','approver')),
  token           text not null unique,
  invited_by      uuid references users(id) on delete set null,
  invited_by_name text not null default '',
  status          text not null default 'pending' check (status in ('pending','accepted','revoked','expired')),
  expires_at      timestamptz not null,
  created_at      timestamptz not null default now(),
  accepted_at     timestamptz,
  accepted_by     uuid references users(id) on delete set null
);

-- One standing invitation per address per workspace.
create unique index if not exists uniq_invite_pending
  on invitations (org_id, lower(email)) where status = 'pending';
create index if not exists idx_invitations_email on invitations (lower(email), status);

-- Connections are provisioned once and referenced by agents. Secrets are
-- encrypted at rest with APP_SECRET and never returned to the browser.
create table if not exists connections (
  id          uuid primary key default gen_random_uuid(),
  org_id      uuid not null references orgs(id) on delete cascade,
  name        text not null,
  kind        text not null check (kind in ('postgres','http','smtp','slack','files','anthropic')),
  config      jsonb not null default '{}'::jsonb,
  secret_enc  text,
  created_by  uuid references users(id),
  created_at  timestamptz not null default now()
);

-- Drop restrictive kind check constraint to allow any enterprise connector or custom MCP server.
alter table connections drop constraint if exists connections_kind_check;

-- Inbound Webhooks logged per connection for agent triggers & event streaming
create table if not exists connection_webhooks (
  id             uuid primary key default gen_random_uuid(),
  connection_id  uuid not null references connections(id) on delete cascade,
  event_type     text not null default 'custom.event',
  payload        jsonb not null default '{}'::jsonb,
  headers        jsonb not null default '{}'::jsonb,
  status         text not null default 'processed',
  created_at     timestamptz not null default now()
);

create index if not exists idx_connection_webhooks_conn
  on connection_webhooks (connection_id, created_at desc);

-- One model key per workspace: the runtime must never have to choose between two.
create unique index if not exists uniq_conn_anthropic_per_org
  on connections (org_id) where kind = 'anthropic';

create table if not exists agents (
  id              uuid primary key default gen_random_uuid(),
  org_id          uuid not null references orgs(id) on delete cascade,
  name            text not null,
  description     text not null default '',
  archetype       text not null default 'analyst',
  status          text not null default 'draft' check (status in ('draft','published','retired')),
  owner_id        uuid references users(id),
  draft_spec      jsonb not null,
  published_ver   int,
  created_at      timestamptz not null default now(),
  updated_at      timestamptz not null default now()
);

-- Scheduling state. The typed sentence lives in the spec; these columns hold
-- what the scheduler derived from it and when the agent is next due. Only a
-- published agent ever carries a next_run_at.
alter table orgs   add column if not exists timezone        text not null default 'UTC';
alter table agents add column if not exists schedule        jsonb;
alter table agents add column if not exists schedule_caveat text not null default '';
alter table agents add column if not exists next_run_at     timestamptz;
alter table agents add column if not exists last_run_at     timestamptz;

create index if not exists idx_agents_due on agents (next_run_at) where next_run_at is not null;

create table if not exists agent_versions (
  id          uuid primary key default gen_random_uuid(),
  agent_id    uuid not null references agents(id) on delete cascade,
  version     int not null,
  spec        jsonb not null,
  note        text not null default '',
  created_by  uuid references users(id),
  created_at  timestamptz not null default now(),
  unique (agent_id, version)
);

create table if not exists runs (
  id           uuid primary key default gen_random_uuid(),
  org_id       uuid not null references orgs(id) on delete cascade,
  agent_id     uuid not null references agents(id) on delete cascade,
  version      int,
  spec         jsonb not null,
  status       text not null default 'running'
               check (status in ('running','awaiting_approval','completed','failed','rejected')),
  trigger      text not null default 'manual',
  input        text not null default '',
  state        jsonb not null default '[]'::jsonb,
  output       text,
  error        text,
  started_by   uuid references users(id),
  started_at   timestamptz not null default now(),
  ended_at     timestamptz,
  input_tokens int not null default 0,
  output_tokens int not null default 0
);

-- Spend. Cache tokens are billed at different rates from fresh input, so they
-- are recorded separately. Cost is computed when the run finishes and stored,
-- so changing the rate table never rewrites what past runs actually cost.
alter table runs add column if not exists model              text;
alter table runs add column if not exists cache_read_tokens  int not null default 0;
alter table runs add column if not exists cache_write_tokens int not null default 0;
alter table runs add column if not exists cost_usd           numeric(12,6) not null default 0;

-- Monthly ceiling for the workspace, in US dollars. Null means no limit.
alter table orgs add column if not exists monthly_cap_usd numeric(10,2);

create index if not exists idx_runs_org_month on runs (org_id, started_at desc);

-- Held by whichever worker is currently stepping this run. A lease rather than
-- a lock, so a crashed worker's run becomes claimable again instead of wedging.
alter table runs add column if not exists locked_at timestamptz;

-- A rehearsal. Consequential actions are described rather than carried out, so
-- an agent can be seen working before it is published and gated.
alter table runs add column if not exists dry_run boolean not null default false;

-- What the person filled in on the run form, keyed by input key. Recorded so a
-- run can be read back knowing exactly what it was given.
alter table runs add column if not exists inputs jsonb not null default '{}'::jsonb;

-- Hierarchical multi-agent delegation: links a child run to its invoking parent run.
alter table runs add column if not exists parent_run_id uuid references runs(id) on delete set null;
create index if not exists idx_runs_parent on runs (parent_run_id);

create table if not exists run_steps (
  id          uuid primary key default gen_random_uuid(),
  run_id      uuid not null references runs(id) on delete cascade,
  idx         int not null,
  kind        text not null check (kind in ('model','tool','approval','output')),
  tool        text,
  title       text not null default '',
  input       jsonb,
  output      jsonb,
  status      text not null default 'ok',
  duration_ms int not null default 0,
  created_at  timestamptz not null default now()
);

create table if not exists approvals (
  id           uuid primary key default gen_random_uuid(),
  run_id       uuid not null references runs(id) on delete cascade,
  org_id       uuid not null references orgs(id) on delete cascade,
  tool         text not null,
  tool_use_id  text not null,
  payload      jsonb not null,
  status       text not null default 'pending' check (status in ('pending','approved','rejected')),
  comment      text,
  decided_by   uuid references users(id),
  decided_at   timestamptz,
  created_at   timestamptz not null default now()
);

-- Agents sent to a user in another workspace. The spec is snapshotted at send
-- time, so the offer is unaffected by later edits to the source agent, and
-- survives its deletion. Nothing enters the recipient's workspace until they
-- accept; on accept the spec is copied with its sources stripped, because
-- connection ids are meaningless outside the workspace that owns them.
create table if not exists agent_shares (
  id                uuid primary key default gen_random_uuid(),
  agent_id          uuid references agents(id) on delete set null,
  agent_name        text not null,
  spec              jsonb not null,
  source_version    int,
  from_org_id       uuid not null references orgs(id) on delete cascade,
  from_user_id      uuid references users(id) on delete set null,
  from_user_name    text not null default '',
  from_org_name     text not null default '',
  to_user_id        uuid not null references users(id) on delete cascade,
  to_org_id         uuid not null references orgs(id) on delete cascade,
  note              text not null default '',
  status            text not null default 'pending'
                    check (status in ('pending','accepted','declined','revoked')),
  accepted_agent_id uuid references agents(id) on delete set null,
  created_at        timestamptz not null default now(),
  decided_at        timestamptz
);

-- The same agent cannot be offered to the same person twice while one offer stands.
create unique index if not exists uniq_share_pending
  on agent_shares (agent_id, to_user_id) where status = 'pending';
create index if not exists idx_shares_in on agent_shares (to_user_id, status, created_at desc);
create index if not exists idx_shares_out on agent_shares (from_org_id, created_at desc);

-- A decision taken by the same person who started the run. Only possible when
-- nobody else is eligible to decide; recorded so it is never invisible.
alter table approvals add column if not exists self_approved boolean not null default false;

-- Which events the workspace wants to hear about, and where. Absent keys mean
-- the default in src/lib/notify.ts applies.
alter table orgs add column if not exists notify jsonb not null default '{}'::jsonb;

-- Every delivery attempt, so a notification that never arrived can be explained
-- rather than guessed at. Delivery failures never fail the thing they report.
create table if not exists notifications (
  id         uuid primary key default gen_random_uuid(),
  org_id     uuid not null references orgs(id) on delete cascade,
  event      text not null,
  channel    text not null check (channel in ('email','slack')),
  recipient  text not null default '',
  subject    text not null default '',
  status     text not null default 'sent' check (status in ('sent','failed','skipped')),
  detail     text not null default '',
  entity_id  text,
  created_at timestamptz not null default now()
);

create index if not exists idx_notifications_org on notifications (org_id, created_at desc);

-- Append-only. No update or delete path exists in the application.
create table if not exists audit_events (
  id         bigserial primary key,
  org_id     uuid not null,
  actor_id   uuid,
  actor_name text not null default 'system',
  action     text not null,
  entity     text not null,
  entity_id  text,
  detail     jsonb not null default '{}'::jsonb,
  at         timestamptz not null default now()
);

create table if not exists documents (
  id          uuid primary key default gen_random_uuid(),
  org_id      uuid not null references orgs(id) on delete cascade,
  name        text not null,
  mime        text not null default '',
  path        text not null,
  size_bytes  int not null default 0,
  uploaded_by uuid references users(id),
  created_at  timestamptz not null default now()
);

create index if not exists idx_agents_org on agents(org_id);
create index if not exists idx_runs_agent on runs(agent_id, started_at desc);
create index if not exists idx_steps_run on run_steps(run_id, idx);
create index if not exists idx_approvals_status on approvals(org_id, status);
create index if not exists idx_audit_org on audit_events(org_id, at desc);

-- Skills: reusable know-how, written once in the workspace and attached to any
-- number of agents. A skill is not a capability — tools decide what an agent may
-- do, skills describe how the work is done here. Agents reference them by id
-- from the spec, so versioning, diffing and publishing need no new machinery.
create table if not exists skills (
  id           uuid primary key default gen_random_uuid(),
  org_id       uuid not null references orgs(id) on delete cascade,
  -- The handle the agent passes to load_skill. Slugged, so it is unambiguous.
  name         text not null,
  label        text not null default '',
  -- The one line that sits in every attached agent's system prompt.
  description  text not null default '',
  -- The body, markdown, loaded on demand rather than pasted into every prompt.
  instructions text not null default '',
  created_by   uuid references users(id),
  created_at   timestamptz not null default now(),
  updated_at   timestamptz not null default now()
);

-- Two skills answering to the same name would make load_skill a coin toss.
create unique index if not exists uniq_skill_name_per_org on skills (org_id, name);
create index if not exists idx_skills_org on skills (org_id, updated_at desc);

-- Retiring a skill takes it out of use without losing it: agents holding it carry
-- on without it until it is restored. Deleting is the permanent alternative.
alter table skills add column if not exists status text not null default 'active'
  check (status in ('active', 'retired'));
alter table skills add column if not exists retired_at timestamptz;

-- Taking a skill out of the workspace as a file is for the owner and admins. Anyone
-- else asks: an admin approves or rejects, and an approval allows one download of
-- the skill exactly as it was when approved (the snapshot), within seven days.
create table if not exists skill_download_requests (
  id                uuid primary key default gen_random_uuid(),
  org_id            uuid not null references orgs(id) on delete cascade,
  skill_id          uuid references skills(id) on delete set null,
  skill_label       text not null,
  requested_by      uuid not null references users(id) on delete cascade,
  requested_by_name text not null,
  reason            text not null,
  status            text not null default 'pending'
                    check (status in ('pending','approved','rejected','downloaded','expired')),
  decided_by        uuid references users(id) on delete set null,
  decided_by_name   text,
  decided_at        timestamptz,
  decision_note     text,
  snapshot          jsonb,
  expires_at        timestamptz,
  downloaded_at     timestamptz,
  created_at        timestamptz not null default now()
);
create index if not exists idx_skill_dl_org on skill_download_requests (org_id, status, created_at desc);
-- One open request per person per skill.
create unique index if not exists uniq_skill_dl_pending on skill_download_requests (skill_id, requested_by)
  where status = 'pending';

-- Embedded Web Applications: external portals, custom agent interfaces,
-- dashboards, and operational tools embedded directly in Agent Studio canvas.
create table if not exists apps (
  id           text not null default gen_random_uuid()::text,
  org_id       uuid not null references orgs(id) on delete cascade,
  name         text not null,
  description  text not null default '',
  url          text not null,
  category     text not null default 'general',
  icon         text not null default 'globe',
  display_mode text not null default 'canvas',
  permissions  text not null default 'allow-scripts allow-same-origin allow-forms allow-popups allow-downloads',
  position     integer not null default 0,
  created_by   uuid references users(id),
  created_at   timestamptz not null default now(),
  updated_at   timestamptz not null default now(),
  primary key (id, org_id)
);

create index if not exists idx_apps_org on apps (org_id, position asc, updated_at desc);
-- A demo video played from the app's tile: { kind: "file", file, name, type, size, added }
-- for an upload kept under STORAGE_DIR/app-videos, or { kind: "link", url, provider, embed, added }.
alter table apps add column if not exists video jsonb;
-- A presentation shown from the app's tile, the same shape: an uploaded PDF kept
-- under STORAGE_DIR/app-decks, or a PowerPoint for the web / Google Slides / PDF link.
alter table apps add column if not exists deck jsonb;
-- The page an app is listed on: 'apps' or 'platforms'.
alter table apps add column if not exists section text not null default 'apps';
-- An app's Brief values (personas, archetype, value chains, industries, functions,
-- sub-functions, Value Stream boxes): the AgentProfile shape in src/lib/brief-fields.ts.
alter table apps add column if not exists profile jsonb;

create table if not exists workspace_hidden_apps (
  org_id     uuid not null references orgs(id) on delete cascade,
  app_id     text not null,
  created_at timestamptz not null default now(),
  primary key (org_id, app_id)
);
create index if not exists idx_workspace_hidden_apps_org on workspace_hidden_apps (org_id);

-- ── Token metering ───────────────────────────────────────────────────────────
-- One row per model call, whatever made it: an agent run, drafting an agent,
-- writing a skill, the web-search action, the sandbox, a key test. Limits are
-- checked against these rows before every call (lib/metering.ts).
create table if not exists usage_events (
  id                 bigserial primary key,
  org_id             uuid not null references orgs(id) on delete cascade,
  provider           text not null,
  model              text not null default '',
  feature            text not null,
  agent_id           uuid references agents(id) on delete set null,
  run_id             uuid references runs(id) on delete set null,
  user_id            uuid references users(id) on delete set null,
  input_tokens       int not null default 0,
  output_tokens      int not null default 0,
  cache_read_tokens  int not null default 0,
  cache_write_tokens int not null default 0,
  cost_usd           numeric(12,6) not null default 0,
  at                 timestamptz not null default now()
);
create index if not exists idx_usage_events_org_at on usage_events (org_id, at desc);
-- The providers an agent can run on (lib/providers.ts). Replaced on every
-- setup, so a database made when there were fewer providers takes the new ones.
alter table usage_events drop constraint if exists usage_events_provider_check;
alter table usage_events add constraint usage_events_provider_check
  check (provider in ('gemini', 'anthropic', 'openai', 'azure_openai', 'openai_compatible'));
create index if not exists idx_usage_events_run on usage_events (run_id);
create index if not exists idx_usage_events_agent on usage_events (agent_id, at desc);

-- Limits on a model key ('provider' scope, target anthropic|gemini) or on one
-- agent ('agent' scope, target its id), per calendar month or day in the
-- workspace timezone. Either or both of tokens and dollars; whichever is hit first.
create table if not exists usage_limits (
  org_id     uuid not null references orgs(id) on delete cascade,
  scope      text not null check (scope in ('provider', 'agent')),
  target     text not null,
  period     text not null default 'month' check (period in ('month', 'day')),
  max_tokens bigint,
  max_usd    numeric(12,2),
  updated_by text,
  updated_at timestamptz not null default now(),
  primary key (org_id, scope, target, period)
);

-- Each threshold (80% and 100%) is announced once per limit per period.
create table if not exists usage_alerts (
  id           bigserial primary key,
  org_id       uuid not null references orgs(id) on delete cascade,
  scope        text not null,
  target       text not null,
  period       text not null,
  level        int not null,
  period_start timestamptz not null,
  detail       text not null default '',
  at           timestamptz not null default now(),
  unique (org_id, scope, target, period, level, period_start)
);
create index if not exists idx_usage_alerts_org_at on usage_alerts (org_id, at desc);

-- Runs from before the ledger existed, one row each, so history is not lost.
insert into usage_events (org_id, provider, model, feature, agent_id, run_id, user_id,
                          input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, cost_usd, at)
select r.org_id, 'anthropic', coalesce(r.model, ''), 'agent_run', r.agent_id, r.id, r.started_by,
       r.input_tokens, r.output_tokens, r.cache_read_tokens, r.cache_write_tokens, r.cost_usd, r.started_at
  from runs r
 where (r.input_tokens + r.output_tokens) > 0
   and not exists (select 1 from usage_events e where e.run_id = r.id);

-- The old workspace spending cap becomes the Anthropic key's monthly dollar limit.
insert into usage_limits (org_id, scope, target, period, max_usd, updated_by)
select o.id, 'provider', 'anthropic', 'month', o.monthly_cap_usd, 'Carried over from Spend'
  from orgs o
 where o.monthly_cap_usd is not null
on conflict do nothing;

-- An agent's result as structured content (lib/deliverable.ts): headline
-- figures, charts, tables, findings and actions, shown as a dashboard and
-- downloadable as Excel, PDF and PowerPoint. Written by the present_result
-- action; a run may present more than once, and the latest is the one shown.
create table if not exists deliverables (
  id          uuid primary key default gen_random_uuid(),
  org_id      uuid not null references orgs(id) on delete cascade,
  run_id      uuid references runs(id) on delete cascade,
  agent_id    uuid references agents(id) on delete set null,
  spec        jsonb not null,
  created_at  timestamptz not null default now()
);
create index if not exists deliverables_run_idx on deliverables (run_id, created_at desc);
create index if not exists deliverables_org_idx on deliverables (org_id, created_at desc);

-- Named steps of an agent's work over uploaded files ("matches", "summary"):
-- the SELECT behind each, kept per run so later queries and the result
-- dashboard can use it by name instead of repeating it. Recreated in order in
-- each query session; a later turn of the same conversation sees them too.
create table if not exists file_views (
  run_id      uuid not null references runs(id) on delete cascade,
  name        text not null,
  sql         text not null,
  created_at  timestamptz not null default now(),
  primary key (run_id, name)
);

-- Conversations with an agent. Each message is an ordinary run (recorded,
-- governed, approvable) tied to its conversation; a follow-up run is given the
-- earlier turns as context. runs.message keeps the person's own words, while
-- runs.input holds the full prompt the agent was given.
create table if not exists chats (
  id          uuid primary key default gen_random_uuid(),
  org_id      uuid not null references orgs(id) on delete cascade,
  agent_id    uuid not null references agents(id) on delete cascade,
  user_id     uuid not null references users(id) on delete cascade,
  title       text not null default '',
  created_at  timestamptz not null default now(),
  updated_at  timestamptz not null default now()
);
create index if not exists chats_owner_idx on chats (org_id, user_id, agent_id, updated_at desc);
alter table runs add column if not exists chat_id uuid references chats(id) on delete set null;
alter table runs add column if not exists message text;
create index if not exists runs_chat_idx on runs (chat_id, started_at);

-- The workspace AI key: the one model key platform drafting (an agent from a
-- brief, a skill) runs on, chosen by a workspace admin. Strict: when it fails,
-- drafting stops instead of trying another key. Agents run on their own key.
-- null until first read (then seeded with the key the workspace drafted on
-- before this setting existed), {} when none is chosen, else
-- {"provider":"anthropic","connectionId":"<uuid>"} or
-- {"provider":"gemini","source":"environment"} for the server's GEMINI_API_KEY.
alter table orgs add column if not exists ai_key jsonb;

-- Workspace API keys: how another application starts an agent with nobody
-- signed in. Only a SHA-256 of the key is kept; the key itself is shown once,
-- when it is created. agent_ids null means every agent in the workspace, else
-- only those listed. A key runs published versions only (api/v1/.../invoke).
create table if not exists api_keys (
  id              uuid primary key default gen_random_uuid(),
  org_id          uuid not null references orgs(id) on delete cascade,
  name            text not null,
  prefix          text not null,
  key_hash        text not null unique,
  agent_ids       uuid[],
  created_by      uuid references users(id) on delete set null,
  created_by_name text not null default '',
  created_at      timestamptz not null default now(),
  last_used_at    timestamptz,
  revoked_at      timestamptz
);
create index if not exists api_keys_org_idx on api_keys (org_id, created_at desc);
-- The key that started a run, so that key (and only it) can read the run back.
alter table runs add column if not exists api_key_id uuid references api_keys(id) on delete set null;

-- The values the Brief step offers for an agent's Personas, Archetype, Value
-- Chain, Industry, Function and Sub-Function, per workspace. Admins add and
-- remove them (Admin > Config); removing one leaves agents that already
-- use it as they are. An archetype also says which of the four run behaviours
-- (analyst, author, operator, sentinel) an agent with it runs as.
create table if not exists brief_options (
  id         uuid primary key default gen_random_uuid(),
  org_id     uuid not null references orgs(id) on delete cascade,
  field      text not null check (field in ('persona','archetype','value_chain','industry','function','sub_function')),
  value      text not null check (length(trim(value)) > 0),
  behaviour  text check (behaviour in ('analyst','author','operator','sentinel')),
  created_by uuid references users(id) on delete set null,
  created_at timestamptz not null default now()
);
-- One value per field, however it is capitalised or spaced.
create unique index if not exists brief_options_value_idx
  on brief_options (org_id, field, lower(regexp_replace(trim(value), '\s+', ' ', 'g')));

-- Where a library agent came from: the use-case catalogue rows it was built
-- from, the companies behind them (logos), every column's values and the rows
-- themselves. Null for agents people build. Shape: AgentCatalog in src/lib/catalog.ts.
alter table agents add column if not exists catalog jsonb;
