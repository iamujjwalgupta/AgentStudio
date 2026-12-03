"""The model calls and skill drafting do exactly what the Next.js app's code does:
the same requests (URL, headers, body) for the same scripted provider answers, the
same results and the same error messages, and the same prompt and post-processing
for drafting a skill. The vectors are recorded from the Next.js code itself by
tests/fixtures/make_model_vectors.mjs."""

import json
import re
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.llm import step
from app.llm.access import Access
from app.llm.drafting import SKILL_PROMPT, skill_from_reply
from app.llm.step import model_step

VECTORS = json.loads((Path(__file__).parent / "fixtures" / "model_vectors.json").read_text(encoding="utf-8"))
KEEP = ("content-type", "x-goog-api-key", "x-api-key", "anthropic-version", "authorization", "api-key")


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(step, "BACKOFF_SECONDS", 0)


def _access(a: dict[str, Any]) -> Access:
    return Access(
        a["engine"], a["apiKey"], a["model"], a["source"], base_url=a.get("baseUrl"), api_version=a.get("apiVersion")
    )


ANY_ID = re.compile(r"^(gm_|call_)[0-9a-f]{20}$")


def _any_id(v: Any) -> Any:
    """Ids the code makes up are random: written as "<id>", as the vectors are."""
    if isinstance(v, dict):
        return {k: "<id>" if k == "id" and isinstance(x, str) and ANY_ID.match(x) else _any_id(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_any_id(x) for x in v]
    return v


async def _run(v: dict[str, Any], system: str, messages: list[Any], tools: list[Any] | None) -> tuple[list, dict]:
    answers = list(v["answers"])
    sent: list[dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        sent.append(
            {
                "url": str(req.url),
                "method": req.method,
                "headers": {k: req.headers[k] for k in KEEP if k in req.headers},
                "body": json.loads(req.content),
            }
        )
        a = answers.pop(0)
        return httpx.Response(a.get("status", 200), json=a.get("json", {}))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        try:
            out = await model_step(http, _access(v["access"]), system, messages, 4000, tools)
            u = out.usage
            result: dict[str, Any] = {
                "content": out.content,
                "usage": {
                    "input_tokens": u.input,
                    "output_tokens": u.output,
                    "cache_read_input_tokens": u.cache_read,
                    "cache_creation_input_tokens": u.cache_write,
                },
                "model": out.model,
                "gemini": out.gemini,
            }
        except Exception as e:  # noqa: BLE001 - errors are part of what is compared
            result = {"error": str(e)}
    return sent, _any_id(result)


@pytest.mark.parametrize("v", VECTORS["steps"], ids=lambda v: v["name"])
async def test_model_steps_match_nextjs(v):
    sent, result = await _run(v, "Follow the instructions exactly.", [{"role": "user", "content": "Write it."}], None)
    assert sent == v["requests"]
    assert result == v["result"]


@pytest.mark.parametrize("v", VECTORS["toolSteps"], ids=lambda v: v["name"])
async def test_steps_with_tools_match_nextjs(v):
    """A run's transcript (tool calls, results, errors, Gemini's own parts) goes out as
    the Next.js code sends it, and tool calls come back in the same shape."""
    sent, result = await _run(v, "You are an agent.", v["messages"], v["tools"])
    assert sent == v["requests"]
    assert result == v["result"]


@pytest.mark.parametrize("v", VECTORS["drafts"], ids=lambda v: v["name"])
def test_drafting_a_skill_matches_nextjs(v):
    assert SKILL_PROMPT + v["brief"] == v["prompt"]
    assert v["opts"] == {"maxTokens": 4000, "meter": {"orgId": "org-1", "feature": "skill_writing", "userId": "user-1"}}
    try:
        result: dict[str, Any] = {"draft": skill_from_reply(v["reply"])}
    except Exception as e:  # noqa: BLE001
        result = {"error": str(e)}
    assert result == v["result"]
