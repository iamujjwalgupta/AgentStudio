# Staging drill on Cloud Run

For whoever deploys Agent Studio on GCP (Cloud Shell, project `kpmg-tt-dsdn-agents`, region `asia-south1`).

The drill checks that interrupted agent runs are picked up again correctly on Cloud Run. It covers crashes, redeploys and the three Phase 1b settings switched on one at a time. It runs against a staging copy of the new stack that has its own service and its own database.

## What it touches, and what it does not

| Creates or changes | Never touches |
|---|---|
| Cloud Run service `agent-studio-staging` and job `agent-studio-staging-migrate` | The production services `agent-studio` and `agent-studio-v2` |
| Database `agent_studio_staging` on the existing Cloud SQL instance `agent-studio-db` | The production database `agent_studio` |
| Folder `staging/` in the files bucket | Any other folder in the bucket |
| An image tag `staging-<time>` in Artifact Registry | Production settings, secrets and IAP |
| `~/.agent-studio-staging-<project>.env` in your Cloud Shell home (the staging `AUTH_SECRET`) | `deploy/config.sh` (it is read, not changed) |

The staging app runs with drill mode on:
- Model calls are answered by a script, so there is no Gemini spend.
- Nothing leaves the service: Slack posts and similar calls are written to the bucket instead of being sent.
- The service ends itself at chosen moments to imitate a crash.

**Cost:** about 10 minutes of Cloud Build, plus 1–2 instances (1 CPU, 2 GiB) for about an hour. Expect cents. Afterwards the service is scaled to zero.

## Prerequisites

1. **Cloud Shell** signed in as an account that can, in this project:
   - deploy Cloud Run services and jobs (Cloud Run Admin);
   - run Cloud Build;
   - push to Artifact Registry;
   - act as the runtime service account;
   - create a database (Cloud SQL Admin) and connect through the proxy (Cloud SQL Client);
   - read and write the files bucket;
   - read logs (Logs Viewer);
   - with `SECRETS_MODE="secret-manager"`, also read the secret `DATABASE_URL`.

   The project owner has all of these.
2. **`cloud-sql-proxy`** on the path. Cloud Shell has it; check with `cloud-sql-proxy --version`.
3. **The code**, in a new folder so the production folder `~/agent-studio` stays as it is:

   ```bash
   git clone -b agent_studio_og_latest_code_v2 https://github.com/iamujjwalgupta/AgentStudio.git ~/agent-studio-v2
   cp ~/agent-studio/deploy/config.sh ~/agent-studio-v2/deploy/config.sh   # your settings
   cd ~/agent-studio-v2 && git log --oneline -1                            # 698d985 or later
   ```

   If `~/agent-studio/deploy/config.sh` is missing, use the backup `~/agent-studio-config.sh.bak`.
4. **About 75 minutes**, with the Cloud Shell tab kept open. The drill itself takes 40–60 minutes.

## Commands

All of these run from `~/agent-studio-v2`.

```bash
bash deploy/5-staging-drill.sh            # deploy staging, run the drill, scale staging to zero
```

Or in two steps, so a failed drill can be re-run without rebuilding:

```bash
bash deploy/5-staging-drill.sh deploy     # build the image, create and migrate the database, deploy (10-15 min)
bash deploy/5-staging-drill.sh drill      # run the drill against it (40-60 min)
```

Optional settings, given before the command:

| Setting | Default | What it changes |
|---|---|---|
| `IMAGE_TAG=<tag>` | build a new image | Reuse an image that is already built |
| `DRILL_N` | 2 | Runs of each kind per stage |
| `DRILL_LOAD` | 12 | Extra runs that are crashed in stage 3 |
| `DRILL_REDEPLOY_DELAY` | 90 | How slow the runs caught by the redeploy are, in seconds |

If a drill stopped part-way, remove its leftovers and run `drill` again:

```bash
cd backend && DRILL_DATABASE_URL="postgresql+asyncpg://postgres:<password>@127.0.0.1:5544/agent_studio_staging" \
  DRILL_AUTH_SECRET=x uv run --frozen python -m drills.run --target cloudrun --cleanup-only
```

This needs the proxy running: `cloud-sql-proxy --port 5544 <connection name> &`. The password is the one in production's `DATABASE_URL`.

When staging is no longer needed:

```bash
bash deploy/5-staging-drill.sh teardown   # asks you to type agent_studio_staging to confirm
```

## What you will see

1. `==> Database agent_studio_staging on agent-studio-db`, then `exists` or the database being created.
2. `==> Building the image …` (5–10 minutes of Cloud Build output).
3. `==> Schema of agent_studio_staging`. The job builds every table from empty and ends `Execution … has successfully completed`.
4. `==> Deploying agent-studio-staging`, ending with a service URL.
5. `==> Cloud SQL proxy on 127.0.0.1:5544`, then `==> The drill`. The first time, uv installs the Python packages (1–2 minutes).
6. Timestamped drill lines:
   - `stage log: {...}` — about 2 minutes, plus a new revision for each stage;
   - `stage checks: {...}` — about 2 minutes;
   - `stage recovery: {...}` — 20–35 minutes, mostly waiting out 5-minute leases;
   - `answered action for <run>: approved (200)` — the second drill person approving;
   - `answered outcome_check for <run>: happened` or `did_not_happen`.
