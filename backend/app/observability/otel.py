"""One OpenTelemetry trace for each run, made at the layers both runtimes share.

    run                       the whole run, sent when it ends (waiting for people included)
      invoke_agent            one stretch of work on it by one worker: a start, a resume, a takeover
        chat <model>          a model call (app/llm/step.py)
        execute_tool <tool>   an action carried out (app/tools/registry.py)
      wait_for_person         from asking for an approval, or about an outcome, to the answer
    <METHOD> <route>          one API request, a trace of its own

A run's trace id is worked out from the run's id (`trace_id_of`), so every process that works on
the run adds to the same trace, days apart, with nothing to pass along or store. Names follow
OpenTelemetry's GenAI conventions (`gen_ai.*`); what is ours is under `agent_studio.*`.

**No content leaves.** A span carries only the attributes in ALLOWED: ids, names of models and
tools, counts, times and outcomes. Never a prompt, a reply, a tool's arguments or result, a
person's name or address, nor an error's words (they can quote any of these): only its type.
Anything else is dropped, whoever sets it.

**Never in the way.** Off by default (OTEL_EXPORTER=none): nothing is made. On, spans are sent in
the background, and a problem here is logged and otherwise ignored.

The provider is ours alone, not OpenTelemetry's global one: libraries that make spans of their
own (ADK's hold whole prompts) do not end up in these traces.
"""

import functools
import hashlib
import json
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path
from typing import Any

import structlog
from opentelemetry.context import Context
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, SpanLimits, TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    ConsoleSpanExporter,
    SimpleSpanProcessor,
    SpanExporter,
    SpanExportResult,
)
from opentelemetry.sdk.trace.id_generator import IdGenerator, RandomIdGenerator
from opentelemetry.sdk.trace.sampling import TraceIdRatioBased
from opentelemetry.trace import (
    NonRecordingSpan,
    Span,
    SpanContext,
    SpanKind,
    Status,
    StatusCode,
    TraceFlags,
    set_span_in_context,
)

log = structlog.get_logger(__name__)

# Everything a span may say. Adding to this is a decision about what leaves the platform.
ALLOWED = frozenset(
    {
        "gen_ai.operation.name",
        "gen_ai.provider.name",
        "gen_ai.request.model",
        "gen_ai.response.model",
        "gen_ai.usage.input_tokens",
        "gen_ai.usage.output_tokens",
        "gen_ai.usage.cache_read.input_tokens",
        "gen_ai.usage.cache_creation.input_tokens",
        "gen_ai.agent.id",
        "gen_ai.agent.version",
        "gen_ai.conversation.id",
        "gen_ai.tool.name",
        "error.type",
        "http.request.method",
        "http.route",
        "http.response.status_code",
        "agent_studio.org_id",
        "agent_studio.request_id",
        "agent_studio.runtime",
        "agent_studio.run.id",
        "agent_studio.run.parent_id",
        "agent_studio.run.trigger",
        "agent_studio.run.status",
        "agent_studio.run.dry_run",
        "agent_studio.run.takeovers",
        "agent_studio.run.cost_usd",
        "agent_studio.model.replayed",
        "agent_studio.tool.risk",
        "agent_studio.tool.idempotency_key",
        "agent_studio.wait.kind",
        "agent_studio.wait.decision",
    }
)
MAX_TEXT = 200


def _digest(run_id: str) -> bytes:
    return hashlib.sha256(f"agent-studio run {run_id}".encode()).digest()


def trace_id_of(run_id: str) -> str:
    """The run's trace id, 32 hex digits. Not the run's id itself: sampling reads a trace id's
    digits as evenly spread, which a UUID's are not."""
    return _digest(run_id)[:16].hex()


def _root_id(run_id: str) -> int:
    return int.from_bytes(_digest(run_id)[16:24], "big") or 1


# The ids the next span takes, when it is a run's own.
_next_ids: ContextVar[tuple[int, int] | None] = ContextVar("otel_next_ids", default=None)
# The span the work here belongs to. Ours, not OpenTelemetry's "current span", which other
# libraries read and would hang their own spans on.
_current: ContextVar[Span | None] = ContextVar("otel_current", default=None)


class _Ids(IdGenerator):
    def __init__(self) -> None:
        self._random = RandomIdGenerator()

    def generate_trace_id(self) -> int:
        ids = _next_ids.get()
        return ids[0] if ids else self._random.generate_trace_id()

    def generate_span_id(self) -> int:
        ids = _next_ids.get()
        return ids[1] if ids else self._random.generate_span_id()


