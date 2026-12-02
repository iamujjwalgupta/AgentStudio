"""Developer-only endpoints. Mounted only when ENV is local or test (see main.py)."""

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from app.runtime.graphs.smoke import build_smoke_graph

router = APIRouter(prefix="/dev", tags=["dev"])
_graph = build_smoke_graph()


class SmokeIn(BaseModel):
    message: str = Field(default="hello", max_length=2000)


class SmokeOut(BaseModel):
    reply: str
    steps: list[str]
    trace_id: str | None
    trace_url: str | None


@router.post("/graph-smoke", operation_id="graphSmoke", response_model=SmokeOut)
async def graph_smoke(body: SmokeIn, request: Request) -> SmokeOut:
    """Runs the smoke graph once; with Langfuse on, the run appears as a trace."""
    tracing = request.app.state.tracing
    trace_id = tracing.new_trace_id()
    out = await _graph.ainvoke({"message": body.message}, config={"callbacks": tracing.callbacks(trace_id)})
    return SmokeOut(reply=out["reply"], steps=out["steps"], trace_id=trace_id, trace_url=tracing.trace_url(trace_id))
