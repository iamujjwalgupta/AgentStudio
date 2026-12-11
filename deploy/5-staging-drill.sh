#!/usr/bin/env bash
# Staging drills on Cloud Run: the new stack on its OWN service and its OWN database, with
# STAGING_DRILLS_ENABLED (scripted model, no outside calls, crashes on purpose), driven by
# backend/drills/run.py through the three flag stages. Production is not touched: not its
# service, not its database (the stack's deploy, 4-deploy-stack.sh, shares that one), not
# its settings.
#
#   bash deploy/5-staging-drill.sh            deploy staging, run the drill, scale staging to zero
#   bash deploy/5-staging-drill.sh deploy     deploy (or refresh) the staging service only
#   bash deploy/5-staging-drill.sh drill      run the drill against the deployed staging service
#   bash deploy/5-staging-drill.sh teardown   delete the staging service, its job and its database
#
# Settings (environment): STAGING_SERVICE (default <SERVICE>-staging), STAGING_DB (default
# <DB_NAME>_staging), IMAGE_TAG=<tag> to reuse an image 4-deploy-stack.sh built,
# DRILL_N (runs of each kind per stage, default 2), DRILL_LOAD (extra crashed runs, default 12),
# DRILL_REDEPLOY_DELAY (model delay of the runs the redeploy catches, default 90 s).
# Cost: a staging instance (1 CPU, CPU always on) while the drill runs, about 40-60 minutes;
# scaled to zero afterwards. No model spend: the model is scripted.
source "$(dirname "$0")/lib.sh"

STAGING_SERVICE="${STAGING_SERVICE:-${SERVICE}-staging}"
STAGING_DB="${STAGING_DB:-${DB_NAME}_staging}"
STAGING_JOB="${STAGING_SERVICE}-migrate"
STAGING_DIR="staging"                       # folder of the files bucket the staging service sees
STACK_IMAGE="${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPO}/stack"
VALUES_FILE="${HOME}/.agent-studio-staging-${PROJECT_ID}.env"
PROXY_PORT="${PROXY_PORT:-5544}"
ACTION="${1:-all}"

require_project
cd "${ROOT_DIR}"
[ "${STAGING_DB}" != "${DB_NAME}" ] || die "STAGING_DB must not be the production database (${DB_NAME})."
case "${STAGING_DB}" in *_staging) ;; *) die "STAGING_DB must end in _staging (the drill refuses any other)." ;; esac
case "${STAGING_SERVICE}" in "${SERVICE}"|"${SERVICE}-v2"|"${STACK_SERVICE:-}") die "STAGING_SERVICE must be its own service." ;; esac
CONN="$(sql_connection_name)" || die "Cloud SQL instance not found."

# The staging database's URL: production's DATABASE_URL with the database name changed, so the
# same Cloud SQL user and password reach it. Read, never written back.
staging_values() {
  local prod=""
  if [ "${SECRETS_MODE}" = "env" ]; then
    load_plain_secrets
    prod="${DATABASE_URL}"
  else
    prod="$(gcloud secrets versions access latest --secret=DATABASE_URL)"
  fi
  STAGING_DATABASE_URL="${prod/\/${DB_NAME}\?//${STAGING_DB}?}"
  [ "${STAGING_DATABASE_URL}" != "${prod}" ] || die "Could not derive the staging database URL from DATABASE_URL."
  # Its own AUTH_SECRET: production sessions and saved connections mean nothing on staging.
  # shellcheck disable=SC1090
  [ -f "${VALUES_FILE}" ] && source "${VALUES_FILE}"
  if [ -z "${STAGING_AUTH_SECRET:-}" ]; then
    STAGING_AUTH_SECRET="$(openssl rand -hex 32)"
    ( umask 077; printf 'STAGING_AUTH_SECRET=%q\n' "${STAGING_AUTH_SECRET}" > "${VALUES_FILE}" )
    info "a new staging AUTH_SECRET, kept in ${VALUES_FILE} (readable only by you)"
  fi
}

