#!/usr/bin/env bash
# The new stack (FastAPI + React): build its image and deploy it to its own Cloud Run
# service (STACK_SERVICE in deploy/config.sh), beside the Next.js one.
#
#   bash deploy/4-deploy-stack.sh
#
# Needs steps 1 and 2 done (Cloud SQL, the bucket, the secrets, the runtime account),
# as the Next.js app does. Both services share the database, the secrets and the files
# bucket, so a session made in one is valid in the other: people can move across at
# their own pace, and the Next.js service keeps running until you retire it.
#
# Re-run it whenever the code changes; each run builds and ships a new revision.
# IMAGE_TAG=<tag> reuses an image already built. MIGRATE=check|skip: see the schema step
# (MIGRATE=check builds, reports what the schema job would do, and stops: nothing deployed).
source "$(dirname "$0")/lib.sh"

# Settings for the new stack, which deploy/config.sh may set (it is yours and not in
# git, so these defaults apply until you add them there):
#   STACK_SERVICE    its own Cloud Run service, beside the Next.js one
#   STACK_SCHEDULER  "true" to fire scheduled agents from it (safe alongside the
#                    Next.js scheduler: a due agent is claimed once); "true" at cutover
#   STACK_ACTION_LOG, STACK_RECOVERY, STACK_OUTCOME_CHECKS
#                    the switches ACTION_LOG_ENABLED, RECOVERY_ENABLED and
#                    OUTCOME_CHECKS_ENABLED. "true" or "false" sets it on every deploy;
#                    left out, the service keeps what it has now (off on a first deploy).
#                    Recovery needs the action log. Turn them on only after cutover.
STACK_SERVICE="${STACK_SERVICE:-${SERVICE}-v2}"
STACK_SCHEDULER="${STACK_SCHEDULER:-false}"
STACK_ACTION_LOG="${STACK_ACTION_LOG:-}"
STACK_RECOVERY="${STACK_RECOVERY:-}"
STACK_OUTCOME_CHECKS="${STACK_OUTCOME_CHECKS:-}"
FLAG_SETTINGS=(STACK_ACTION_LOG:ACTION_LOG_ENABLED STACK_RECOVERY:RECOVERY_ENABLED STACK_OUTCOME_CHECKS:OUTCOME_CHECKS_ENABLED)
STACK_IMAGE="${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPO}/stack"

require_project
cd "${ROOT_DIR}"

case "${ACCESS_MODE}" in
  iap)    [ -n "${IAP_MEMBERS}" ] || die "ACCESS_MODE=iap needs IAP_MEMBERS in deploy/config.sh (e.g. domain:yourcompany.com)." ;;
  public|keep) ;;
  *)      die "ACCESS_MODE must be 'iap', 'public' or 'keep', not '${ACCESS_MODE}'." ;;
esac
case "${STACK_SCHEDULER}" in
  true|false) ;;
  *) die "STACK_SCHEDULER must be 'true' or 'false', not '${STACK_SCHEDULER}'." ;;
esac
for pair in "${FLAG_SETTINGS[@]}"; do
  setting="${pair%%:*}"
  case "${!setting}" in
    true|false|"") ;;
    *) die "${setting} must be 'true', 'false' or left out, not '${!setting}'." ;;
  esac
done
if [ "${STACK_RECOVERY}" = "true" ] && [ "${STACK_ACTION_LOG}" = "false" ]; then
  die "STACK_RECOVERY=\"true\" needs STACK_ACTION_LOG=\"true\": recovery carries runs on from the action log."
fi
MIGRATE="${MIGRATE:-run}"
case "${MIGRATE}" in
  run|check|skip) ;;
  *) die "MIGRATE must be 'run', 'check' or 'skip', not '${MIGRATE}'." ;;
esac

CONN="$(sql_connection_name)" || die "Cloud SQL instance not found. Run deploy/1-setup-infra.sh first."
gcloud iam service-accounts describe "${RUNTIME_SA}" >/dev/null 2>&1 \
  || die "Service account ${RUNTIME_SA} does not exist yet. Run deploy/1-setup-infra.sh first."
