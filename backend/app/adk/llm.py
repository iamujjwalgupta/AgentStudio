"""PlatformLlm: ADK's model calls, made through the platform's model layer.

ADK hands over its request (contents, system instruction, function declarations); this
turns it into the platform's message shape and calls `model_step`, so an ADK run keeps
the platform's providers, workspace key, retries, Flash-to-Pro step-up, usage limits and
metering. The reply comes back as ADK content parts. Gemini's own parts (with their
thought signatures) pass through unchanged, as classic keeps them.

What the platform adds around the call is classic's, step for step (orchestrator.advance):
the usage limit before every call, the step budget (a warning three steps before the end,
then one last call without tools), and metering after it.
"""

import re
import time
from collections.abc import AsyncGenerator
from copy import deepcopy
from typing import Any

from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types
from pydantic import PrivateAttr

from app.adk.state import AdkRun, RunStopped
from app.engine.orchestrator import (
    BUDGET_SPENT,
    BUDGET_WARNING_STEPS,
    _append_note,
    apply_dlp,
    budget_warning,
    safe_trim_tool_output,
)
from app.llm.metering import Meter, assert_within_limits, record_usage
from app.llm.step import model_step

# ADK adds this sentence to every agent's system instruction (flows/llm_flows/prompt/_identity.py).
# The platform's prompt is build_system_prompt's alone, on both runtimes.
_IDENTITY = re.compile(
    r'\s*You are an agent\. Your internal name is "[^"]*"\.(?: The description about you is "[^"]*"\.)?'
)


def _dump(p: types.Part, filled: dict[str, Any] | None = None) -> dict[str, Any]:
    """A part as Gemini's REST API writes it, without the call id ADK adds."""
    d = p.model_dump(mode="json", by_alias=True, exclude_none=True)
    if p.function_call and filled and p.function_call.id in filled:
        d["functionCall"]["args"] = filled[p.function_call.id]
    for k in ("functionCall", "functionResponse"):
        if isinstance(d.get(k), dict):
            d[k].pop("id", None)
    return d


def tool_result_content(response: dict[str, Any], spec: dict[str, Any]) -> tuple[str, bool]:
    """What the model reads of a tool's response, as classic sends it: the output trimmed
    to size and masked, or the error."""
    if "error" in response:
        return str(response["error"]), True
    return apply_dlp(safe_trim_tool_output(response.get("result")), spec), False


def to_messages(contents: list[types.Content], spec: dict[str, Any]) -> list[dict[str, Any]]:
    """ADK's contents as the platform's messages (assistant turns of text and tool_use
    blocks, user turns of text or tool_result blocks)."""
    out: list[dict[str, Any]] = []
    # An action that fills in its own arguments (present_result) changes them in classic's
    # history too, so the model reads them filled in on its next call. Its step keeps them.
    filled: dict[str, Any] = {
        fid: s["input"]
        for c in contents
        for p in c.parts or []
        if p.function_response
        and (fid := p.function_response.id)
        and isinstance(s := (p.function_response.response or {}).get("_step"), dict)
        and isinstance(s.get("input"), dict)
    }
    for c in contents:
        parts = c.parts or []
        if c.role == "model":
            blocks: list[dict[str, Any]] = []
            for p in parts:
                if p.function_call:
                    fc = p.function_call
                    args = filled.get(fc.id or "", dict(fc.args or {}))
                    blocks.append({"type": "tool_use", "id": fc.id, "name": fc.name, "input": args})
                elif p.text and not p.thought:
                    blocks.append({"type": "text", "text": p.text})
            msg: dict[str, Any] = {"role": "assistant", "content": blocks}
            if any(p.thought_signature for p in parts):
                msg["gemini"] = [_dump(p, filled) for p in parts]
            out.append(msg)
            continue
        results = [p.function_response for p in parts if p.function_response]
        texts = [p.text for p in parts if p.text]
        if not results:
            out.append({"role": "user", "content": "\n\n".join(texts)})
            continue
        content: list[dict[str, Any]] = []
        for fr in results:
            body, is_error = tool_result_content(dict(fr.response or {}), spec)
            content.append(
                {
                    "type": "tool_result",
                    "tool_use_id": fr.id,
                    "content": body,
                    **({"is_error": True} if is_error else {}),
                }
            )
        content += [{"type": "text", "text": t} for t in texts]
        out.append({"role": "user", "content": content})
    return out


