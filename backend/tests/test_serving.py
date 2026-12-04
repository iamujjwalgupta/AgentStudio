"""The one-container setup: the API accepts the Next.js app's DATABASE_URL (so both
share one secret), and serves the built React app — its pages, bundles and the bridge
SDK — around the API without shadowing any of it. No database needed."""

from pathlib import Path

import pytest

from app.core.config import as_async_url


@pytest.mark.parametrize(
    ("given", "used"),
    [
        (
            "postgresql://postgres:p%40ss@localhost/agent_studio?host=/cloudsql/p:asia-south1:db",
            "postgresql+asyncpg://postgres:p%40ss@/agent_studio?host=/cloudsql/p:asia-south1:db",
        ),
        ("postgres://u:p@db:5432/x", "postgresql+asyncpg://u:p@db:5432/x"),
        ("postgresql+asyncpg://u:p@h/x", "postgresql+asyncpg://u:p@h/x"),
    ],
)
def test_the_nextjs_database_url_is_accepted(given: str, used: str):
    assert as_async_url(given) == used


@pytest.fixture
def dist(tmp_path: Path) -> Path:
    (tmp_path / "static").mkdir()
    (tmp_path / "sdk").mkdir()
    (tmp_path / "index.html").write_text("<!doctype html><title>Agent Studio</title>")
    (tmp_path / "static" / "index-abc.js").write_text("console.log(1)")
    (tmp_path / "sdk" / "agent-studio-bridge.js").write_text("/* bridge */")
    (tmp_path / "robots.txt").write_text("User-agent: *")
    return tmp_path


async def test_pages_bundles_and_the_api_from_one_process(client_for, dist):
    async with client_for(frontend_dist=str(dist)) as client:
        page = await client.get("/agents/abc/chat")
        bundle = await client.get("/static/index-abc.js")
        sdk = await client.get("/sdk/agent-studio-bridge.js")
        robots = await client.get("/robots.txt")
        api = await client.get("/api/me")
        unknown_api = await client.get("/api/no-such-thing")
        outside = await client.get("/..%2f..%2fpyproject.toml")
    # Any page is the app, never cached, so a new deploy shows on the next load.
    assert page.status_code == 200 and "Agent Studio" in page.text
    assert page.headers["cache-control"] == "no-cache"
    assert bundle.text == "console.log(1)" and sdk.text == "/* bridge */" and robots.text == "User-agent: *"
    # The API is untouched: its own answers, and a 404 rather than the page.
    assert api.status_code == 401 and api.json() == {"detail": "Sign in to continue."}
    assert unknown_api.status_code == 404 and unknown_api.json() == {"detail": "Not Found"}
    assert "Agent Studio" in outside.text


async def test_without_a_build_only_the_api_is_served(client_for):
    async with client_for() as client:
        assert (await client.get("/agents")).status_code == 404
