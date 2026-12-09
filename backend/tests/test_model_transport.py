"""Model record/replay below model_step (ADR-004, Phase 0 Spike 3): offline, no keys."""

import json

import pytest

from app.llm import transport
from app.llm.access import Access
from app.llm.calls import ModelCallError, StepOut, Usage
from app.llm.step import model_step

ACCESS = Access(engine="gemini", api_key="unused", model="gemini-2.5-flash", source="environment")
TOOLS = [{"name": "sql_query", "description": "", "input_schema": {}}]
MESSAGES = [{"role": "user", "content": "Begin with account 4100."}]


def reply(text: str) -> StepOut:
    return StepOut(content=[{"type": "text", "text": text}], usage=Usage(input=10, output=3), model=None)


@pytest.fixture
def cassettes(tmp_path, monkeypatch):
    monkeypatch.setenv("MODEL_CASSETTES", str(tmp_path))
    monkeypatch.delenv("ENV", raising=False)
    transport.bind_run("run-1")
    yield tmp_path
    transport.bind_run(None)


async def test_live_mode_is_the_call_itself(monkeypatch):
    monkeypatch.delenv("MODEL_MODE", raising=False)
    calls = []

    async def live():
        calls.append(1)
        return reply("hi")

    out = await transport.through(ACCESS, "sys", MESSAGES, TOOLS, live)
    assert out.content[0]["text"] == "hi" and calls == [1]


async def test_record_then_replay_serves_the_same_replies_without_the_provider(cassettes, monkeypatch):
    monkeypatch.setenv("MODEL_MODE", "record")
    answers = iter([reply("one"), reply("two")])

    async def live():
        return next(answers)

    await transport.through(ACCESS, "sys", MESSAGES, TOOLS, live)
    await transport.through(ACCESS, "sys", [*MESSAGES, {"role": "assistant", "content": "x"}], TOOLS, live)
    cassette = json.loads((cassettes / "run-1.json").read_text(encoding="utf-8"))
    assert [c["n"] for c in cassette["calls"]] == [1, 2]
    # The request is kept only as a digest and a redacted summary: no message text.
    assert "4100" not in json.dumps(cassette["calls"][0]["request"])
    assert cassette["calls"][0]["request"]["digest"].startswith("sha256:")

    (cassettes / "run-1.json").rename(cassettes / "next.json")
    monkeypatch.setenv("MODEL_MODE", "replay")

    async def never():
        raise AssertionError("replay called the provider")

    transport.bind_run("run-2")
    a = await transport.through(ACCESS, "sys", MESSAGES, TOOLS, never)
    b = await transport.through(ACCESS, "sys", [*MESSAGES, {"role": "assistant", "content": "x"}], TOOLS, never)
    assert [a.content[0]["text"], b.content[0]["text"]] == ["one", "two"]
    assert a.usage.input == 10  # usage replays as recorded, so metering is the same
    assert (cassettes / "run-2.json").exists() and not (cassettes / "next.json").exists()
    with pytest.raises(transport.CassetteError, match="exhausted"):
        await transport.through(ACCESS, "sys", MESSAGES, TOOLS, never)


async def test_replay_refuses_a_drifted_request(cassettes, monkeypatch):
    monkeypatch.setenv("MODEL_MODE", "record")

    async def live():
        return reply("one")

    await transport.through(ACCESS, "sys", MESSAGES, TOOLS, live)
    monkeypatch.setenv("MODEL_MODE", "replay")
    other_tools = [*TOOLS, {"name": "sql_execute", "description": "", "input_schema": {}}]
    with pytest.raises(transport.CassetteError, match="drift at call 1: tools"):
        await transport.through(ACCESS, "sys", MESSAGES, other_tools, live)


def _turn(call_id: str | None, signature: str, doc: str) -> list[dict]:
    fc = {"name": "write_file", "args": {}, **({"id": call_id} if call_id else {})}
    return [
        *MESSAGES,
        {"role": "assistant", "content": [], "gemini": [{"functionCall": fc, "thoughtSignature": signature}]},
        {"role": "user", "content": f'{{"downloadUrl": "/api/documents/{doc}"}}'},
    ]