def with_notes(messages: list[dict[str, Any]], notes: list[tuple[int, str]]) -> list[dict[str, Any]]:
    """The messages with the platform's notes where classic put them: each on the message
    that was last when it was added."""
    out: list[dict[str, Any]] = []
    for i, m in enumerate(messages):
        out.append(deepcopy(m))
        for at, note in notes:
            if at == i + 1:
                _append_note(out, note)
    return out


def _system(req: LlmRequest) -> str:
    si = req.config.system_instruction if req.config else None
    if isinstance(si, types.Content):
        si = "\n\n".join(p.text or "" for p in si.parts or [])
    return _IDENTITY.sub("", str(si or "")).strip()


def _tools(req: LlmRequest) -> list[dict[str, Any]]:
    out = []
    for t in (req.config.tools if req.config else None) or []:
        for fd in getattr(t, "function_declarations", None) or []:
            out.append(
                {"name": fd.name, "description": fd.description or "", "input_schema": fd.parameters_json_schema}
            )
    return out


class PlatformLlm(BaseLlm):
    _run: AdkRun = PrivateAttr()

    @classmethod
    def for_run(cls, run: AdkRun) -> "PlatformLlm":
        llm = cls(model=run.access.model)
        llm._run = run
        return llm

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        r = self._run
        deps = r.deps
        # A step boundary, as in classic: the lease is renewed while this worker holds the run,
        # and a run someone cancelled stops before its next model call.
        await r.hold()
        # Checked before every model call, as in classic.
        async with deps.session() as s:
            await assert_within_limits(s, deps.secret, r.org_id, r.engine, r.agent_id)

        system = _system(llm_request)
        if system != r.system and r.instruction_drift is None:
            r.instruction_drift = system[:400]
        messages = to_messages(list(llm_request.contents or []), r.spec)
        tools = _tools(llm_request)

        # The step budget, as classic: one last call without tools at the limit; a warning
        # three steps before it.
        in_grace = False
        if r.steps >= r.max_steps + 4:
            if r.budget_exhausted or not messages:
                raise RunStopped("The run exceeded its step budget.")
            in_grace = True
            r.budget_exhausted = True
            r.notes.append((len(messages), BUDGET_SPENT))
        if not r.budget_warned and (r.max_steps + 4) - r.steps <= BUDGET_WARNING_STEPS and messages:
            r.budget_warned = True
            r.notes.append((len(messages), budget_warning(r.spec, int(r.max_steps + 4 - r.steps))))
        messages = with_notes(messages, r.notes)

        t0 = time.monotonic()
        res = await model_step(deps.http, r.access, r.system, messages, 4000, [] if in_grace else tools)
        model = res.model or r.access.model
        async with deps.session() as s:
            await record_usage(
                s,
                deps.secret,
                Meter(r.org_id, "agent_run", r.agent_id, r.run_id, r.started_by),
                r.engine,
                model,
                res.usage,
                res.replayed,
            )
        if res.replayed:  # served from a recording: the run is priced at nothing
            r.tok["replayed"] = 1
        r.tok["in"] += res.usage.input
        r.tok["out"] += res.usage.output
        r.tok["cache_read"] += res.usage.cache_read
        r.tok["cache_write"] += res.usage.cache_write
        r.model_used = r.model_used or r.access.model
        r.steps += 1

        ids = iter(b["id"] for b in res.content if b.get("type") == "tool_use")
        if res.gemini:
            parts = [types.Part.model_validate(p) for p in res.gemini]
            for p in parts:
                if p.function_call:
                    p.function_call.id = next(ids)
        else:
            parts = []
            for b in res.content:
                if b.get("type") == "text":
                    parts.append(types.Part(text=b["text"]))
                elif b.get("type") == "tool_use":
                    parts.append(
                        types.Part(
                            function_call=types.FunctionCall(id=b["id"], name=b["name"], args=b.get("input") or {})
                        )
                    )
        if in_grace:  # at the budget the model may only answer, as in classic
            parts = [p for p in parts if not p.function_call]

        yield LlmResponse(
            content=types.Content(role="model", parts=parts),
            usage_metadata=types.GenerateContentResponseUsageMetadata(
                prompt_token_count=res.usage.input + res.usage.cache_read,
                candidates_token_count=res.usage.output,
                cached_content_token_count=res.usage.cache_read,
            ),
            custom_metadata={
                "platform": {
                    "model": model,
                    "usage": vars(res.usage).copy(),
                    "ms": int((time.monotonic() - t0) * 1000),
                    "grace": in_grace,
                }
            },
        )
