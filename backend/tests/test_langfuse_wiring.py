import re

from app.observability.langfuse import Tracing
from tests.conftest import make_settings

# Dummy keys and an address where nothing listens: exercises our wiring (trace id,
# callback handler, trace link) without sending anything anywhere.
UNREACHABLE_LANGFUSE = {
    "langfuse_public_key": "pk-lf-test",
    "langfuse_secret_key": "sk-lf-test",
    "langfuse_base_url": "http://127.0.0.1:9",
}


async def test_run_succeeds_and_carries_a_trace_id_when_langfuse_is_unreachable(client_for):
    async with client_for(**UNREACHABLE_LANGFUSE) as client:
        r = await client.post("/api/dev/graph-smoke", json={"message": "trace me"})
    assert r.status_code == 200
    body = r.json()
    assert body["reply"] == "Received: trace me" and body["steps"] == ["plan", "respond"]
    assert re.fullmatch(r"[0-9a-f]{32}", body["trace_id"])
    # The project could not be looked up, so there is no link yet; the run is unaffected.
    assert body["trace_url"] is None


async def test_trace_link_is_built_without_a_network_call_once_the_project_is_known():
    tracing = Tracing(make_settings(**UNREACHABLE_LANGFUSE))
    tracing._project_id = "proj_123"  # as loaded at start-up
    url = tracing.trace_url("a" * 32)
    assert url == "http://127.0.0.1:9/project/proj_123/traces/" + "a" * 32
    await tracing.stop()


def test_no_callbacks_or_trace_when_langfuse_is_off():
    tracing = Tracing(make_settings())
    assert tracing.enabled is False
    assert tracing.new_trace_id() is None
    assert tracing.callbacks("x" * 32) == []
    assert tracing.trace_url("x" * 32) is None
