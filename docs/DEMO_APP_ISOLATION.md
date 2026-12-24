# Keeping the Next.js demo app apart from the platform

**For:** whoever plans the first deployment of the FastAPI + React platform.
**Status:** findings and a recommendation, 24 December 2026. Nothing here has been deployed or changed. The deployment advice comes from reading the scripts, not from running them.

## Recommendation

Give each app its own Google Cloud project. The deploy scripts keep everything per project (`PROJECT_ID` in `deploy/config.sh`), so the database, secrets, files bucket, service account and access list all become separate without changing a script.

Do **not** run `deploy/4-deploy-stack.sh` in the demo app's project. It is written for a gradual move between the two apps, so it shares all of these with the demo on purpose.

## Does the platform need the demo app to run?

No. The platform makes no call to it, and has its own registration, invitations, approvals, runs and scheduler. What ties them together is only what a deployment shares.

## What sharing would mean

| Shared today by `4-deploy-stack.sh` | Consequence for the platform |
|---|---|
| `AUTH_SECRET` and the `as_session` cookie format | A session from either app opens the other. The demo's app proxy (`src/app/api/apps/[id]/proxy`) passes the visitor's cookies on to the embedded site, so that site receives a token that also opens the platform, for up to 7 days. |
| Database | The demo checks only the token and the user's row. A disabled account, an ended session, a suspended workspace, a sign-in policy or an address restriction set on the platform does not stop anyone there, and they reach the same data. |
| Database (stored credentials) | `ENCRYPTION_KEYS` cannot be used, because the demo cannot read secrets sealed with it. Connection secrets stay tied to `AUTH_SECRET`. |
| Database (schedules) | Either app's scheduler may fire a due agent. They work out the time differently on days the clocks change, and the demo has no action log or recovery. |
| Files bucket and service account | A fault in the demo reaches the platform's files, secrets and database. |
| Plain settings | A first platform deploy takes over settings added by hand to the demo service, such as a server Gemini key. |

The demo also runs on Next.js 14.2.35. The last audit found 11 of its production packages with published advisories, three on Next.js itself rated critical. That is acceptable for a demo with demo data behind a sign-in, and not beside customer data.

## What each app should have

| | Platform | Demo |
|---|---|---|
| Project, database, bucket, service account | its own | its own |
| `AUTH_SECRET`, `CRON_SECRET` | new values, never copied | its own |
| `ENCRYPTION_KEYS` | set from the first day | not supported |
| Data | real | invented, or a copy with nothing real in it |
| Model and connection keys | its own | separate keys with a low spending limit |
| Address | its own | on a different domain, not a sibling such as `demo.` next to `app.` |
| Who may open it | as the platform's rules say | Identity-Aware Proxy, named people only |

**Why a different domain.** Both apps call their cookie `as_session`. Each sets it for its own host only, so two hosts do not read each other's. But browsers treat sibling subdomains as one site, and one of them can set a cookie that the other receives.

**On one computer** the port does not separate cookies: open one app at `localhost` and the other at `127.0.0.1`, or signing in to one signs you out of the other.

## Setting up the platform's project

1. New project, new `deploy/config.sh` with its `PROJECT_ID`, then `deploy/1-setup-infra.sh`. It makes new secrets.
2. Skip `2-import-data.sh` and `3-deploy-app.sh`. They load the demo's data and deploy the demo app.
3. `MIGRATE=check bash deploy/4-deploy-stack.sh`, then the real run. On an empty database Alembic builds the whole schema, and with no demo service in the project there are no settings to copy.

The header of `4-deploy-stack.sh` says step 2 is required. Reading the script, only step 1 is; confirm this in a throwaway project first.

## If existing agents must move across

Decide this before the first deployment. Copy the data once and never share it live:

1. Restore a copy of the demo's database in the platform's project, with the same `AUTH_SECRET` for now. Copy the files bucket too.
2. Start the platform with access limited to those doing the move. Seal the stored secrets with a new key (`backend/README.md`, "Encryption keys") and wait for "Everything is on the current key".
3. Replace `AUTH_SECRET`. Everyone is signed out, and no demo session opens the platform any more. Doing this before step 2 has finished would make the stored connections unreadable.
4. Turn off, in one of the two, every schedule that acts on a real system, or both copies will act.

## Check before real users arrive

- A demo session cookie sent to the platform's `/api/me` gets 401, and the other way round.
- The two `AUTH_SECRET` values differ, and neither service account can read the other project's secrets, bucket or database.
- An account disabled on the platform cannot reach platform data through either address.
- The platform still works with the demo service stopped.
