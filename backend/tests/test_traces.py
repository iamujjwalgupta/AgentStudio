# ruff: noqa: F811 - pytest fixtures imported from other test modules
"""Traces (app/observability/otel.py): one for each run, the same on either runtime, across a
pause and another process; nothing of what was said or done in it; and nothing at all, nor any
harm to a run, when tracing is off or broken."""

import asyncio
import json
import subprocess
import sys
from typing import Any

import httpx
import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import ValidationError

from app.engine.orchestrator import resume_after_approvals
from app.engine.recovery import recover_once
from app.observability import otel
from tests.conftest import PASSWORD, make_settings, needs_db
from tests.test_engine_action_log import (  # noqa: F401 - fixtures
    MARK,
    NOTE,
    WRITER,
    Crash,
    Model,
    crash_at,
    ledger,
    ws,
)
from tests.test_figures import call, say
from tests.test_held_actions import PURPOSE, no_waiting, scratch  # noqa: F401 - fixtures
from tests.test_recovery import stale

RUNTIMES = ("classic", "adk")
RUN = "0b9f7f0e-6d8e-4a53-9f7b-0f3a4c1f2a11"


@pytest.fixture
def spans():
    """What was sent, as plain values; tracing is on for the test."""
    sent = InMemorySpanExporter()
    was = otel.install(otel.Tracer(sent, batch=False))

    def read() -> list[dict[str, Any]]:
        return [otel.plain(s) for s in sent.get_finished_spans()]

    yield read
    otel.install(was)


def tree(spans: list[dict], run_id: str) -> list[str]:
    """The run's spans as indented names, in the order they began."""
    mine = sorted((s for s in spans if s["trace"] == otel.trace_id_of(run_id)), key=lambda s: s["start"])
    out: list[str] = []

    def under(parent: str | None, depth: int) -> None:
        for s in mine:
            if s["parent"] == parent:
                out.append("  " * depth + s["name"])
                under(s["span"], depth + 1)

    under(None, 0)
    assert len(out) == len(mine), "every span hangs under the run's own"
    return out


def of(spans: list[dict], name: str) -> dict[str, Any]:
    return next(s for s in spans if s["name"] == name)["attributes"]


# ── a run's trace ────────────────────────────────────────────────────────────────


@needs_db
@pytest.mark.parametrize("runtime", RUNTIMES)
async def test_a_run_is_one_trace_and_the_same_on_either_runtime(ws, spans, runtime):
    model = Model(call(("write_file", NOTE)), say("Wrote the note."), say("Wrote the note."))
    run_id = await ws["start"]({**WRITER, "runtime": runtime}, model, adk_runtime_enabled=True)
    assert (await ws["row"](run_id))["status"] == "completed"
    got = tree(spans(), run_id)
    chat = got[2]
    assert chat.startswith("    chat gemini")
    assert got == ["run", "  invoke_agent", chat, "    execute_tool write_file", *[chat] * (len(model.sent) - 1)]

    run = of(spans(), "run")
    assert (run["agent_studio.runtime"], run["agent_studio.run.status"]) == (runtime, "completed")
    assert (run["agent_studio.org_id"], run["agent_studio.run.id"]) == (ws["ann"]["org"], run_id)
    tool = of(spans(), "execute_tool write_file")
    [(_, _, key, _)] = await ws["log"](run_id)
    assert tool["agent_studio.tool.idempotency_key"] == key
    asked = of(spans(), chat.strip())
    assert (asked["gen_ai.provider.name"], asked["agent_studio.model.replayed"]) == ("gemini", False)


@needs_db
@pytest.mark.parametrize("runtime", RUNTIMES)
async def test_a_wait_for_a_person_is_in_the_same_trace(ws, ledger, scratch, spans, runtime):
    spec = {**ledger, "runtime": runtime}
    model = Model(call(("sql_execute", {"sql": MARK, "purpose": PURPOSE})), say("Marked."), say("Marked."))
    run_id = await ws["start"](spec, model, adk_runtime_enabled=True)
    assert (await ws["row"](run_id))["status"] == "awaiting_approval"
    assert "run" not in [s["name"] for s in spans()], "it has not ended"
    await ws["decide"](run_id)
    await resume_after_approvals(ws["deps"](model, adk_runtime_enabled=True), run_id, ws["user"])
    assert (await ws["row"](run_id))["status"] == "completed"

    got = tree(spans(), run_id)
    assert got[0] == "run" and got.count("  invoke_agent") == 2 and got.count("  wait_for_person") == 1
    assert got.count("    execute_tool sql_execute") == 1, "carried out once, in the work that resumed it"
    waited = of(spans(), "wait_for_person")
    assert (waited["agent_studio.wait.decision"], waited["agent_studio.wait.kind"]) == ("approved", "action")