APP_URL="https://${STACK_SERVICE}-${PROJECT_NUMBER}.${REGION}.run.app"
LEGACY_SERVICE="${SERVICE}"

if [ -n "${IMAGE_TAG:-}" ]; then
  TAG="${IMAGE_TAG}"
  gcloud artifacts docker images describe "${STACK_IMAGE}:${TAG}" >/dev/null 2>&1 \
    || die "Image ${STACK_IMAGE}:${TAG} not found. List tags with: gcloud artifacts docker tags list ${STACK_IMAGE}"
  step "Reusing the existing image ${STACK_IMAGE}:${TAG} (no build)"
else
  TAG="$(date -u +%Y%m%d-%H%M%S)"
  step "Building the image ${STACK_IMAGE}:${TAG} with Cloud Build (5-10 minutes)"
  gcloud builds submit \
    --config=deploy/stack/cloudbuild.yaml \
    --ignore-file=deploy/stack/gcloudignore \
    --substitutions="_IMAGE=${STACK_IMAGE}:${TAG}" .
  info "To redeploy this exact image later without rebuilding: IMAGE_TAG=${TAG} bash deploy/4-deploy-stack.sh"
fi

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "${TMP_DIR}"' EXIT
SERVICE_EXISTS=0; gcloud run services describe "${STACK_SERVICE}" --region="${REGION}" >/dev/null 2>&1 && SERVICE_EXISTS=1
PLAIN=(
  "ENV=production" "STORAGE_DIR=/data/storage" "APP_URL=${APP_URL}"
  "SCHEDULER_ENABLED=${STACK_SCHEDULER}"
)
# The switches config.sh sets are written here; the others are left to keep_live_env below,
# which carries over what the service has now. A first deploy takes none from Next.js.
OWNED=()
for pair in "${FLAG_SETTINGS[@]}"; do
  setting="${pair%%:*}"; var="${pair#*:}"
  if [ -n "${!setting}" ]; then
    PLAIN+=("${var}=${!setting}"); OWNED+=("${var}")
  elif [ "${SERVICE_EXISTS}" = "0" ]; then
    OWNED+=("${var}")
  fi
done
if [ "${SECRETS_MODE}" = "env" ]; then
  step "Runtime values as environment variables (SECRETS_MODE=env)"
  load_plain_secrets
  write_env_yaml "${TMP_DIR}/service.yaml" \
    "DATABASE_URL=${DATABASE_URL}" "AUTH_SECRET=${AUTH_SECRET}" "CRON_SECRET=${CRON_SECRET}" "${PLAIN[@]}"
  SERVICE_VALUE_ARGS=(--env-vars-file="${TMP_DIR}/service.yaml")
  write_env_yaml "${TMP_DIR}/job.yaml" "DATABASE_URL=${DATABASE_URL}" "AUTH_SECRET=${AUTH_SECRET}" "ENV=production"
  JOB_VALUE_ARGS=(--env-vars-file="${TMP_DIR}/job.yaml")
else
  # The three values stay in Secret Manager; every other setting goes in the same
  # --env-vars-file as in env mode, so settings added by hand survive a redeploy.
  write_env_yaml "${TMP_DIR}/service.yaml" "${PLAIN[@]}"
  SERVICE_VALUE_ARGS=(
    --set-secrets=DATABASE_URL=DATABASE_URL:latest,AUTH_SECRET=AUTH_SECRET:latest,CRON_SECRET=CRON_SECRET:latest
    --env-vars-file="${TMP_DIR}/service.yaml"
  )
  JOB_VALUE_ARGS=(
    --set-secrets=DATABASE_URL=DATABASE_URL:latest,AUTH_SECRET=AUTH_SECRET:latest
    --set-env-vars=ENV=production
  )
fi
# Settings added by hand (a server Gemini key, tracing keys, a switch config.sh leaves
# out …): kept from this service, or on its first deploy taken from the Next.js one.
# Never its Node-only settings; secrets are never copied (only plain values are).
SERVICE="${STACK_SERVICE}"; [ "${SERVICE_EXISTS}" = "1" ] || SERVICE="${LEGACY_SERVICE}"
keep_live_env "${TMP_DIR}/service.yaml" \
  DATABASE_URL AUTH_SECRET CRON_SECRET ENV STORAGE_DIR APP_URL SCHEDULER_ENABLED FRONTEND_DIST \
  NODE_ENV PORT NEXT_PHASE SCHEDULER_INTERVAL_MS "${RETIRED_SETTINGS[@]}" ${OWNED[@]+"${OWNED[@]}"}
