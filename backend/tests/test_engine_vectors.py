"""The run engine's rules give what the Next.js code gives: masking personal data, the
opening message and missing inputs, the approval gate, the judgements on a reply
(only announcing work, stopping partway), what the model sees of a tool's answer,
the system prompt with the engine's options, and the tools offered. Recorded from
the Next.js code by tests/fixtures/make_engine_vectors.mjs."""

import json
from pathlib import Path

import pytest

from app.engine.guardrails import mask_pii
from app.engine.orchestrator import announces_work, safe_trim_tool_output, stopped_at_step, unused_actions
from app.engine.run_input import compose_run_input, effective_gate, missing_required, raised_by_floor
from app.export.prompt import build_system_prompt
from app.tools.registry import model_tools

V = json.loads((Path(__file__).parent / "fixtures" / "engine_vectors.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("v", V["mask"], ids=lambda v: f"{v['text'][:24]}|{sorted(v['options'])}")
def test_masking_matches_nextjs(v):
    assert mask_pii(v["text"], v["options"]) == v["result"]


@pytest.mark.parametrize("v", V["runInput"], ids=range(len(V["runInput"])))
def test_opening_message_and_missing_inputs_match_nextjs(v):
    def attempt(fn):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001 - the TypeScript's failures are part of the record
            return {"error": str(e)}

    composed = attempt(lambda: compose_run_input(v["spec"], v["values"], v["freeText"]))
    missing = attempt(lambda: missing_required(v["spec"], v["values"]))
    if isinstance(v["composed"], dict):
        assert isinstance(composed, dict)  # both refuse the spec
    else:
        assert composed == v["composed"]
    if isinstance(v["missing"], dict):
        assert isinstance(missing, dict)
    else:
        assert missing == v["missing"]


@pytest.mark.parametrize("v", V["gates"], ids=range(len(V["gates"])))
def test_the_approval_gate_matches_nextjs(v):
    tool = v["tool"]
    risk = tool["risk"] if tool else None
    implicit = bool(tool and tool.get("implicit"))
    assert effective_gate(risk, implicit, v["specGate"], v["runtime"]) == v["gate"]
    assert raised_by_floor(risk, v["specGate"]) == v["floor"]


@pytest.mark.parametrize("v", V["judgements"], ids=range(len(V["judgements"])))
def test_judging_a_reply_matches_nextjs(v):
    assert announces_work(v["text"]) == v["announces"]
    assert [stopped_at_step(v["text"], n) for n in (0, 3, 5, 10)] == v["stoppedAt"]


@pytest.mark.parametrize("v", V["unused"], ids=range(len(V["unused"])))
def test_untried_actions_match_nextjs(v):
    assert unused_actions(v["spec"], v["messages"]) == v["result"]


@pytest.mark.parametrize("v", V["trims"], ids=range(len(V["trims"])))
def test_what_the_model_sees_of_a_tool_answer_matches_nextjs(v):
    out = None if v["out"] == {"undefined": True} else v["out"]
    assert safe_trim_tool_output(out) == v["result"]


@pytest.mark.parametrize("v", V["prompts"], ids=lambda v: f"present={v['presentResult']},followUp={v['followUp']}")
def test_the_engine_prompt_matches_nextjs(v):
    prompt = build_system_prompt(
        v["spec"], v["names"], v["skills"], present_result=v["presentResult"], follow_up=v["followUp"]
    )
    assert prompt == v["prompt"]


@pytest.mark.parametrize("v", V["offered"], ids=range(len(V["offered"])))
def test_tools_offered_match_nextjs(v):
    assert model_tools(v["granted"], v["also"]) == v["tools"]