@needs_db
@pytest.mark.parametrize("runtime", RUNTIMES)
async def test_nothing_that_was_said_or_done_is_in_a_trace(ws, spans, runtime):
    secret = "Zanzibar-7731"
    spec = {**WRITER, "runtime": runtime, "purpose": secret}
    note = {**NOTE, "content": f"{NOTE['content']} {secret}"}
    model = Model(
        call(("write_file", note)),
        call(("write_file", {"filename": secret})),  # fails, and its error quotes nothing here either
        say(f"The answer is {secret}."),
        say(f"The answer is {secret}."),
    )
    run_id = await ws["start"](spec, model, adk_runtime_enabled=True)
    [(steps,)] = await ws["seed"].sql(
        "select json_agg(s)::text from run_steps s where run_id = cast(:r as uuid)", r=run_id
    )
    assert secret in steps, "the platform's own record has it"
    sent = spans()
    assert len(sent) >= 5
    everything = json.dumps(sent)
    assert secret not in everything and ws["ann"]["email"] not in everything and WRITER["name"] not in everything
    assert {k for s in sent for k in s["attributes"]} <= otel.ALLOWED


@needs_db
@pytest.mark.parametrize("runtime", RUNTIMES)
async def test_a_run_recovery_took_over_stays_one_trace(ws, spans, runtime):
    model = Model(call(("write_file", NOTE)), say("Wrote the note."), say("Wrote the note."))
    spec = {**WRITER, "runtime": runtime}
    with pytest.raises(Crash) as crash:  # the worker dies after doing the action, before saying so
        await ws["start"](spec, model, adk_runtime_enabled=True, fault=crash_at("after_execute"))
    run_id = str(crash.value)
    assert "run" not in [s["name"] for s in spans()], "it has not ended"
    await stale(ws, run_id)
    assert (await recover_once(ws["deps"](model, adk_runtime_enabled=True)))["runs"] == {run_id: "resumed"}
    assert (await ws["row"](run_id))["status"] == "completed"

    got = tree(spans(), run_id)
    assert got[0] == "run" and got.count("run") == 1
    assert got.count("  invoke_agent") == 2, "the work before, and the work after"
    assert of(spans(), "run")["agent_studio.run.takeovers"] == 1


@needs_db
@pytest.mark.parametrize("runtime", RUNTIMES)
async def test_no_credential_is_in_a_trace(ws, ledger, scratch, spans, runtime):
    """A run that uses a model key and a database's password, through an approval, and is asked by its API."""
    from sqlalchemy.engine import make_url

    from tests.conftest import TEST_DATABASE_URL

    model = Model(call(("sql_execute", {"sql": MARK, "purpose": PURPOSE})), say("Marked."), say("Marked."))
    run_id = await ws["start"]({**ledger, "runtime": runtime}, model, adk_runtime_enabled=True)
    await ws["decide"](run_id)
    await resume_after_approvals(ws["deps"](model, adk_runtime_enabled=True), run_id, ws["user"])
    assert (await ws["row"](run_id))["status"] == "completed"
    key = model.sent[0] if isinstance(model.sent[0], str) else json.dumps(model.sent[0], default=str)
    assert key, "the model was really asked"
    everything = json.dumps(spans())
    password = make_url(TEST_DATABASE_URL).password  # type: ignore[arg-type]
    for secret in (password, "postgresql://", MARK, PURPOSE, make_settings().auth_secret.get_secret_value()):
        assert secret and secret not in everything
    assert '"gk"' not in everything, "the workspace's Gemini key"


@needs_db
async def test_a_failed_run_says_so_without_the_reason(ws, spans):
    run_id = await ws["start"](WRITER, Model(httpx.Response(400, json={"error": {"message": "the reason"}})))
    assert (await ws["row"](run_id))["status"] == "failed"
    sent = {s["name"]: s for s in spans()}
    assert sent["run"]["status"] == "ERROR"
    [chat] = [s for n, s in sent.items() if n.startswith("chat ")]
    assert (chat["status"], chat["attributes"]["error.type"]) == ("ERROR", "ModelCallError")
    assert "the reason" not in json.dumps(spans())


@needs_db
@pytest.mark.parametrize("runtime", RUNTIMES)
async def test_a_broken_exporter_never_harms_a_run(ws, runtime):
    class Broken(SpanExporter):
        def export(self, spans: Any) -> Any:
            raise RuntimeError("the collector is on fire")

    was = otel.install(otel.Tracer(Broken(), batch=False))
    try:
        model = Model(call(("write_file", NOTE)), say("Wrote the note."), say("Wrote the note."))
        run_id = await ws["start"]({**WRITER, "runtime": runtime}, model, adk_runtime_enabled=True)
    finally:
        otel.install(was)
    assert (await ws["row"](run_id))["status"] == "completed"


# ── the parts ────────────────────────────────────────────────────────────────────


def test_only_what_is_allowed_is_kept():
    kept = otel.clean(
        {"gen_ai.tool.name": "x" * 500, "prompt": "words", "http.route": None, "http.request.method": "GET"}
    )
    assert kept == {"gen_ai.tool.name": "x" * otel.MAX_TEXT, "http.request.method": "GET"}


def test_a_runs_trace_is_the_same_in_every_process():
    code = f"from app.observability import otel; print(otel.trace_id_of({RUN!r}))"
    other = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert other.stdout.strip() == otel.trace_id_of(RUN)
    assert len(otel.trace_id_of(RUN)) == 32 and RUN.replace("-", "") not in otel.trace_id_of(RUN)


