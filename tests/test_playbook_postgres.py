"""The storage checks of ``test_playbook_contract.py`` against Postgres.

Skipped unless ``QUANT_TEST_DATABASE_URL`` points at a migrated, dedicated database.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from test_playbook_contract import (
    check_days,
    check_debates,
    check_holdings,
    check_stats,
    check_trades,
    check_usage,
)

from quant_signal.infrastructure.db import PostgresQuantRepository

DATABASE_URL = os.environ.get("QUANT_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="QUANT_TEST_DATABASE_URL not set")


@pytest.fixture
def tag() -> str:
    return f"zz_{uuid4().hex}"


@pytest.fixture
async def session(tag) -> AsyncIterator[AsyncSession]:
    engine = create_async_engine(DATABASE_URL)  # type: ignore[arg-type]
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as active:
        yield active
    async with factory() as cleanup:
        for table in ("playbook_days", "playbook_trades", "playbook_stats"):
            await cleanup.execute(
                text(f"DELETE FROM {table} WHERE rulebook_id = :tag"), {"tag": tag}
            )
        await cleanup.execute(
            text("DELETE FROM playbook_debates WHERE evidence_hash = :tag"), {"tag": tag}
        )
        # Holdings and usage counters go with their users.
        await cleanup.execute(text("DELETE FROM users WHERE google_sub LIKE 'zz-pb-%'"))
        await cleanup.commit()
    await engine.dispose()


@pytest.fixture
def repo(session) -> PostgresQuantRepository:
    return PostgresQuantRepository(session)


async def _user(repo: PostgresQuantRepository):
    sub = f"zz-pb-{uuid4().hex}"
    user = await repo.upsert_google_user(
        google_sub=sub, email=f"{sub}@example.invalid", name=None, picture=None
    )
    return user.id


async def test_days(repo, tag) -> None:
    await check_days(repo, tag)


async def test_trades(repo, tag) -> None:
    await check_trades(repo, tag)


async def test_stats(repo, tag) -> None:
    await check_stats(repo, tag)


async def test_holdings_are_each_users_own(repo) -> None:
    await check_holdings(repo, await _user(repo), await _user(repo))


async def test_debates(repo, tag) -> None:
    await check_debates(repo, tag)


async def test_usage_is_never_refunded_below_zero(repo) -> None:
    await check_usage(repo, await _user(repo))


async def test_deleting_the_user_deletes_the_holdings(repo, session) -> None:
    user_id = await _user(repo)
    await check_holdings(repo, user_id, await _user(repo))
    await session.execute(text("DELETE FROM users WHERE id = :id"), {"id": user_id})
    await session.commit()
    assert await repo.list_playbook_holdings(user_id) == []
