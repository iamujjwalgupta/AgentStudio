# Internal UAT on staging: Finance library agents with run recovery on

For the test lead, testers and deploy owner of the first controlled internal test.

## Scope

| In | Out |
|---|---|
| Staging service `agent-studio-staging` and its database `agent_studio_staging` | Production, and any production data |
| 10–15 Finance library agents (tools: write file, read document, fetch URL) | Agents that send Slack, Teams or email; GitHub, Jira, HTTP-write and SQL agents |
| All three flags on: `ACTION_LOG_ENABLED`, `OUTCOME_CHECKS_ENABLED`, `RECOVERY_ENABLED` | ADK (`ADK_RUNTIME_ENABLED` stays off); swarm agents |
| Normal runs, approvals, a redeploy mid-run, a crash mid-run | Outcome checks and parent/child runs: library agents never trigger them. The Cloud Run drill covers both |
| Internal staff only, sample documents only | Client documents, external users |

**Length:** 2 working days. **People:**
- test lead: owns the workspace and signs off;
- 3–5 testers, at least one with the approver role;
- deploy owner: Cloud Shell access.

## Before testing starts

Each step needs the one before it.

1. **The Cloud Run staging drill has passed.** It must meet every criterion in `deploy/STAGING-DRILL.md`. Do not start UAT on a failed or partial drill.
2. **Staging switches from drill mode to a real model** (deploy owner):

   ```bash
   gcloud run services update agent-studio-staging --region=asia-south1 --min-instances=1 \
     --update-env-vars=STAGING_DRILLS_ENABLED=false,ACTION_LOG_ENABLED=true,OUTCOME_CHECKS_ENABLED=true,RECOVERY_ENABLED=true,ADK_RUNTIME_ENABLED=false,GEMINI_API_KEY=<staging Gemini key>
   ```

   Re-running `5-staging-drill.sh deploy` later puts drill mode back on. Repeat this step after any such run.
3. **Testers can open staging through IAP** (deploy owner; `<n>` is the project number):

   ```bash
   gcloud run services add-iam-policy-binding agent-studio-staging --region=asia-south1 \
     --member=serviceAccount:service-<n>@gcp-sa-iap.iam.gserviceaccount.com --role=roles/run.invoker
   gcloud beta run services update agent-studio-staging --region=asia-south1 --iap
   gcloud beta iap web add-iam-policy-binding --resource-type=cloud-run --service=agent-studio-staging \
     --region=asia-south1 --member=user:<tester> --role=roles/iap.httpsResourceAccessor   # once per tester
   ```

4. **Workspace and people.**
   - The test lead registers on staging and becomes the workspace owner.
   - They invite testers from Members; the invitation link is shown even without an email connection.
   - At least one tester gets the approver role, so nobody approves their own run.
5. **Agents.** Copy 10–15 Finance library agents from the local workspace into the staging workspace, covering all four personas.
   - The staging database starts empty, and there is no bulk import.
   - **Decision needed:** a small copy script that uses the agent create and publish API (about 1–2 hours to write), or testers re-create the agents from their briefs (costs drafting spend).
   - Make two copies of one agent with the write-file step set to "approval".
6. **Budget.**
   - Set a monthly usage limit on the staging workspace (Usage page).
   - About US$4 of December's US$25 cap is left. **Decision needed:** cap UAT at US$3 in December, or start in January.
7. **Sample documents** are ready: no client data.

## Scenarios

| # | Scenario | Steps | Expected |
|---|---|---|---|
| U1 | Normal runs | Each tester runs 3 different agents with sample inputs | Each run completes; one deliverable per file the agent writes; run page shows every step |
| U2 | Approval | Tester A runs an approval copy; tester A tries to approve; tester B approves | A is refused; after B approves, the run completes with the file written once |
| U3 | Redeploy mid-run | Test lead starts 3–5 longer runs; deploy owner runs `gcloud run services update agent-studio-staging --region=asia-south1 --update-env-vars=UAT_REV=$(date +%s)` while they are running | Every run completes within about 3 minutes of the old instance stopping; no file written twice; audit shows "Automatic recovery" where a run was carried on |
| U4 | Approval during a redeploy | Tester B approves while U3's redeploy is in progress | The run completes once; the decision is not lost |
| U5 | Crash mid-run | See below | The run completes about 6 minutes after the crash, files written once |
| U6 | Ordinary use | Testers use the inbox, run history and deliverables as they normally would for half a day | No run stuck for more than 10 minutes; nothing odd on the run page |

**U5 (crash) needs a decision.** Cloud Run cannot kill one instance on demand. The app's crash trigger only exists in drill mode, which also replaces the model with a script. There are two options:
- **(a)** Rely on the drill for crash evidence. In UAT, only the redeploy (U3) is run.
- **(b)** Let the crash trigger work with the real model on staging. That is about ½–1 day of work.

**Recommendation: (a)**, unless testers need to see a crash themselves.

For each run, record: run ID, agent, start and end time, final status, number of files, and anything unexpected.

## Checks during testing

The deploy owner runs these through the Cloud SQL proxy on `agent_studio_staging`:

```sql
-- stuck: open runs whose lease ran out more than 15 minutes ago
select id, status, locked_at from runs
 where status in ('running','awaiting_approval','awaiting_outcome_check')
   and locked_at < now() - interval '15 minutes';
-- duplicates: the same file written twice by one run
select run_id, name, count(*) from documents where run_id is not null group by 1, 2 having count(*) > 1;
-- recovery: runs taken over, and how often
select recovery_attempts, count(*) from runs group by 1;
```

Recovery worker activity is in Cloud Logging. Search for `recovery.pass` on service `agent-studio-staging`.

## Exit criteria

UAT is passed when all of these hold:
- every run completed, or failed for a reason in the agent itself (not the platform);
- 0 duplicate files;
- 0 runs stuck for more than 15 minutes;
- every U3 run carried on within 3 minutes;
- spend within the cap;
- no open severity 1 or 2 defects;
- the test lead signs off.

## Stop at once if

Any of these happens:
- a duplicate file;
- a run stuck for more than 15 minutes;
- any message sent outside the platform;
- spend reaching 80% of the cap.

To stop:

```bash
gcloud run services update agent-studio-staging --region=asia-south1 \
  --update-env-vars=RECOVERY_ENABLED=false,OUTCOME_CHECKS_ENABLED=false,ACTION_LOG_ENABLED=false
gcloud run services update agent-studio-staging --region=asia-south1 --min-instances=0
```

Record what happened before changing anything else.