async def test_the_work_of_runs_side_by_side_is_not_mixed_up(spans):
    async def work(run_id: str) -> None:
        with otel.work_on(run_id):
            await asyncio.sleep(0)
            with otel.span("chat m", {}):
                await asyncio.sleep(0)
            with otel.work_on(run_id):  # a resume, then the loop: one stretch
                await asyncio.sleep(0)

    runs = [f"run-{n}" for n in range(5)]
    await asyncio.gather(*(work(r) for r in runs))
    for r in runs:
        mine = [s for s in spans() if s["trace"] == otel.trace_id_of(r)]
        assert [s["name"] for s in mine] == ["chat m", "invoke_agent"] and mine[0]["parent"] == mine[1]["span"]


def test_a_share_of_runs_is_traced_whole_or_not_at_all():
    sent = InMemorySpanExporter()
    was = otel.install(otel.Tracer(sent, ratio=0.3, batch=False))
    try:
        for n in range(1000):
            with otel.work_on(f"run {n}"), otel.span("chat m", {}):
                pass
    finally:
        otel.install(was)
    names: dict[str, set[str]] = {}
    for s in map(otel.plain, sent.get_finished_spans()):
        names.setdefault(s["trace"], set()).add(s["name"])
    assert all(n == {"chat m", "invoke_agent"} for n in names.values())
    assert 230 < len(names) < 370


def test_off_nothing_is_made():
    assert otel.build(make_settings()) is None
    was = otel.install(None)
    try:
        with otel.work_on(RUN) as mark, otel.span("chat m", {"anything": 1}) as inner:
            mark.set({"gen_ai.tool.name": "x"})
            inner.failed("x")
        assert not otel.enabled()
    finally:
        otel.install(was)


def test_the_settings():
    with pytest.raises(ValidationError, match="OTEL_ENDPOINT"):
        make_settings(otel_exporter="otlp")
    with pytest.raises(ValidationError):
        make_settings(otel_exporter="somewhere")
    s = make_settings(
        otel_exporter="otlp", otel_endpoint="https://collector.example/v1/traces", otel_headers="X-Key=a=b, other=c"
    )
    assert s.otel_header_map == {"x-key": "a=b", "other": "c"}
    assert "a=b" not in repr(s), "what opens the collector is a secret"
    made = otel.build(s)
    assert made is not None
    made.shutdown()


def test_written_to_a_file(tmp_path):
    made = otel.build(make_settings(otel_exporter="file", storage_dir=str(tmp_path)))
    was = otel.install(made)
    with otel.work_on(RUN):
        pass
    otel.install(was)
    assert made is not None
    made.shutdown()
    [line] = (tmp_path / "traces" / "spans.jsonl").read_text(encoding="utf-8").splitlines()
    assert json.loads(line)["trace"] == otel.trace_id_of(RUN)


# ── requests, and the run's page ─────────────────────────────────────────────────


@needs_db
async def test_a_request_is_traced_by_its_route_never_its_address(api, seed, spans):
    ann, bob = await seed.person("Ann"), await seed.person("Bob")
    await seed.join(bob["id"], ann["org"], "builder")
    agent = await seed.agent(ann["org"], "Close")
    run_id = await seed.run(ann["org"], agent)
    async with api() as client:
        # Starting the app put its own (off) tracer in place.
        mine = InMemorySpanExporter()
        was = otel.install(otel.Tracer(mine, batch=False))
        try:
            await client.post("/api/auth/login", json={"email": ann["email"], "password": PASSWORD})
            r = await client.get(f"/api/runs/{run_id}?secret=words", headers={"x-request-id": "req-1"})
            assert r.json()["traceId"] == otel.trace_id_of(run_id)
            client.cookies.clear()
            await client.post("/api/auth/login", json={"email": bob["email"], "password": PASSWORD})
            await client.post("/api/workspace", json={"orgId": ann["org"]})
            r = await client.get(f"/api/runs/{run_id}")
            assert r.status_code == 200 and "traceId" not in r.json(), "for the owner and admins"
        finally:
            otel.install(was)
        assert "traceId" not in (await client.get(f"/api/runs/{run_id}")).json(), "nothing to look up when off"
    sent = [otel.plain(s) for s in mine.get_finished_spans()]
    one = next(s for s in sent if s["attributes"].get("agent_studio.request_id") == "req-1")
    assert one["name"] == "GET /api/runs/{run_id}"
    assert one["attributes"]["http.response.status_code"] == 200
    assert run_id not in json.dumps(sent) and "secret" not in json.dumps(sent)


async def test_the_web_frameworks_own_spans_are_off(client_for, monkeypatch):
    """FastAPI traces whole addresses into the process's tracer when there is one, and Langfuse makes one."""
    sent = InMemorySpanExporter()
    everyones = TracerProvider()
    everyones.add_span_processor(SimpleSpanProcessor(sent))
    monkeypatch.setattr(trace, "get_tracer_provider", lambda: everyones)
    async with client_for() as client:
        await client.get("/api/auth/sso/callback?code=one-time-code&state=s")
    assert [s.name for s in sent.get_finished_spans()] == []
