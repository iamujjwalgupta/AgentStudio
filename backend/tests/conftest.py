import os
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx
import pytest

from app.core.config import Settings
from app.main import create_app

# A real database for the tests that need one (CI provides a Postgres service).
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
# Nothing listens here: for tests that must see the database as down.
UNREACHABLE_DB = "postgresql+asyncpg://nobody:nothing@127.0.0.1:1/none"

needs_db = pytest.mark.skipif(not TEST_DATABASE_URL, reason="set TEST_DATABASE_URL to run database tests")


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {"env": "test", "database_url": UNREACHABLE_DB, "auth_secret": "test-auth-secret"}
    values.update(overrides)
    # _env_file=None: tests never read backend/.env.
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


@pytest.fixture
def client_for() -> Callable[..., Any]:
    """Build an app from settings, run its start-up, and give an HTTP client for it."""

    def factory(**overrides: Any) -> Any:
        app = create_app(make_settings(**overrides))

        class _Ctx:
            async def __aenter__(self) -> httpx.AsyncClient:
                self._lifespan = app.router.lifespan_context(app)
                await self._lifespan.__aenter__()
                self._client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
                return self._client

            async def __aexit__(self, *exc: object) -> None:
                await self._client.aclose()
                await self._lifespan.__aexit__(None, None, None)

        return _Ctx()

    return factory


@pytest.fixture
async def client(client_for: Callable[..., Any]) -> AsyncIterator[httpx.AsyncClient]:
    async with client_for() as c:
        yield c
