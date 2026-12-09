"""Phase 0, Spike 1: the ADK adapter's translations, offline (no model calls).

Runs only in the spike environment (google-adk is not in the app's own; see
app/adk/README.md):

    ../../.venv-adk/Scripts/python.exe -m pytest tests/test_adk_spike.py

G2 asks that tool calls, parallel tool calls and usage cross PlatformLlm intact. The live
Agent A runs made no parallel calls, so they are checked here with a scripted reply.
"""

import json
from contextlib import asynccontextmanager
from typing import Any

import pytest

pytest.importorskip("google.adk")

from google.adk.events import Event  # noqa: E402
from google.adk.models.llm_request import LlmRequest  # noqa: E402
from google.genai import types  # noqa: E402

from app.adk import llm as adk_llm  # noqa: E402
from app.adk.llm import PlatformLlm, to_messages, with_notes  # noqa: E402
from app.adk.project import rows  # noqa: E402
from app.adk.state import AdkRun  # noqa: E402
from app.engine.context import ToolContext  # noqa: E402
from app.engine.orchestrator import safe_trim_tool_output  # noqa: E402
from app.llm.access import Access  # noqa: E402
from app.llm.calls import StepOut, Usage  # noqa: E402

SIG = "Q2lRQUJjMkE="  # a thought signature, base64 as Gemini's REST API writes it


class _Deps:
    http = None
    secret = "s"

    @asynccontextmanager
    async def session(self) -> Any:
        yield None


def _run(**kw: Any) -> AdkRun:
    deps: Any = _Deps()
    return AdkRun(
        deps=deps,
        run_id="r",
        org_id="o",
        agent_id="a",
        started_by=None,
        spec={"steps": ["one"], "tools": [{"id": "write_file"}]},
        engine="gemini",
        access=Access(engine="gemini", api_key="k", model="gemini-2.5-flash", source="environment"),
        ctx=ToolContext(deps=deps, org_id="o", user_id="u", connections={}, skills=[]),
        system="THE PLATFORM PROMPT",
        **kw,
    )


def _request(contents: list[types.Content]) -> LlmRequest:
    decl = types.FunctionDeclaration(name="query_files", description="d", parameters_json_schema={"type": "object"})
    return LlmRequest(
        contents=contents,
        config=types.GenerateContentConfig(
            system_instruction='THE PLATFORM PROMPT\n\nYou are an agent. Your internal name is "agent".',
            tools=[types.Tool(function_declarations=[decl])],
        ),
    )


