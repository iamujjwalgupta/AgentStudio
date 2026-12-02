"""A minimal LangGraph graph that proves the runtime wiring (no model call).

plan -> respond. It exists so the graph, its state and Langfuse tracing can be
exercised end to end before real agents move across. The real run engine
(checkpointed steps, approvals, tools) replaces it; see architecture.md section 4.5.
"""

from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph


class SmokeState(TypedDict, total=False):
    message: str
    plan: list[str]
    reply: str
    steps: list[str]


def plan(state: SmokeState) -> SmokeState:
    words = state.get("message", "").split()
    return {"plan": [f"read {len(words)} word(s)", "reply"], "steps": ["plan"]}


def respond(state: SmokeState) -> SmokeState:
    return {
        "reply": f"Received: {state.get('message', '')}",
        "steps": [*state.get("steps", []), "respond"],
    }


def build_smoke_graph() -> CompiledStateGraph:
    graph = StateGraph(SmokeState)
    graph.add_node("plan", plan)
    graph.add_node("respond", respond)
    graph.add_edge(START, "plan")
    graph.add_edge("plan", "respond")
    graph.add_edge("respond", END)
    return graph.compile(name="smoke")
