"""Settings, read from the environment (and backend/.env locally).

The app refuses to start without the values it cannot work without, rather than
falling back to a default that would only fail later.
"""

from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import parse_qs, urlsplit, urlunsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.security.crypto import Keyring, keyring, parse_keys

Environment = Literal["local", "test", "staging", "production"]


def as_async_url(url: str) -> str:
    """A database URL for the async driver. `postgresql://` and `postgres://` (as the
    Next.js app and Cloud SQL write them) become `postgresql+asyncpg://`; with a socket
    in `?host=` the placeholder host before it is dropped, as both drivers want."""
    parts = urlsplit(url)
    if parts.scheme not in ("postgres", "postgresql"):
        return url
    netloc = parts.netloc
    if "host" in parse_qs(parts.query) and "@" in netloc:
        netloc = netloc.rsplit("@", 1)[0] + "@"
    return urlunsplit(("postgresql+asyncpg", netloc, parts.path, parts.query, parts.fragment))


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    env: Environment = "local"
    log_level: str = "INFO"

    # Async driver for the app, e.g. postgresql+asyncpg://user:pass@localhost:5432/agent_studio_v2.
    # The Next.js app's form (postgresql://…, also through a Cloud SQL socket with
    # ?host=/cloudsql/…) is accepted too, so both apps can share one DATABASE_URL secret.
    database_url: str
    # Sync driver for Alembic. Derived from database_url when not set.
    migration_database_url: str | None = None

    @field_validator("database_url")
    @classmethod
    def _async_driver(cls, v: str) -> str:
        return as_async_url(v)

    # Shared with the current Next.js app: the same value lets both read the same
    # session cookie while features move across.
    auth_secret: SecretStr

    # The keys connection secrets are sealed with: "id:key,id:key", each 32 bytes in base64
    # (`python -m app.security.rotate --new-key` makes one). The first seals everything new;
    # the others are only read, so a key can be replaced without a moment when something cannot
    # be opened. Unset: sealed with a key derived from AUTH_SECRET, as the Next.js app does.
    # Set it only once the Next.js app no longer uses the same database: it cannot read these.
    encryption_keys: SecretStr | None = None

    @field_validator("encryption_keys")
    @classmethod
    def _usable_keys(cls, v: SecretStr | None) -> SecretStr | None:
        if v is not None:
            parse_keys(v.get_secret_value())
        return v

    # How many proxies of ours stand in front of the API: Cloud Run alone is 1, a load balancer
    # in front of it makes 2, none is 0. The caller's address, which sign-in lock-outs use, is
    # read that many entries from the end of X-Forwarded-For; anything before was sent by the
    # caller and is not believed.
    trusted_proxy_hops: int = Field(default=1, ge=0)

    # Text an agent reads from outside (pages, files, databases, APIs, outside agents) is marked as
    # data the model must not obey (app/security/untrusted.py). On by default; off, the model is
    # told exactly what it was told before, which the recorded evaluations of this repository need.
    # Runs already started keep what they started with.
    mark_untrusted_output: bool = True

    # LLM tracing (Langfuse Cloud by default). Off unless both keys are set.
    langfuse_public_key: str | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_base_url: str = "https://cloud.langfuse.com"

    # One OpenTelemetry trace for each run, on either runtime (app/observability/otel.py), with ids,
    # names, counts and times, never what was said or done. none (off), console, file (JSON lines,
    # under the storage folder) or otlp: any collector that takes OTLP over HTTP.
    otel_exporter: Literal["none", "console", "file", "otlp"] = "none"
    # For otlp: the whole address, path included, and its headers (name=value, separated by commas).
    otel_endpoint: str = ""
    otel_headers: SecretStr | None = None
    otel_file: str = "traces/spans.jsonl"
    # The share of runs and requests traced, 0 to 1. A run is traced whole or not at all.
    otel_sample_ratio: float = Field(default=1.0, ge=0, le=1)

    # Tells a workspace's owner and admins when something needs attention (app/engine/alerts.py),
    # through its own email and Slack. Off by default; the Operations page shows it either way.
    alerts_enabled: bool = False
    alerts_interval_seconds: float = 300

    # Where people open this app (the React frontend), for links in emails. Empty: the
    # emails go without a link, as the Next.js app's do when its APP_URL is unset.
    app_url: str = ""

    # A server-wide Gemini key, as the Next.js app's GEMINI_API_KEY: workspaces without
    # their own Gemini connection run on it, so Usage shows Gemini as configured.
    gemini_api_key: SecretStr | None = None
    # Lets an AI model service on a private address (a self-hosted Ollama) be used,
    # as the Next.js app's ALLOW_PRIVATE_MODEL_URLS. Off: such addresses are refused.
    allow_private_model_urls: bool = False

    # Where uploaded and generated files live: the same folder as the Next.js app's
    # STORAGE_DIR, so both read the same files. A relative path is resolved from the
    # folder the API starts in (backend/), so the default is the repository's storage/.
    storage_dir: str = "../storage"

    # Scheduled agents. POST /api/cron fires whatever is due when called with this
    # secret (x-cron-secret), as the Next.js app's CRON_SECRET; unset, it refuses.
    cron_secret: SecretStr | None = None
    # Also fire them from inside this process, once a minute. Off by default, so a
    # development API pointed at a shared database never fires anyone's schedules.
    # Safe on several instances: due agents are claimed with `skip locked`.
    scheduler_enabled: bool = False
    scheduler_interval_seconds: float = 60

    # ADK runs only where this is on. Off by default. Turning it off is the kill switch: new runs
    # of agents on ADK fall back to Classic, and none that began on ADK is carried on
    # (app/engine/runtime_choice.py).
    adk_runtime_enabled: bool = False
    # What a new agent starts on where ADK is enabled; "classic" keeps ADK a choice. Agents that
    # exist stay where they are until they are moved (Agent runtime, or python -m app.runtime_move).
    default_runtime: Literal["adk", "classic"] = "adk"

    # MCP servers (app/tools/mcp_tools.py): tools other systems offer to agents. None is used until
    # an admin adds the server and approves the tool. Off is the kill switch: no server is
    # contacted, and a run whose agent uses one ends at once, saying so.
    mcp_enabled: bool = True
    # The servers this installation allows, separated by commas (mcp.example.com, *.example.com).
    # Empty: any on the public internet that an admin of the workspace adds.
    mcp_allowed_hosts: str = ""
    # Lets a server, and its sign-in service, be on a private address or without https: for a
    # developer's own machine, or a private network where that is meant.
    mcp_allow_private_urls: bool = False

    # Agents that run somewhere else, reached over A2A (app/integrations/a2a.py): the same three
    # settings. Off, none is contacted, and a run that uses one ends at once, saying so.
    a2a_enabled: bool = True
    a2a_allowed_hosts: str = ""
    a2a_allow_private_urls: bool = False

    # Single sign-on (app/api/sso.py): a workspace's owner can connect its identity provider (OpenID
    # Connect). Nothing changes until one does. Off is the kill switch: only passwords open a session.
    sso_enabled: bool = True
    # Lets an identity provider be on a private address or without https: for a developer's own
    # machine, or a private network where that is meant.
    sso_allow_private_urls: bool = False

    # The most one piece of work may start of other agents' runs, and spend across all of them,
    # when agents hand work to each other (app/engine/delegation.py). 0: no limit. What a run may
    # do itself is bounded by its own step and usage limits.
    delegation_max_runs: int = 25
    delegation_max_usd: float = 10.0

    # The action log on the classic engine (Phase 1b stage 3, ADR-006): a side-effecting call
    # is logged before it runs, and a tool turn is saved before each call, so a resumed run
    # carries on with the same calls and never repeats one that cannot safely be repeated.
    # Off by default: off, the engine behaves exactly as before.
    action_log_enabled: bool = False

    # Outcome checks (Phase 1b stage 5, ADR-006 §2.4): with the action log on, a call that may
    # already have happened and cannot be repeated asks a person "Did this happen?" instead of
    # failing the run. Off by default, and only for databases whose Next.js app has the guard
    # (src/lib/approval-kind.ts, Decision 6). Off, such a run fails closed (Decision 2); a
    # check already raised stays answerable either way.
    outcome_checks_enabled: bool = False
    # Reminders for an unanswered check (UX D3: after 4 hours, then daily), looked for this often.
    outcome_check_reminder_interval_seconds: float = 300

    # Automatic recovery (Phase 1b stage 6, app/engine/recovery.py): a worker in the app that
    # carries on runs whose worker stopped (its lease ran out) and runs whose decision or
    # answer was recorded but never acted on. Only runs started with the action log on
    # (runs.resumable), and only while the action log is on: without the log a resumed run
    # could repeat what it had already done. Off by default. Safe on several instances: each
    # run is taken over by one atomic claim.
    recovery_enabled: bool = False
    recovery_interval_seconds: float = 60
    # Takeovers after which a run that keeps stopping is ended instead (a crash loop).
    recovery_max_attempts: int = 3
    # Runs one instance carries on at once: after an outage the backlog is worked through a
    # few at a time, so it cannot use up the database pool (5 + 5) or the model's rate limit.
    # Several instances share the backlog: each claims different runs.
    recovery_max_in_flight: int = 5

    # Evaluations (app/evals/): the most one live evaluation may spend, whatever is asked for,
    # and the most a workspace's evaluations may spend in a day (its own timezone). Recorded
    # evaluations call nothing and spend nothing. The workspace's usage limits apply as well.
    evals_max_usd: float = 10.0
    evals_daily_usd: float = 20.0
    evals_max_cases: int = 50
    # Cases run at the same time, and how long one may take.
    evals_concurrency: int = 3
    evals_case_seconds: float = 900

    # Staging drills (app/staging/drills.py): model and outbound calls are answered by a script
    # inside the process (nothing leaves it), and the process stops itself at the kill point a
    # drill names, so crash, redeploy and recovery can be measured on a real deployment
    # (drills/run.py). Refused in production. Off by default.
    staging_drills_enabled: bool = False
    # How long the scripted model takes to answer, so runs are mid-flight when a drill stops them.
    staging_drill_delay_seconds: float = 2.0

    # Row-level security audit (app/db/rls_audit.py): every statement is compared with what the
    # workspace alone could see, and a difference is logged. Nothing is enforced or changed, but
    # each statement runs twice: for tests, CI and staging, and refused in production.
    rls_audit: bool = False

    @model_validator(mode="after")
    def _no_drills_in_production(self) -> "Settings":
        if self.staging_drills_enabled and self.env == "production":
            raise ValueError("STAGING_DRILLS_ENABLED is refused when ENV is production.")
        if self.otel_exporter == "otlp" and not self.otel_endpoint.startswith(("https://", "http://")):
            raise ValueError("OTEL_ENDPOINT must be the collector's web address when OTEL_EXPORTER is otlp.")
        if self.rls_audit and self.env == "production":
            raise ValueError("RLS_AUDIT is refused when ENV is production: it runs every statement twice.")
        return self

    # The built React app (frontend/dist), served by the API itself in production so
    # one container is the whole app. Unset in development, where Vite serves it.
    frontend_dist: str | None = None

    @property
    def storage_root(self) -> Path:
        return Path(self.storage_dir).resolve()

    def stored_path(self, p: str) -> Path:
        """A stored file's path, ready to open. Paths saved before they were made absolute
        are relative to the Next.js app's folder, the storage folder's parent."""
        path = Path(p)
        return path if path.is_absolute() else (self.storage_root.parent / path).resolve()

    @property
    def migration_url(self) -> str:
        if self.migration_database_url:
            return self.migration_database_url
        return self.database_url.replace("+asyncpg", "+psycopg", 1)

    @property
    def secrets(self) -> Keyring:
        """What stored connection secrets are sealed and opened with."""
        return keyring(
            self.auth_secret.get_secret_value(),
            self.encryption_keys.get_secret_value() if self.encryption_keys else "",
        )

    @property
    def mcp_hosts(self) -> tuple[str, ...]:
        return tuple(h.strip().lower() for h in self.mcp_allowed_hosts.split(",") if h.strip())

    @property
    def a2a_hosts(self) -> tuple[str, ...]:
        return tuple(h.strip().lower() for h in self.a2a_allowed_hosts.split(",") if h.strip())

    @property
    def server_gemini_key(self) -> str:
        """GEMINI_API_KEY, or "" when it is not set."""
        return self.gemini_api_key.get_secret_value() if self.gemini_api_key else ""

    @property
    def otel_header_map(self) -> dict[str, str]:
        raw = self.otel_headers.get_secret_value() if self.otel_headers else ""
        pairs = (h.split("=", 1) for h in raw.split(",") if "=" in h)
        return {name.strip().lower(): value.strip() for name, value in pairs}

    @property
    def langfuse_enabled(self) -> bool:
        return bool(self.langfuse_public_key and self.langfuse_secret_key)

    @property
    def dev_routes_enabled(self) -> bool:
        """Developer-only endpoints exist locally and in tests, never in staging or production."""
        return self.env in ("local", "test")


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]  # values come from the environment