class FileExporter(SpanExporter):
    """One JSON object to a line, for looking at traces on one's own machine."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._path = path

    def export(self, spans: Any) -> SpanExportResult:
        try:
            with self._path.open("a", encoding="utf-8") as f:
                f.writelines(json.dumps(plain(s)) + "\n" for s in spans)
        except OSError:
            return SpanExportResult.FAILURE
        return SpanExportResult.SUCCESS


def plain(s: ReadableSpan) -> dict[str, Any]:
    ctx = s.get_span_context()
    return {
        "trace": f"{ctx.trace_id:032x}" if ctx else None,
        "span": f"{ctx.span_id:016x}" if ctx else None,
        "parent": f"{s.parent.span_id:016x}" if s.parent else None,
        "name": s.name,
        "start": s.start_time,
        "ms": round(((s.end_time or 0) - (s.start_time or 0)) / 1e6, 3),
        "status": s.status.status_code.name,
        "attributes": dict(s.attributes or {}),
    }


class Tracer:
    def __init__(self, exporter: SpanExporter, *, env: str = "local", ratio: float = 1.0, batch: bool = True) -> None:
        self.provider = TracerProvider(
            # Not Resource.create(): it would add whatever OTEL_RESOURCE_ATTRIBUTES and the machine say.
            resource=Resource({"service.name": "agent-studio-api", "deployment.environment.name": env}),
            sampler=TraceIdRatioBased(ratio),
            id_generator=_Ids(),
            span_limits=SpanLimits(max_events=0, max_links=0),
            shutdown_on_exit=False,
        )
        self.provider.add_span_processor(BatchSpanProcessor(exporter) if batch else SimpleSpanProcessor(exporter))
        self.tracer = self.provider.get_tracer("agent_studio")

    def shutdown(self) -> None:
        self.provider.shutdown()


_tracer: Tracer | None = None


def build(settings: Any) -> Tracer | None:
    """The tracer the settings ask for; None when tracing is off."""
    kind = settings.otel_exporter
    exporter: SpanExporter
    if kind == "none":
        return None
    if kind == "console":
        exporter = ConsoleSpanExporter(formatter=lambda s: json.dumps(plain(s)) + "\n")
    elif kind == "file":
        exporter = FileExporter(settings.storage_root / settings.otel_file)
    else:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        exporter = OTLPSpanExporter(endpoint=settings.otel_endpoint, headers=settings.otel_header_map, timeout=10)
    return Tracer(exporter, env=settings.env, ratio=settings.otel_sample_ratio)


def install(tracer: Tracer | None) -> Tracer | None:
    """Makes `tracer` the one this process uses, and gives the one it replaces."""
    global _tracer
    was, _tracer = _tracer, tracer
    return was


def enabled() -> bool:
    return _tracer is not None


def clean(attributes: dict[str, Any]) -> dict[str, str | int | float | bool]:
    """Only what ALLOWED names, and only short plain values."""
    out: dict[str, str | int | float | bool] = {}
    for k, v in attributes.items():
        if v is None:
            continue
        if k not in ALLOWED:
            log.warning("otel.attribute_dropped", name=k)
            continue
        out[k] = v if isinstance(v, (bool, int, float)) else str(v)[:MAX_TEXT]
    return out


class Mark:
    """What the work inside a span may add to it. Safe to use when tracing is off."""

    def __init__(self, span: Span | None = None) -> None:
        self._span = span

    def set(self, attributes: dict[str, Any]) -> None:
        if self._span is not None:
            for k, v in clean(attributes).items():
                self._span.set_attribute(k, v)

    def failed(self, kind: str) -> None:
        if self._span is not None:
            self.set({"error.type": kind})
            self._span.set_status(Status(StatusCode.ERROR))


_OFF = Mark()


def _ns(t: datetime) -> int:
    return int(t.timestamp() * 1_000_000) * 1000


def _run_context(run_id: str) -> Context:
    """The run's own span as a parent. It is sent when the run ends, so until then a viewer shows
    the stretches without it."""
    ctx = SpanContext(int(trace_id_of(run_id), 16), _root_id(run_id), is_remote=True, trace_flags=TraceFlags(1))
    return set_span_in_context(NonRecordingSpan(ctx), Context())


@contextmanager
def _doing(span: Span) -> Iterator[Mark]:
    """The span is current for the work inside, and ends with it. The work's own error is
    noted by its type and goes on as it was."""
    token = _current.set(span)
    mark = Mark(span)
    try:
        yield mark
    except BaseException as e:
        mark.failed(type(e).__name__)
        raise
    finally:
        _current.reset(token)
        span.end()


@contextmanager
def span(name: str, attributes: dict[str, Any], *, client: bool = False) -> Iterator[Mark]:
    """A piece of work, under whatever span it is done in."""
    tracer = _tracer
    if tracer is None:
        yield _OFF
        return
    above = _current.get()
    made = tracer.tracer.start_span(
        name[:MAX_TEXT],
        context=set_span_in_context(above, Context()) if above is not None else Context(),
        kind=SpanKind.CLIENT if client else SpanKind.INTERNAL,
        attributes=clean(attributes),
    )
    with _doing(made) as mark:
        yield mark


# The run being worked on here.
_working: ContextVar[tuple[str, Mark] | None] = ContextVar("otel_working", default=None)


@contextmanager
def work_on(run_id: str) -> Iterator[Mark]:
    """One stretch of work on a run. Within one on the same run (a resume that carries out what was
    approved, then goes on), it is the same stretch."""
    tracer = _tracer
    already = _working.get()
    if tracer is None or (already is not None and already[0] == run_id):
        yield already[1] if tracer is not None and already is not None else _OFF
        return
    made = tracer.tracer.start_span(
        "invoke_agent",
        context=_run_context(run_id),
        attributes=clean({"gen_ai.operation.name": "invoke_agent", "agent_studio.run.id": run_id}),
    )
    with _doing(made) as mark:
        token = _working.set((run_id, mark))
        try:
            yield mark
        finally:
            _working.reset(token)


def working_on_a_run[**P, R](work: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
    """For work on one run (deps, run_id, ...): traced as a stretch of it, and every line it logs
    says which run it is about."""

    @functools.wraps(work)
    async def traced(*args: P.args, **kwargs: P.kwargs) -> R:
        run_id = str(args[1])
        with work_on(run_id), structlog.contextvars.bound_contextvars(run_id=run_id):
            return await work(*args, **kwargs)

    return traced


@contextmanager
def request(method: str, request_id: str) -> Iterator[Mark]:
    """One API request, in a trace of its own."""
    tracer = _tracer
    if tracer is None:
        yield _OFF
        return
    made = tracer.tracer.start_span(
        method,
        context=Context(),
        kind=SpanKind.SERVER,
        attributes=clean({"http.request.method": method, "agent_studio.request_id": request_id}),
    )
    with _doing(made) as mark:
        yield mark


def name(mark: Mark, text: str) -> None:
    if mark._span is not None:
        mark._span.update_name(text[:MAX_TEXT])


def ended(run: dict[str, Any], waits: list[dict[str, Any]]) -> None:
    """The run's own span, and one for each time it waited for a person, sent once it has ended.
    `run`: id, org_id, agent_id, version, runtime, chat_id, parent_run_id, trigger, status,
    dry_run, recovery_attempts, cost_usd, started_at, ended_at. `waits`: kind, tool, status,
    created_at, decided_at."""
    tracer = _tracer
    if tracer is None:
        return
    try:
        for w in waits:
            s = tracer.tracer.start_span(
                "wait_for_person",
                context=_run_context(run["id"]),
                start_time=_ns(w["created_at"]),
                attributes=clean(
                    {
                        "gen_ai.tool.name": w["tool"],
                        "agent_studio.wait.kind": w["kind"],
                        "agent_studio.wait.decision": w["status"],
                    }
                ),
            )
            s.end(_ns(w["decided_at"]))
        token = _next_ids.set((int(trace_id_of(run["id"]), 16), _root_id(run["id"])))
        try:
            s = tracer.tracer.start_span(
                "run",
                context=Context(),
                start_time=_ns(run["started_at"]),
                attributes=clean(
                    {
                        "agent_studio.run.id": run["id"],
                        "agent_studio.org_id": run["org_id"],
                        "gen_ai.agent.id": run["agent_id"],
                        "gen_ai.agent.version": run["version"],
                        "gen_ai.conversation.id": run["chat_id"],
                        "agent_studio.runtime": run["runtime"],
                        "agent_studio.run.parent_id": run["parent_run_id"],
                        "agent_studio.run.trigger": run["trigger"],
                        "agent_studio.run.status": run["status"],
                        "agent_studio.run.dry_run": run["dry_run"],
                        "agent_studio.run.takeovers": run["recovery_attempts"],
                        "agent_studio.run.cost_usd": float(run["cost_usd"] or 0),
                    }
                ),
            )
        finally:
            _next_ids.reset(token)
        if run["status"] == "failed":
            s.set_status(Status(StatusCode.ERROR))
        s.end(_ns(run["ended_at"]))
    except Exception as e:  # noqa: BLE001 - a trace never fails the run it describes
        log.warning("otel.run_not_traced", run_id=run.get("id"), error=type(e).__name__)
