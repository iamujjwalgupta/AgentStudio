"""The async database engine and a per-request session.

One engine per process, created at start-up and disposed at shutdown. Routes ask
for a session with `Depends(get_session)`; repositories (added per domain) take
that session and always an org_id.
"""

from collections.abc import AsyncIterator

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine


def build_engine(url: str, *, rls_audit: bool = False) -> AsyncEngine:
    engine = create_async_engine(
        url,
        pool_size=5,
        max_overflow=5,
        pool_pre_ping=True,
        # A slow query must not hold a request (or a pooled connection) indefinitely.
        connect_args={"server_settings": {"statement_timeout": "30000"}, "timeout": 5},
    )
    if rls_audit:
        from app.db.rls_audit import install

        install(engine.sync_engine)
    return engine


def build_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.sessionmaker() as session:
        yield session
