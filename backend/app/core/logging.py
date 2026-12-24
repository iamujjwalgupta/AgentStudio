"""Structured logging and a request id on every request.

Locally logs are readable lines; elsewhere they are JSON, which Cloud Logging
parses (the `severity` field sets the level). Every line logged while handling a
request carries its request_id, taken from the caller or Cloud Run's trace header.
"""

import logging
import uuid
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

import structlog
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from app.observability import otel


def _severity(_: Any, method: str, event: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
    event["severity"] = event.get("level", method).upper()
    return event


def configure_logging(env: str, level: str = "INFO") -> None:
    renderer: structlog.types.Processor = (
        structlog.dev.ConsoleRenderer() if env == "local" else structlog.processors.JSONRenderer()
    )
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            _severity,
            structlog.processors.format_exc_info,
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(
            logging.getLevelNamesMapping().get(level.upper(), logging.INFO)
        ),
        cache_logger_on_first_use=True,
    )


def _route(request: Request) -> str | None:
    """The whole path of the route that answered. A route in an included router knows only its own
    part; what it was included under is in FastAPI's own notes on the request."""
    included = request.scope.get("fastapi", {}).get("effective_route_context")
    return getattr(included, "path", None) or getattr(request.scope.get("route"), "path", None)


class RequestIdMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        trace = request.headers.get("x-cloud-trace-context", "").split("/")[0]
        request_id = request.headers.get("x-request-id") or trace or uuid.uuid4().hex
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id, path=request.url.path)
        with otel.request(request.method, request_id) as mark:
            response = await call_next(request)
            # The route as it is written (/api/runs/{run_id}), never the address asked for.
            route = _route(request)
            mark.set({"http.route": route, "http.response.status_code": response.status_code})
            if route:
                otel.name(mark, f"{request.method} {route}")
            if response.status_code >= 500:
                mark.failed(str(response.status_code))
        response.headers["x-request-id"] = request_id
        return response
