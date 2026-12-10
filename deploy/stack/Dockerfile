# The new stack in one image: the FastAPI backend, serving the built React frontend.
# Built from the repository root:
#
#   docker build -f deploy/stack/Dockerfile .
#
# (Cloud Build does this through deploy/stack/cloudbuild.yaml; deploy/4-deploy-stack.sh
# runs it.) The Next.js image (./Dockerfile) is separate and unchanged.

# --- 1. the React app ---------------------------------------------------------------
FROM node:22-alpine AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# --- 2. the API, with the React app's build beside it -------------------------------
FROM python:3.12-slim AS run
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH=/opt/venv/bin:$PATH
COPY --from=ghcr.io/astral-sh/uv:0.13.5 /uv /usr/local/bin/uv

WORKDIR /app/backend
# Dependencies first (exactly as locked, no development tools), so code changes
# rebuild only the layers below.
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

COPY backend/alembic.ini ./
COPY backend/migrations ./migrations
COPY backend/app ./app
COPY --from=web /web/dist /app/frontend/dist

# Which source this image was built from, for the status page and the logs.
COPY deploy/stack/fingerprint.py /tmp/fingerprint.py
COPY backend /tmp/src/backend
COPY frontend /tmp/src/frontend
COPY deploy/stack/Dockerfile /tmp/src/deploy/stack/Dockerfile
RUN python /tmp/fingerprint.py /tmp/src > /app/backend/.build-info.json && rm -rf /tmp/src /tmp/fingerprint.py

# The same user id as the Next.js image, so the files bucket mounted at /data/storage
# (uid=1001) is writable by both during the cutover.
RUN groupadd --system --gid 1001 app \
 && useradd --system --uid 1001 --gid app --home-dir /app --no-create-home app \
 && mkdir -p /data/storage && chown -R app:app /data
USER app

ENV ENV=production \
    STORAGE_DIR=/data/storage \
    FRONTEND_DIST=/app/frontend/dist \
    PORT=8080
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import os,urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"PORT\"]}/api/health', timeout=4)"
# One process: requests are async, and the scheduler (SCHEDULER_ENABLED) ticks inside it.
# Cloud Run allows ten seconds after its stop signal: requests get three to finish, so the
# app's own shutdown (recovery hands its runs back, app/engine/recovery.py) runs in time.
CMD ["sh", "-c", "exec uvicorn app.main:create_app --factory --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips='*' --timeout-graceful-shutdown 3"]
