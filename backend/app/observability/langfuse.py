"""LLM tracing with Langfuse (Langfuse Cloud free tier by default).

Off unless LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY are set, so the app and the
tests run without an account. When on, every LangGraph run gets a trace id we
choose, so the run can be linked to its trace.

Tracing must never slow or fail a run: spans are exported in the background by the
SDK, and the one lookup we need (the project id, for trace links) happens once in
the background at start-up. Until it succeeds, runs still carry a trace id but no link.
"""

import asyncio
from typing import Any

import structlog
from langfuse import Langfuse
from langfuse.langchain import CallbackHandler

from app.core.config import Settings

log = structlog.get_logger(__name__)


class Tracing:
    def __init__(self, settings: Settings) -> None:
        self._public_key = settings.langfuse_public_key
        self._base_url = settings.langfuse_base_url.rstrip("/")
        self._project_id: str | None = None
        self._warmup: asyncio.Task[None] | None = None
        self.client: Langfuse | None = None
        if settings.langfuse_enabled:
            self.client = Langfuse(
                public_key=settings.langfuse_public_key,
                secret_key=settings.langfuse_secret_key.get_secret_value() if settings.langfuse_secret_key else None,
                base_url=self._base_url,
                environment=settings.env,
            )
            log.info("langfuse.enabled", base_url=self._base_url)
        else:
            log.info("langfuse.disabled", reason="LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY not set")

    @property
    def enabled(self) -> bool:
        return self.client is not None

    def start(self) -> None:
        """Look up the project id in the background (the SDK call is blocking)."""
        if self.client and not self._warmup:
            self._warmup = asyncio.create_task(self._load_project_id())

    async def _load_project_id(self) -> None:
        client = self.client
        if client is None:
            return
        try:
            projects = await asyncio.to_thread(client.api.projects.get)
            self._project_id = projects.data[0].id if projects.data else None
            log.info("langfuse.project", project_id=self._project_id)
        except Exception as exc:  # tracing is best effort
            log.warning("langfuse.unreachable", error=str(exc)[:200])

    def new_trace_id(self) -> str | None:
        return Langfuse.create_trace_id() if self.client else None

    def callbacks(self, trace_id: str | None) -> list[Any]:
        """LangChain/LangGraph callbacks that send this run to Langfuse (none when off)."""
        if not self.client or not trace_id:
            return []
        return [CallbackHandler(public_key=self._public_key, trace_context={"trace_id": trace_id})]

    def trace_url(self, trace_id: str | None) -> str | None:
        """A link to the trace in Langfuse, built without a network call; None until the project is known."""
        if not self.client or not trace_id or not self._project_id:
            return None
        return f"{self._base_url}/project/{self._project_id}/traces/{trace_id}"

    async def stop(self) -> None:
        if self._warmup and not self._warmup.done():
            self._warmup.cancel()
        if self.client:
            # Flushing waits on the network; keep it off the event loop.
            await asyncio.to_thread(self.client.shutdown)
