"""A published spec as an ADK agent, built at run start (ADR-002 §2.2).

The instruction is build_system_prompt's text, the same as classic's, given as a callable
so ADK does not read its braces as state placeholders. The tools are the run's granted
actions plus the runtime's own (present_result, load_skill and load_skill_resource, the file readers).
"""

from typing import Any

from google.adk.agents import LlmAgent

from app.adk.llm import PlatformLlm
from app.adk.state import AdkRun
from app.adk.tools import PlatformTool


def agent(run: AdkRun, tools: list[PlatformTool]) -> LlmAgent:
    def instruction(_ctx: Any) -> str:
        return run.system

    return LlmAgent(name="agent", model=PlatformLlm.for_run(run), instruction=instruction, tools=list(tools))