def test_the_canonical_digest_ignores_what_differs_between_runs_and_runtimes():
    # Classic sends Gemini's call id and a standard-base64 signature; ADK neither the id nor
    # that alphabet. A file the run wrote has a new id each run. None of it changes the request.
    classic = _turn("call_1271", "ab+/cd==", "02f5ac75-f613-4720-ad11-2915b0c90414")
    adk = _turn(None, "ab-_cd==", "9c7bdd1e-f5b9-48c8-b470-cd31fa378a72")
    assert transport.digest(ACCESS, "sys", classic, TOOLS) != transport.digest(ACCESS, "sys", adk, TOOLS)
    assert transport.canonical(ACCESS, "sys", classic, TOOLS) == transport.canonical(ACCESS, "sys", adk, TOOLS)
    changed = _turn(None, "ab-_cd==", "not-the-same-document")
    assert transport.canonical(ACCESS, "sys", changed, TOOLS) != transport.canonical(ACCESS, "sys", adk, TOOLS)


async def test_strict_replay_refuses_a_request_that_means_something_else(cassettes, monkeypatch):
    monkeypatch.setenv("MODEL_MODE", "record")

    async def live():
        return reply("one")

    await transport.through(ACCESS, "sys", MESSAGES, TOOLS, live)
    monkeypatch.setenv("MODEL_MODE", "replay")
    monkeypatch.setenv("MODEL_REPLAY_STRICT", "1")
    other = [{"role": "user", "content": "Begin with account 4200."}]
    with pytest.raises(transport.CassetteError, match="drift at call 1: canonical digest differs"):
        await transport.through(ACCESS, "sys", other, TOOLS, live)


async def test_replay_keeps_a_tool_input_and_its_gemini_args_one_object(cassettes, monkeypatch):
    # present_result fills in its figures in place; live, that changes the Gemini part too.
    monkeypatch.setenv("MODEL_MODE", "record")
    args = {"kpis": [{"sql": "select 1"}]}
    live_out = StepOut(
        content=[{"type": "tool_use", "id": "gm_1", "name": "present_result", "input": args}],
        usage=Usage(input=10, output=3),
        gemini=[{"functionCall": {"name": "present_result", "args": args}, "thoughtSignature": "c2ln"}],
    )

    async def live():
        return live_out

    await transport.through(ACCESS, "sys", MESSAGES, TOOLS, live)
    monkeypatch.setenv("MODEL_MODE", "replay")
    out = await transport.through(ACCESS, "sys", MESSAGES, TOOLS, live)
    out.content[0]["input"]["kpis"][0]["value"] = 1
    assert out.gemini[0]["functionCall"]["args"]["kpis"][0]["value"] == 1


async def test_a_recorded_provider_error_is_raised_again_on_replay(cassettes, monkeypatch):
    monkeypatch.setenv("MODEL_MODE", "record")

    async def failing():
        raise ModelCallError("quota exceeded", status=429)

    with pytest.raises(ModelCallError):
        await transport.through(ACCESS, "sys", MESSAGES, TOOLS, failing)
    monkeypatch.setenv("MODEL_MODE", "replay")
    with pytest.raises(ModelCallError, match="quota exceeded"):
        await transport.through(ACCESS, "sys", MESSAGES, TOOLS, failing)


async def test_replay_continues_across_processes_from_the_cursor(cassettes, monkeypatch):
    monkeypatch.setenv("MODEL_MODE", "record")
    answers = iter([reply("one"), reply("two")])

    async def live():
        return next(answers)

    await transport.through(ACCESS, "sys", MESSAGES, TOOLS, live)
    await transport.through(ACCESS, "sys", MESSAGES, TOOLS, live)
    monkeypatch.setenv("MODEL_MODE", "replay")
    first = await transport.through(ACCESS, "sys", MESSAGES, TOOLS, live)
    # A new process knows only the files: the cursor says where the run got to.
    assert json.loads((cassettes / "run-1.cursor").read_text(encoding="utf-8")) == {"served": 1}
    second = await transport.through(ACCESS, "sys", MESSAGES, TOOLS, live)
    assert [first.content[0]["text"], second.content[0]["text"]] == ["one", "two"]


async def test_model_step_goes_through_the_seam(cassettes, monkeypatch):
    monkeypatch.setenv("MODEL_MODE", "record")

    async def live():
        return reply("recorded")

    await transport.through(ACCESS, "sys", MESSAGES, TOOLS, live)
    monkeypatch.setenv("MODEL_MODE", "replay")
    out = await model_step(None, ACCESS, "sys", MESSAGES, 4000, TOOLS)  # type: ignore[arg-type] - no client: never used
    assert out.content[0]["text"] == "recorded"


def test_production_refuses_any_mode_but_live(monkeypatch):
    monkeypatch.setenv("ENV", "production")
    monkeypatch.setenv("MODEL_MODE", "replay")
    with pytest.raises(RuntimeError, match="refused in production"):
        transport.mode()
