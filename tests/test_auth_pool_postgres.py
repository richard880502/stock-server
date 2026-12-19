"""A burst of signed-in requests must not need more than one pooled connection each.

Skipped unless ``QUANT_TEST_DATABASE_URL`` points at a migrated, dedicated database (see
``tests/test_postgres_integration.py`` for how to make one).

The auth lookup used to leave its session inside a transaction for the whole request, so a
request held one connection and then waited for a second one for the route. With as many
requests in flight as the pool has connections, every one of them waited on the others
until the pool timeout. The dashboard's home page alone sends more requests than the pool
holds, which is how production stalled for 30 seconds.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from quant_signal.adapters.rest import main, security
from quant_signal.application.user_auth import SESSION_COOKIE, new_session_token
from quant_signal.infrastructure.db import PostgresQuantRepository

DATABASE_URL = os.environ.get("QUANT_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="QUANT_TEST_DATABASE_URL not set")

POOL_SIZE = 2
REQUESTS = 8


@pytest.fixture
async def small_pool(monkeypatch) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """The app on a pool far smaller than the burst, with a short wait so a regression
    fails in seconds instead of hanging."""
    engine = create_async_engine(
        DATABASE_URL,  # type: ignore[arg-type]
        pool_size=POOL_SIZE,
        max_overflow=0,
        pool_timeout=3,
    )
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    monkeypatch.setattr(security, "session_factory", factory)
    monkeypatch.setattr(main, "session_factory", factory)
    yield factory
    async with factory() as session:
        await session.execute(text("DELETE FROM users WHERE google_sub LIKE 'zz-%'"))
        await session.commit()
    await engine.dispose()


async def _signed_in(factory: async_sessionmaker[AsyncSession]) -> str:
    raw, hashed = new_session_token()
    async with factory() as session:
        repository = PostgresQuantRepository(session)
        user = await repository.upsert_google_user(
            google_sub=f"zz-{uuid4().hex}", email="pool@x.com", name=None, picture=None
        )
        await repository.create_user_session(
            user_id=user.id,
            token_hash=hashed,
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
    return raw


async def test_a_burst_larger_than_the_pool_is_served(small_pool) -> None:
    token = await _signed_in(small_pool)
    transport = httpx.ASGITransport(app=main.create_app())
    async with httpx.AsyncClient(
        transport=transport, base_url="http://test", cookies={SESSION_COOKIE: token}
    ) as client:
        responses = await asyncio.wait_for(
            asyncio.gather(*(client.get("/api/v1/watchlist") for _ in range(REQUESTS))),
            timeout=30,
        )

    assert [response.status_code for response in responses] == [200] * REQUESTS


async def test_the_auth_lookup_gives_its_connection_back(small_pool) -> None:
    """After authenticating, the request holds no connection until the route asks for one."""
    token = await _signed_in(small_pool)
    pool = small_pool.kw["bind"].pool

    async with small_pool() as session:
        repository = PostgresQuantRepository(session)
        principal = await security.require_principal(repository, session_token=token)

        assert principal.kind == "user"
        assert pool.checkedout() == 0