SERVICE="${LEGACY_SERVICE}"

# The schema, by Alembic (backend/app/db/migrate.py). On the database the Next.js app
# built, the first run records the baseline as already there (alembic stamp 0001) once
# the live tables and columns are checked against it, and never runs the baseline SQL;
# every run then applies newer migrations. It stops, changing nothing, when the
# database lacks part of the baseline. MIGRATE=check only reports, read-only, and then
# stops the script before the service is deployed; MIGRATE=skip skips.
case "${MIGRATE}" in
  run)   MIGRATE_ARGS="-m,app.db.migrate" ;;
  check) MIGRATE_ARGS="-m,app.db.migrate,--check" ;;
  skip)  MIGRATE_ARGS="" ;;
esac
if [ -n "${MIGRATE_ARGS}" ]; then
  step "Database schema with Alembic (MIGRATE=${MIGRATE})"
  STACK_MIGRATE_JOB="${STACK_SERVICE}-migrate"
  if gcloud run jobs describe "${STACK_MIGRATE_JOB}" --region="${REGION}" >/dev/null 2>&1      && value_kinds jobs "${STACK_MIGRATE_JOB}" | grep -qvx "$([ "${SECRETS_MODE}" = "env" ] && echo plain || echo secret)"; then
    info "the schema job holds its values the other way; recreating it (it keeps no state)"
    gcloud run jobs delete "${STACK_MIGRATE_JOB}" --region="${REGION}" --quiet
  fi
  gcloud run jobs deploy "${STACK_MIGRATE_JOB}"     --image="${STACK_IMAGE}:${TAG}"     --region="${REGION}"     --service-account="${RUNTIME_SA}"     --set-cloudsql-instances="${CONN}"     "${JOB_VALUE_ARGS[@]}"     --command=python --args="${MIGRATE_ARGS}"     --max-retries=0 --task-timeout=600
  if ! gcloud run jobs execute "${STACK_MIGRATE_JOB}" --region="${REGION}" --wait; then
    warn "The schema job stopped. Its log says why (a missing table or column is listed there):"
    info "gcloud logging read 'resource.labels.job_name=${STACK_MIGRATE_JOB}' --limit=30 --format='value(textPayload)'"
    die "Nothing was deployed."
  fi
fi
if [ "${MIGRATE}" = "check" ]; then
  step "Checked only (MIGRATE=check): the schema and the service '${STACK_SERVICE}' were left as they were"
  info "The job's report (its 'plan:' line says what a real run would do; logs can take a minute to appear):"
  info "gcloud logging read 'resource.labels.job_name=${STACK_MIGRATE_JOB}' --limit=30 --freshness=1h --format='value(textPayload)'"
  info "To apply it and deploy this same image: IMAGE_TAG=${TAG} bash deploy/4-deploy-stack.sh"
  exit 0
fi

step "Deploying the Cloud Run service '${STACK_SERVICE}'"
if [ "${MIN_INSTANCES}" = "0" ]; then
  # The scheduler and automatic recovery (RECOVERY_ENABLED) run inside the app, with CPU kept
  # on (--no-cpu-throttling below): with no instance up, neither runs until someone opens the app.
  warn "MIN_INSTANCES=0: scheduled agents and run recovery stop whenever no instance is running. Use 1."