deploy_staging() {
  step "Database ${STAGING_DB} on ${SQL_INSTANCE}"
  if gcloud sql databases describe "${STAGING_DB}" --instance="${SQL_INSTANCE}" >/dev/null 2>&1; then
    info "exists"
  else
    gcloud sql databases create "${STAGING_DB}" --instance="${SQL_INSTANCE}"
  fi
  staging_values

  if [ -n "${IMAGE_TAG:-}" ]; then
    TAG="${IMAGE_TAG}"
    step "Reusing the image ${STACK_IMAGE}:${TAG}"
  else
    TAG="staging-$(date -u +%Y%m%d-%H%M%S)"
    step "Building the image ${STACK_IMAGE}:${TAG} with Cloud Build (5-10 minutes)"
    gcloud builds submit --config=deploy/stack/cloudbuild.yaml --ignore-file=deploy/stack/gcloudignore \
      --substitutions="_IMAGE=${STACK_IMAGE}:${TAG}" .
  fi

  TMP_DIR="$(mktemp -d)"
  trap 'rm -rf "${TMP_DIR}"' EXIT
  write_env_yaml "${TMP_DIR}/job.yaml" "DATABASE_URL=${STAGING_DATABASE_URL}" "AUTH_SECRET=${STAGING_AUTH_SECRET}" "ENV=staging"
  write_env_yaml "${TMP_DIR}/service.yaml" \
    "DATABASE_URL=${STAGING_DATABASE_URL}" "AUTH_SECRET=${STAGING_AUTH_SECRET}" "ENV=staging" \
    "STORAGE_DIR=/data/storage" "SCHEDULER_ENABLED=false" "GEMINI_API_KEY=drill" \
    "APP_URL=https://${STAGING_SERVICE}-${PROJECT_NUMBER}.${REGION}.run.app" \
    "STAGING_DRILLS_ENABLED=true" "STAGING_DRILL_DELAY_SECONDS=2" \
    "ACTION_LOG_ENABLED=false" "OUTCOME_CHECKS_ENABLED=false" "RECOVERY_ENABLED=false" "ADK_RUNTIME_ENABLED=false"

  step "Schema of ${STAGING_DB} (Alembic, from empty)"
  gcloud run jobs deploy "${STAGING_JOB}" --image="${STACK_IMAGE}:${TAG}" --region="${REGION}" \
    --service-account="${RUNTIME_SA}" --set-cloudsql-instances="${CONN}" --env-vars-file="${TMP_DIR}/job.yaml" \
    --command=python --args="-m,app.db.migrate" --max-retries=0 --task-timeout=600
  gcloud run jobs execute "${STAGING_JOB}" --region="${REGION}" --wait || die "The staging schema job stopped; nothing deployed."

  # The bucket folder the staging service mounts (only-dir); an empty marker makes it exist.
  printf '' | gcloud storage cp - "gs://${BUCKET}/${STAGING_DIR}/.keep" >/dev/null

  step "Deploying ${STAGING_SERVICE} (staging only; drills on; all Phase 1b flags off)"
  gcloud run deploy "${STAGING_SERVICE}" --image="${STACK_IMAGE}:${TAG}" --region="${REGION}" \
    --service-account="${RUNTIME_SA}" --port=8080 --execution-environment=gen2 \
    --cpu=1 --memory="${MEMORY}" --timeout=3600 --no-cpu-throttling \
    --min-instances=1 --max-instances=2 --concurrency=40 \
    --set-cloudsql-instances="${CONN}" --env-vars-file="${TMP_DIR}/service.yaml" \
    --add-volume="name=storage,type=cloud-storage,bucket=${BUCKET},mount-options=only-dir=${STAGING_DIR};uid=1001;gid=1001" \
    --add-volume-mount="volume=storage,mount-path=/data/storage" \
    --no-allow-unauthenticated --labels=purpose=staging-drill
}

run_drill() {
  staging_values
  local url pass
  url="$(gcloud run services describe "${STAGING_SERVICE}" --region="${REGION}" --format='value(status.url)')"
  [ -n "${url}" ] || die "The staging service is not deployed: bash deploy/5-staging-drill.sh deploy"
  pass="$(printf '%s' "${STAGING_DATABASE_URL}" | sed -E 's#^[a-z+]+://[^:]+:([^@]*)@.*#\1#')"

  step "Cloud SQL proxy on 127.0.0.1:${PROXY_PORT} (for the drill's measurements)"
  command -v cloud-sql-proxy >/dev/null 2>&1 || die "cloud-sql-proxy not found (Cloud Shell has it)."
  cloud-sql-proxy --port "${PROXY_PORT}" "${CONN}" >/tmp/staging-drill-proxy.log 2>&1 &
  local proxy=$!
  trap 'kill ${proxy} 2>/dev/null || true' EXIT
  sleep 4

  step "The drill (three flag stages; about 40-60 minutes)"
  command -v uv >/dev/null 2>&1 || { curl -LsSf https://astral.sh/uv/install.sh | sh; export PATH="${HOME}/.local/bin:${PATH}"; }
  local report="${HOME}/staging-drill-$(date -u +%Y%m%d-%H%M%S).json"
  ( cd backend && \
    DRILL_DATABASE_URL="postgresql+asyncpg://postgres:${pass}@127.0.0.1:${PROXY_PORT}/${STAGING_DB}" \
    DRILL_AUTH_SECRET="${STAGING_AUTH_SECRET}" \
    uv run --frozen python -u -m drills.run --target cloudrun --url "${url}" --service "${STAGING_SERVICE}" \
      --region "${REGION}" --bucket-dir "gs://${BUCKET}/${STAGING_DIR}" \
      --n "${DRILL_N:-2}" --load "${DRILL_LOAD:-12}" --redeploy-delay "${DRILL_REDEPLOY_DELAY:-90}"       --report "${report}" )
  info "Report: ${report}"

  step "Scaling ${STAGING_SERVICE} to zero (drills stay on; flags as the drill left them)"
  gcloud run services update "${STAGING_SERVICE}" --region="${REGION}" --min-instances=0 --quiet
}

teardown() {
  step "Deleting ${STAGING_SERVICE}, ${STAGING_JOB} and the database ${STAGING_DB}"
  read -r -p "Type ${STAGING_DB} to confirm: " answer
  [ "${answer}" = "${STAGING_DB}" ] || die "Not confirmed; nothing deleted."
  gcloud run services delete "${STAGING_SERVICE}" --region="${REGION}" --quiet || true
  gcloud run jobs delete "${STAGING_JOB}" --region="${REGION}" --quiet || true
  gcloud sql databases delete "${STAGING_DB}" --instance="${SQL_INSTANCE}" --quiet
  info "Files the drill wrote are under gs://${BUCKET}/${STAGING_DIR}/ (delete with: gcloud storage rm -r gs://${BUCKET}/${STAGING_DIR})"
}

case "${ACTION}" in
  all)      deploy_staging; run_drill ;;
  deploy)   deploy_staging ;;
  drill)    run_drill ;;
  teardown) teardown ;;
  *)        die "Usage: bash deploy/5-staging-drill.sh [all|deploy|drill|teardown]" ;;
esac