@pytest.fixture
def scripted(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """model_step answers with two tool calls in one reply; what it was asked is kept."""
    asked: list[dict[str, Any]] = []

    async def no_limit(*_a: Any, **_k: Any) -> None:
        return None

    async def step(_http: Any, _a: Any, system: str, messages: Any, _max: int, tools: Any) -> StepOut:
        asked.append({"system": system, "messages": messages, "tools": tools})
        return StepOut(
            content=[
                {"type": "text", "text": "Checking both files."},
                {"type": "tool_use", "id": "gm_1", "name": "query_files", "input": {"sql": "select 1"}},
                {"type": "tool_use", "id": "gm_2", "name": "query_files", "input": {"sql": "select 2"}},
            ],
            usage=Usage(input=100, output=20, cache_read=50),
            gemini=[
                {"text": "Checking both files."},
                {"functionCall": {"name": "query_files", "args": {"sql": "select 1"}}, "thoughtSignature": SIG},
                {"functionCall": {"name": "query_files", "args": {"sql": "select 2"}}},
            ],
        )

    monkeypatch.setattr(adk_llm, "assert_within_limits", no_limit)
    monkeypatch.setattr(adk_llm, "record_usage", no_limit)
    monkeypatch.setattr(adk_llm, "model_step", step)
    return asked


async def _reply(llm: PlatformLlm, req: LlmRequest) -> Any:
    return [r async for r in llm.generate_content_async(req)][0]


async def test_parallel_calls_keep_their_ids_signature_and_usage(scripted: list[dict[str, Any]]) -> None:
    run = _run(max_steps=14)
    res = await _reply(PlatformLlm.for_run(run), _request([types.Content(role="user", parts=[types.Part(text="Go")])]))

    calls = [p.function_call for p in res.content.parts if p.function_call]
    assert [(c.id, c.name, c.args) for c in calls] == [
        ("gm_1", "query_files", {"sql": "select 1"}),
        ("gm_2", "query_files", {"sql": "select 2"}),
    ]
    assert res.content.parts[1].thought_signature  # Gemini's own part, unchanged
    assert res.usage_metadata.prompt_token_count == 150
    assert res.usage_metadata.candidates_token_count == 20
    assert res.custom_metadata["platform"]["usage"] == {"input": 100, "output": 20, "cache_read": 50, "cache_write": 0}
    assert run.tok == {"in": 100, "out": 20, "cache_read": 50, "cache_write": 0} and run.steps == 1
    # The platform's prompt alone: ADK's identity sentence is not sent, and is not drift.
    assert scripted[0]["system"] == "THE PLATFORM PROMPT" and run.instruction_drift is None
    assert [t["name"] for t in scripted[0]["tools"]] == ["query_files"]


async def test_the_reply_goes_back_as_the_platform_sent_it(scripted: list[dict[str, Any]]) -> None:
    """The model's turn and both results, in the platform's message shape: Gemini's own
    parts verbatim (no ADK call ids), each result paired with its call, an error marked."""
    run = _run(max_steps=14)
    first = await _reply(
        PlatformLlm.for_run(run), _request([types.Content(role="user", parts=[types.Part(text="Go")])])
    )
    results = types.Content(
        role="user",
        parts=[
            types.Part(
                function_response=types.FunctionResponse(
                    id="gm_1", name="query_files", response={"result": {"rows": [1]}}
                )
            ),
            types.Part(
                function_response=types.FunctionResponse(id="gm_2", name="query_files", response={"error": "bad sql"})
            ),
        ],
    )
    msgs = to_messages([types.Content(role="user", parts=[types.Part(text="Go")]), first.content, results], run.spec)
    assert msgs[0] == {"role": "user", "content": "Go"}
    assert [b.get("id") for b in msgs[1]["content"] if b["type"] == "tool_use"] == ["gm_1", "gm_2"]
    assert msgs[1]["gemini"][1] == {
        "functionCall": {"name": "query_files", "args": {"sql": "select 1"}},
        "thoughtSignature": SIG,
    }
    assert msgs[2]["content"] == [
        {"type": "tool_result", "tool_use_id": "gm_1", "content": safe_trim_tool_output({"rows": [1]})},
        {"type": "tool_result", "tool_use_id": "gm_2", "content": "bad sql", "is_error": True},
    ]


async def test_at_the_budget_the_model_may_only_answer(scripted: list[dict[str, Any]]) -> None:
    run = _run(max_steps=2, steps=6)
    res = await _reply(PlatformLlm.for_run(run), _request([types.Content(role="user", parts=[types.Part(text="Go")])]))
    assert scripted[0]["tools"] == []  # no tools on the last call
    assert not any(p.function_call for p in res.content.parts)
    assert res.custom_metadata["platform"]["grace"] is True and run.budget_exhausted
    # Classic's note, on the message the model reads next.
    assert "Your steps are used up" in scripted[0]["messages"][-1]["content"]


def test_notes_stay_where_classic_put_them() -> None:
    msgs = [{"role": "user", "content": "Go"}, {"role": "assistant", "content": []}, {"role": "user", "content": "x"}]
    out = with_notes(msgs, [(1, "N1"), (3, "N3")])
    assert out[0]["content"] == "Go\n\nN1" and out[2]["content"] == "x\n\nN3"
    assert msgs[0]["content"] == "Go"  # the conversation itself is not changed


def _events() -> list[Event]:
    call = types.FunctionCall(id="c1", name="query_files", args={"sql": "select 1"})
    return [
        Event(author="user", content=types.Content(role="user", parts=[types.Part(text="Go")])),
        Event(
            author="agent",
            content=types.Content(role="model", parts=[types.Part(text="Looking."), types.Part(function_call=call)]),
        ),
        Event(
            author="agent",
            content=types.Content(
                role="user",
                parts=[
                    types.Part(
                        function_response=types.FunctionResponse(
                            id="c1",
                            name="query_files",
                            response={
                                "result": {"rows": [1]},
                                "_step": {"title": "Query files", "ms": 5, "status": "ok"},
                            },
                        )
                    )
                ],
            ),
        ),
        Event(author="agent", content=types.Content(role="model", parts=[types.Part(text="Done: one row.")])),
    ]


def test_projection_is_a_function_of_the_events() -> None:
    events = _events()
    expected = [
        {"kind": "model", "title": "Reasoning", "output": {"text": "Looking."}, "duration_ms": 0},
        {
            "kind": "tool",
            "tool": "query_files",
            "title": "Query files",
            "input": {"sql": "select 1"},
            "output": {"rows": [1]},
            "status": "ok",
            "duration_ms": 5,
        },
        {"kind": "model", "title": "Deliverable", "output": {"text": "Done: one row."}, "duration_ms": 0},
    ]
    assert rows(events) == expected
    # Stored and read back (runs.state.adk.events), the same rows.
    again = [Event.model_validate(json.loads(json.dumps(e.model_dump(mode="json", exclude_none=True)))) for e in events]
    assert rows(again) == expected


def test_an_answer_the_platform_sends_back_is_reasoning() -> None:
    events = [
        *_events(),
        Event(author="user", content=types.Content(role="user", parts=[types.Part(text="Carry on.")])),
        Event(author="agent", content=types.Content(role="model", parts=[types.Part(text="Finished.")])),
    ]
    titles = [(r["kind"], r["title"]) for r in rows(events)]
    assert titles == [("model", "Reasoning"), ("tool", "Query files"), ("model", "Reasoning"), ("model", "Deliverable")]
