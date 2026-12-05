"""The timeline's price queries and the whole service against a real PostgreSQL, checked
against the in-memory repository on the same seed.

Skipped unless ``QUANT_TEST_DATABASE_URL`` points at a migrated, dedicated database.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from datetime import timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from timeline_support import MONDAY, NAME, OTHERS, SYMBOL, events, media, posts, price_rows

from quant_signal.application.timeline import TimelineService
from quant_signal.infrastructure.db import PostgresQuantRepository
from quant_signal.infrastructure.memory import MemoryQuantRepository

DATABASE_URL = os.environ.get("QUANT_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="QUANT_TEST_DATABASE_URL not set")

AS_OF = MONDAY + timedelta(days=7)


@pytest.fixture
async def sessions() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(DATABASE_URL)  # type: ignore[arg-type]
    factory = async_sessionmaker(engine, expire_on_commit=False)
    await _clean(factory)
    yield factory
    await _clean(factory)
    await engine.dispose()


async def _clean(factory) -> None:
    async with factory() as session:
        await session.execute(text("DELETE FROM news_feed_items WHERE symbol LIKE 'ZZTL%'"))
        await session.execute(text("DELETE FROM market_events WHERE symbol LIKE 'ZZTL%'"))
        await session.execute(text("DELETE FROM market_stock_daily WHERE symbol LIKE 'ZZTL%'"))
        await session.execute(text("DELETE FROM social_posts WHERE post_id LIKE 'zztl%'"))
        await session.commit()


async def seed(repo) -> None:
    await repo.upsert_market_stock_days(price_rows())
    await repo.upsert_market_events(events())
    await repo.upsert_feed_news(media())
    await repo.add_social_posts(posts())


async def test_price_queries(sessions) -> None:
    async with sessions() as session:
        repo = PostgresQuantRepository(session)
        await seed(repo)
        prices = await repo.timeline_prices([SYMBOL], MONDAY, AS_OF)
        rows = prices.stock[SYMBOL]
        assert rows[0] == (MONDAY, 100.0, 0.0)
        assert rows[1] == (MONDAY + timedelta(days=1), 110.0, 10.0)
        # one third of SYMBOL's +10% on the jump day, nothing on the others
        assert prices.market[MONDAY + timedelta(days=1)] == pytest.approx(0.1 / 3)
        assert prices.market[MONDAY] == 0.0
        assert max(prices.market) == AS_OF
        # the as-of cut: prices of a later session are not read
        cut = await repo.timeline_prices([SYMBOL], MONDAY, MONDAY + timedelta(days=1))
        assert max(cut.market) == MONDAY + timedelta(days=1)
        assert (await repo.timeline_prices([], MONDAY, AS_OF)).stock == {}
        names = await repo.timeline_names([SYMBOL, OTHERS[0], "ZZTL99.TW"], AS_OF)
        assert names == {SYMBOL: NAME, OTHERS[0]: "其他"}
        assert await repo.timeline_names([], AS_OF) == {}


async def test_the_service_gives_the_same_answer_as_the_memory_repository(sessions) -> None:
    memory = MemoryQuantRepository()
    await seed(memory)
    expected = {
        "stock": (await TimelineService(memory).stock(SYMBOL, as_of=AS_OF, days=30)).model_dump(),
        "past": (
            await TimelineService(memory).stock(SYMBOL, as_of=MONDAY + timedelta(days=1), days=30)
        ).model_dump(),
        "list": (await TimelineService(memory).media_first(as_of=AS_OF, days=30)).model_dump(),
    }
    async with sessions() as session:
        repo = PostgresQuantRepository(session)
        await seed(repo)
        service = TimelineService(repo)
        got = {
            "stock": (await service.stock(SYMBOL, as_of=AS_OF, days=30)).model_dump(),
            "past": (
                await service.stock(SYMBOL, as_of=MONDAY + timedelta(days=1), days=30)
            ).model_dump(),
            "list": (await service.media_first(as_of=AS_OF, days=30)).model_dump(),
        }
    assert got == expected
    # and it is the seeded story, not two empty answers
    assert got["stock"]["summary"]["media_first"] == 1
    assert got["list"]["total"] == 1
    assert got["past"]["groups"][0]["media"] and got["stock"]["crowd"]