fi
DEPLOY_ARGS=(
  --image="${STACK_IMAGE}:${TAG}"
  --region="${REGION}"
  --service-account="${RUNTIME_SA}"
  --port=8080
  --execution-environment=gen2
  --cpu="${CPU}" --memory="${MEMORY}"
  # Agent runs carry on after the request that started them, and the scheduler ticks
  # between requests: both need CPU when no request is in flight.
  --timeout=3600
  --no-cpu-throttling
  --min-instances="${MIN_INSTANCES}" --max-instances="${MAX_INSTANCES}"
  --concurrency=40
  --set-cloudsql-instances="${CONN}"
  "${SERVICE_VALUE_ARGS[@]}"
)
if [ "${SERVICE_EXISTS}" = "0" ]; then
  # First deploy: the same files bucket as the Next.js app, at the same place.
  DEPLOY_ARGS+=(
    --add-volume="name=storage,type=cloud-storage,bucket=${BUCKET},mount-options=uid=1001;gid=1001"
    --add-volume-mount="volume=storage,mount-path=/data/storage"
  )
fi
if [ "${ACCESS_MODE}" = "public" ]; then
  DEPLOY_ARGS+=(--allow-unauthenticated)
elif [ "${ACCESS_MODE}" = "iap" ] || [ "${SERVICE_EXISTS}" = "0" ]; then
  DEPLOY_ARGS+=(--no-allow-unauthenticated)
fi
gcloud run deploy "${STACK_SERVICE}" "${DEPLOY_ARGS[@]}"

if [ "${ACCESS_MODE}" = "iap" ]; then
  step "Putting Identity-Aware Proxy in front of the service"
  reset_admin_file
  gcloud beta services identity create --service=iap.googleapis.com --project="${PROJECT_ID}" >/dev/null 2>&1 || true
  try_grant "IAP may call the Cloud Run service (roles/run.invoker)" \
    gcloud run services add-iam-policy-binding "${STACK_SERVICE}" --region="${REGION}" \
      --member="serviceAccount:service-${PROJECT_NUMBER}@gcp-sa-iap.iam.gserviceaccount.com" \
      --role=roles/run.invoker
  try_grant "turn on IAP for the Cloud Run service" \
    gcloud beta run services update "${STACK_SERVICE}" --region="${REGION}" --iap
  IFS=',' read -ra MEMBERS <<< "${IAP_MEMBERS}"
  for m in "${MEMBERS[@]}"; do
    m="$(echo "${m}" | xargs)"
    [ -n "${m}" ] || continue
    try_grant "${m} may open the app (roles/iap.httpsResourceAccessor)" \
      gcloud beta iap web add-iam-policy-binding \
        --resource-type=cloud-run --service="${STACK_SERVICE}" --region="${REGION}" \
        --member="${m}" --role=roles/iap.httpsResourceAccessor
  done
  if [ "${NEEDS_ADMIN}" = "1" ]; then
    warn "The app is deployed, but nobody can open it until these access steps are done."
    report_admin_file
    exit 1
  fi
elif [ "${ACCESS_MODE}" = "public" ]; then
  warn "ACCESS_MODE=public: anyone on the internet can reach this app. See 'Security' in deploy/README.md."
else
  info "ACCESS_MODE=keep: access to the app (IAP and who may open it) was left as it was."
fi

step "Checking the app"
sleep 5
if [ "${ACCESS_MODE}" = "public" ]; then
  code="$(curl -s -o /dev/null -w '%{http_code}' "${APP_URL}/api/health" || true)"
  info "health check: HTTP ${code} (200 means the app is up and reached the database)"
else
  info "The app is behind IAP, so an anonymous health check is refused by design."
  info "Recent log lines:"
  gcloud run services logs read "${STACK_SERVICE}" --region="${REGION}" --limit=15 2>/dev/null | sed 's/^/      /' || true
fi

step "Deployed"
info "Open: ${APP_URL}"
info "Scheduled agents fired from here: ${STACK_SCHEDULER} (STACK_SCHEDULER in deploy/config.sh)."
for pair in "${FLAG_SETTINGS[@]}"; do
  setting="${pair%%:*}"; var="${pair#*:}"
  value="$(sed -n "s/^${var}: \"\(.*\)\"\$/\1/p" "${TMP_DIR}/service.yaml" | tail -n 1)"
  if [ -n "${!setting}" ]; then src=" (${setting} in deploy/config.sh)"; elif [ -n "${value}" ]; then src=" (kept from the service)"; else src=""; fi
  info "${var}: ${value:-off (not set)}${src}"
done
