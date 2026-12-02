from tests.conftest import TEST_DATABASE_URL, needs_db


@needs_db
async def test_health_ok_with_database(client_for):
    async with client_for(database_url=TEST_DATABASE_URL) as client:
        r = await client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["db"] is True
    assert isinstance(body["build"], str)


async def test_health_reports_database_down(client):
    r = await client.get("/api/health")
    assert r.status_code == 503
    assert r.json()["ok"] is False and r.json()["db"] is False


async def test_request_id_is_returned_and_kept(client):
    r = await client.get("/api/health", headers={"x-request-id": "abc123"})
    assert r.headers["x-request-id"] == "abc123"
    r = await client.get("/api/health")
    assert len(r.headers["x-request-id"]) == 32
