"""The FastAPI application: `uvicorn app.main:create_app --factory`.

A factory, so importing this module reads no settings and opens no connections.

Everything is under /api, matching the paths the frontend already uses, so routes
can move from Next.js to here one at a time.
"""

import asyncio
import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import structlog
from fastapi import FastAPI

from app.api import (
    agent_edit,
    agents,
    api_keys,
    app_proxy,
    approvals,
    apps,
    audit,
    auth,
    chats,
    connections,
    cron,
    deliverables,
    dev,
    documents,
    evals,
    health,
    identity,
    mcp,
    members,
    notifications,
    operations,
    platform,
    public_api,
    runs,
    runtimes,
    sandbox,
    scim,
    security_settings,
    shares,
    skill_feedback,
    skill_packages,
    skills,
    sso,
    usage,
    workspace,
    workspace_time,
)
from app.api.deps import install_blocked
from app.core.config import Settings, get_settings
from app.core.headers import SecurityHeadersMiddleware
from app.core.logging import RequestIdMiddleware, configure_logging
from app.db.session import build_engine, build_sessionmaker
from app.db.tenancy import cross_workspace
from app.engine.alerts import alerts_running
from app.engine.context import Deps
from app.engine.outcome_checks import reminders_running
from app.engine.recovery import recovery_running
from app.engine.scheduler import scheduler_running
from app.observability import otel
from app.observability.langfuse import Tracing
from app.security.limits import LoginLimiter
from app.security.rotate import warn_of_missing_keys
from app.security.ssrf import outside_client
from app.spa import mount_frontend

log = structlog.get_logger(__name__)


def _build_fingerprint() -> str:
    """The source fingerprint written into the image at build time, else "local"."""
    for candidate in (Path(".build-info.json"), Path(__file__).resolve().parents[2] / ".build-info.json"):
        try:
            return json.loads(candidate.read_text())["fingerprint"]
        except (OSError, ValueError, KeyError):
            continue
    return "local"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.env, settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        app.state.settings = settings
        app.state.build = _build_fingerprint()
        app.state.engine = build_engine(settings.database_url, rls_audit=settings.rls_audit)
        app.state.sessionmaker = build_sessionmaker(app.state.engine)
        app.state.login_limiter = LoginLimiter(app.state.sessionmaker, settings.auth_secret.get_secret_value())
        app.state.tracing = Tracing(settings)
        app.state.tracing.start()
        traces = otel.build(settings)
        otel.install(traces)
        # To outside services: model providers, tools, connection tests. Follows
        # redirects, as fetch does.
        app.state.http = outside_client(timeout=httpx.Timeout(30, connect=10), follow_redirects=True)
        app.state.fault = None
        if settings.staging_drills_enabled:  # staging only: refused in production by the settings
            from app.staging import drills

            await app.state.http.aclose()
            drills.install(
                app.state, settings.storage_root, settings.staging_drill_delay_seconds, httpx.Timeout(30, connect=10)
            )
        with cross_workspace("every workspace's secrets are checked at start-up"):
            await warn_of_missing_keys(app.state.sessionmaker, settings.secrets)
        log.info("app.started", env=settings.env, build=app.state.build)
        try:
            # Scheduled agents, fired from here when SCHEDULER_ENABLED is set; interrupted runs
            # carried on from here when RECOVERY_ENABLED (and ACTION_LOG_ENABLED) are set; unanswered
            # outcome checks reminded from here when OUTCOME_CHECKS_ENABLED is set.
            async with (
                scheduler_running(Deps.of(app), settings.scheduler_enabled, settings.scheduler_interval_seconds),
                recovery_running(Deps.of(app)),
                reminders_running(Deps.of(app)),
                alerts_running(Deps.of(app)),
            ):
                yield
        finally:
            if settings.staging_drills_enabled:
                from app.staging import drills

                drills.uninstall()
            await app.state.http.aclose()
            await app.state.tracing.stop()
            if traces is not None:
                otel.install(None)
                await asyncio.to_thread(traces.shutdown)  # sends what is left, over the network
            await app.state.engine.dispose()
            log.info("app.stopped")

    app = FastAPI(
        title="Agent Studio API",
        version="0.1.0",
        lifespan=lifespan,
        # API docs only where developers work.
        docs_url="/api/docs" if settings.dev_routes_enabled else None,
        redoc_url=None,
        openapi_url="/api/openapi.json" if settings.dev_routes_enabled else None,
        # FastAPI would put whole addresses (a sign-in's one-time code among them) and error texts
        # in the traces of whoever collects them in this process, as Langfuse does. Requests are
        # traced without either in app/observability/otel.py.
        telemetry={"tracing": False, "metrics": False, "logs": False, "auto_configure": False},
    )
    app.add_middleware(RequestIdMiddleware)
    # Added last, so outermost: on every answer, refusals included (not on a crash's bare 500).
    app.add_middleware(
        SecurityHeadersMiddleware, docs=settings.dev_routes_enabled, https=settings.env in ("staging", "production")
    )
    install_blocked(app)
    app.add_exception_handler(platform.PlatformClosed, platform.closed)
    app.add_exception_handler(platform.PlatformRefused, platform.refused)
    app.include_router(health.router, prefix="/api")
    app.include_router(auth.router, prefix="/api")
    app.include_router(sso.router, prefix="/api")
    app.include_router(identity.router, prefix="/api")
    app.include_router(scim.router, prefix="/api")
    app.include_router(platform.router, prefix="/api")
    app.include_router(workspace.router, prefix="/api")
    app.include_router(workspace_time.router, prefix="/api")
    app.include_router(agents.router, prefix="/api")
    app.include_router(agent_edit.router, prefix="/api")
    app.include_router(evals.router, prefix="/api")
    app.include_router(operations.router, prefix="/api")
    app.include_router(notifications.router, prefix="/api")
    app.include_router(runtimes.router, prefix="/api")
    app.include_router(shares.router, prefix="/api")
    app.include_router(approvals.router, prefix="/api")
    app.include_router(runs.router, prefix="/api")
    app.include_router(chats.router, prefix="/api")
    app.include_router(cron.router, prefix="/api")
    app.include_router(members.router, prefix="/api")
    app.include_router(api_keys.router, prefix="/api")
    app.include_router(audit.router, prefix="/api")
    app.include_router(usage.router, prefix="/api")
    app.include_router(connections.router, prefix="/api")
    app.include_router(mcp.router, prefix="/api")
    app.include_router(security_settings.router, prefix="/api")
    app.include_router(skill_feedback.router, prefix="/api")
    app.include_router(skills.router, prefix="/api")
    app.include_router(skill_packages.router, prefix="/api")
    app.include_router(apps.router, prefix="/api")
    app.include_router(sandbox.router, prefix="/api")
    app.include_router(deliverables.router, prefix="/api")
    app.include_router(documents.router, prefix="/api")
    app.include_router(public_api.router, prefix="/api")
    if settings.dev_routes_enabled:
        app.include_router(dev.router, prefix="/api")
    # Last: its /api/v1/... and /assets/... catch-alls must never shadow a real route.
    app.include_router(app_proxy.router, prefix="/api")
    app.include_router(app_proxy.assets_router)
    # The React app's pages and bundles, when this process serves them (production).
    mount_frontend(app, settings.frontend_dist)
    return app