7. A JSON summary, then `Report: ~/staging-drill-<time>.json`.
8. `==> Scaling agent-studio-staging to zero`.

## Success criteria

The drill passes when all of these hold in the report:

| Field | Must be |
|---|---|
| `ok` | `true` |
| `not_completed` | `[]`: every run finished |
| `duplicates` | `[]`: no file written twice, no Slack post sent twice, no second child run |
| `recovery_success_rate` | `1.0` |
| `crash_to_completed_s.max` | ≤ 420 s (the 5-minute lease, plus one 60-second recovery pass, plus starting a new instance and the rest of the run) |
| `redeploy_taken_over` | ≥ 1 (ideally all 4): the redeploy really caught runs mid-flight |
| `redeploy_to_completed_s.max` | ≤ 300 s |
| `receipts_total` | equal to `check_runs`: each Slack post went out exactly once |
| `outcome_checks` | `approved` + `rejected` = 6, none pending |
| `recovery_attempts` | keys only `0` and `1`: no run was taken over twice |
| `left_stopped` | `log` ≥ 2 and `checks` ≥ 4: with recovery off, crashed runs stayed stopped |
| `stages.*.db.deadlocks` and `max_lock_waits` | `0` |
| `stages.*.db.max_backends` | ≤ 25 |

For comparison, the same drill run locally (two processes, 2026-12-10) gave:
- 58 runs, all completed;
- no duplicates;
- 32 of 32 crashes recovered, crash to completion 307–365 s;
- redeploy to completion 188 s;
- 6 outcome checks answered;
- up to 12 database connections, no lock waits.

## Report format

The report is one JSON file:

| Field | Meaning |
|---|---|
| `stages.{log,checks,recovery}` | Per stage: `flags_deploy_s` (time for the new revision), `runs`, `seconds`, and `db` (commits, rollbacks, rows inserted/updated/deleted, deadlocks, temp files, `max_backends`, `max_lock_waits`). Commit counts include the drill's own once-a-second polling |
| `left_stopped` | Runs still stopped at the end of stages 1 and 2 (recovery off) |
| `leftovers` | Those runs, picked up in stage 3 |
| `crash_backlog` | Runs crashed in stage 3 |
| `runs`, `completed`, `not_completed` | Totals; `not_completed` lists run, kind, stage, crash point and status |
| `duplicates` | Run, kind and count wherever something happened more than once |
| `child_runs` | Statuses of the child runs started by parent agents |
| `crashed_runs`, `crashed_completed`, `recovery_success_rate` | Recovery outcome |
| `crash_to_completed_s`, `redeploy_to_completed_s`, `normal_run_s` | `n`, `min`, `median`, `p90`, `max` in seconds |
| `redeploy_taken_over` | Redeploy runs finished by a new instance |
| `recovery_attempts`, `claims_per_run` | Times each run was taken over or claimed |
| `action_log`, `outcome_checks` | States of logged calls and answers to "Did this happen?" |
| `receipts_total`, `check_runs` | Slack posts that went out, and runs that post one |
| `worker_log_lines`, `passes_per_instance`, `carried_on_per_instance` | Recovery worker activity per Cloud Run instance, from Cloud Logging |
| `redeploy` | When the redeploy started, how long it took, and which runs it caught |
| `ok`, `total_s` | Verdict and duration |

**Please send back:**
- the report file;
- the console output from `==> The drill` to the end (copy it, or run `script -q drill.log` before starting);
- if anything failed, `gcloud run services logs read agent-studio-staging --region=asia-south1 --limit=200`.

## If something goes wrong

| What you see | What to do |
|---|---|
| `Refusing: … resumable runs are already open` | A previous drill stopped part-way: run the cleanup command above, then `drill` again |
| `Refusing: the target does not run with STAGING_DRILLS_ENABLED` | The service was deployed some other way. Run `deploy` again |
| `403` on drill requests | Your account needs Cloud Run Invoker on `agent-studio-staging` |
| `cloud-sql-proxy not found` or the proxy cannot connect | Install it, or ask for Cloud SQL Client |
| The schema job stopped | Send its log: `gcloud logging read 'resource.labels.job_name=agent-studio-staging-migrate' --limit=50` |
| `no crash seen for <run>` lines | Note them in your reply. The drill carries on, and the report shows whether those runs still finished |

**Not yet tried on Cloud Run.** These parts have only run locally, so a first-run problem is most likely here:
- reading crash markers and receipts with `gcloud storage ls`;
- how quickly Cloud Run replaces an instance that ended itself;
- identity tokens from Cloud Shell.

None of them can affect production.
