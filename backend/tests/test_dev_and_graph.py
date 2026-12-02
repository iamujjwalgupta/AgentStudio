from app.runtime.graphs.smoke import build_smoke_graph


def test_smoke_graph_runs_plan_then_respond():
    out = build_smoke_graph().invoke({"message": "close the books"})
    assert out["reply"] == "Received: close the books"
    assert out["steps"] == ["plan", "respond"]
    assert out["plan"][0] == "read 3 word(s)"


async def test_graph_smoke_endpoint_without_langfuse(client):
    r = await client.post("/api/dev/graph-smoke", json={"message": "hi"})
    assert r.status_code == 200
    assert r.json() == {"reply": "Received: hi", "steps": ["plan", "respond"], "trace_id": None, "trace_url": None}


async def test_dev_routes_and_docs_absent_in_production(client_for):
    async with client_for(env="production") as client:
        assert (await client.post("/api/dev/graph-smoke", json={})).status_code == 404
        assert (await client.get("/api/docs")).status_code == 404
        assert (await client.get("/api/openapi.json")).status_code == 404
