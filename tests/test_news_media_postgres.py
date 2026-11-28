"""Media-layer storage and a full ingest cycle against a real PostgreSQL.

Skipped unless ``QUANT_TEST_DATABASE_URL`` points at a migrated, dedicated database.
"""

from __future__ import annotations

import os
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from media_support import NOW, FakeLLM, Transport
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from quant_signal.application.news_matching import headline_hash
from quant_signal.application.news_media import MediaIngestService
from quant_signal.application.news_media_queries import MediaService
from quant_signal.domain.media import FeedNewsItem, FeedState, NewsDaily
from quant_signal.domain.models import MarketStockDay, NewsItem
from quant_signal.infrastructure.db import PostgresQuantRepository
from quant_signal.settings import Settings

DATABASE_URL = os.environ.get("QUANT_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="QUANT_TEST_DATABASE_URL not set")

AS_OF = date(2026, 11, 27)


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
        for table in ("news_feed_items", "news_daily"):
            await session.execute(text(f"DELETE FROM {table} WHERE symbol LIKE 'ZZ%'"))
        await session.execute(
            text(
                "DELETE FROM news_feed_state WHERE url LIKE 'https://zz.test/%' "
                "OR url = 'https://news.ltn.com.tw/rss/business.xml'"
            )
        )
        await session.execute(text("DELETE FROM news_items WHERE url LIKE 'https://zz.test/%'"))
        await session.execute(text("DELETE FROM instruments WHERE symbol LIKE 'ZZ%'"))
        await session.execute(text("DELETE FROM market_stock_daily WHERE symbol LIKE 'ZZ%'"))
        await session.commit()


def feed_item(symbol: str, n: int, *, label=None, at=None, source="rss:zz.test") -> FeedNewsItem:
    moment = datetime(2026, 11, 27, 1, tzinfo=UTC) + timedelta(minutes=n)
    return FeedNewsItem(
        symbol=symbol,
        headline=f"測試新聞{n}",
        headline_hash=f"zz{n:04d}",
        url=f"https://zz.test/{n}",
        source=source,
        published_at=moment,
        sentiment_label=label,
        sentiment_score={"bullish": 0.5, None: None}.get(label),
        available_at=at or moment + timedelta(hours=1),
        classified_at=(at or moment) if label else None,
    )


async def test_feed_rows_upsert_label_and_read_as_of(sessions) -> None:
    symbol = f"ZZ{uuid4().hex[:6].upper()}.TW"
    async with sessions() as session:
        repo = PostgresQuantRepository(session)
        assert await repo.upsert_feed_news([feed_item(symbol, n) for n in range(5)]) == 5
        # a repeat inserts nothing and never moves available_at
        again = feed_item(symbol, 1).model_copy(
            update={"available_at": datetime(2030, 1, 1, tzinfo=UTC)}
        )
        assert await repo.upsert_feed_news([again]) == 0
        pending = await repo.feed_news_unclassified(datetime(2026, 1, 1, tzinfo=UTC), 10)
        assert [i.headline_hash for i in pending] == [f"zz{n:04d}" for n in range(5)]
        changed = await repo.label_feed_news(
            {"zz0001": ("bullish", 0.5)}, datetime(2026, 11, 28, tzinfo=UTC)
        )
        assert [s for s, _ in changed] == [symbol]
        assert await repo.count_news_classified_since(datetime(2026, 11, 28, tzinfo=UTC)) == 1
        rows = await repo.media_raw_rows(
            start=datetime(2026, 11, 27, tzinfo=UTC),
            end=datetime(2026, 11, 28, tzinfo=UTC),
            symbols=[symbol],
        )
        assert len(rows) == 5 and {r.label for r in rows} == {None, "bullish"}
        known = await repo.media_raw_rows(
            start=datetime(2026, 11, 27, tzinfo=UTC),
            end=datetime(2026, 11, 28, tzinfo=UTC),
            symbols=[symbol],
            known_before=datetime(2026, 11, 27, 2, 3, tzinfo=UTC),
        )
        assert len(known) == 3 and {r.label for r in known} == {None}  # label came later
        hits = await repo.feed_news_by_hash(["zz0001", "zz0002"], datetime(2026, 1, 1, tzinfo=UTC))
        assert {(h[2], h[3]) for h in hits} == {("zz0001", "bullish"), ("zz0002", None)}


async def test_union_of_search_rows_and_feed_rows_with_instruments(sessions) -> None:
    symbol = f"ZZ{uuid4().hex[:6].upper()}.TW"
    async with sessions() as session:
        repo = PostgresQuantRepository(session)
        await session.execute(
            text("INSERT INTO instruments (id, symbol, name, market) VALUES (:i, :s, 'ZZ', 'TW')"),
            {"i": uuid4(), "s": symbol},
        )
        await session.commit()
        old = datetime(2026, 11, 27, 2, tzinfo=UTC)
        await repo.upsert_news_items(
            [
                NewsItem(
                    symbol=symbol,
                    headline="測試新聞0 - 經濟日報",
                    url="https://zz.test/search",
                    source="google_news_rss",
                    published_at=old,
                    retrieved_at=old,
                    available_at=old,
                )
            ]
        )
        same_story = feed_item(symbol, 0).model_copy(
            update={"headline_hash": headline_hash("測試新聞0")}
        )
        await repo.upsert_feed_news([same_story])
        backlog = await repo.news_items_unclassified(datetime(2026, 1, 1, tzinfo=UTC), 10)
        assert [i.headline for i in backlog if i.symbol == symbol] == ["測試新聞0 - 經濟日報"]
        rows = await repo.media_raw_rows(
            start=datetime(2026, 11, 27, tzinfo=UTC),
            end=datetime(2026, 11, 28, tzinfo=UTC),
            symbols=[symbol],
        )
        assert {r.source for r in rows} == {"google_news_rss", "rss:zz.test"}
        hashes = {r.headline_hash for r in rows}
        assert len(hashes) == 1  # the same story through both paths is one headline


async def test_daily_revisions_as_of_reads_and_collection_days(sessions) -> None:
    symbol = f"ZZ{uuid4().hex[:6].upper()}.TW"
    day = date(2026, 11, 27)

    def rev(n: int, count: int, at: datetime) -> NewsDaily:
        return NewsDaily(
            symbol=symbol,
            day=day,
            revision=n,
            count=count,
            bullish=0,
            neutral=count,
            bearish=0,
            unclassified=0,
            sources=1,
            source_keys="rss:zz.test",
            available_at=at,
        )

    async with sessions() as session:
        repo = PostgresQuantRepository(session)
        first, second = (
            datetime(2026, 11, 27, 10, tzinfo=UTC),
            datetime(2026, 11, 28, 10, tzinfo=UTC),
        )
        assert await repo.append_news_daily([rev(1, 1, first), rev(2, 2, second)]) == 2
        assert await repo.append_news_daily([rev(2, 9, second)]) == 0  # revisions never rewrite
        latest = await repo.news_daily_latest([day], [symbol])
        assert latest[(symbol, day)].revision == 2 and latest[(symbol, day)].count == 2
        friday = await repo.news_daily_as_of(day, day, datetime(2026, 11, 28, tzinfo=UTC), [symbol])
        assert [(r.revision, r.count) for r in friday] == [(1, 1)]
        sunday = await repo.news_daily_as_of(day, day, datetime(2026, 11, 29, tzinfo=UTC), [symbol])
        assert [(r.revision, r.count) for r in sunday] == [(2, 2)]
        assert await repo.news_daily_as_of(day, day, first, [symbol]) == []
        days = await repo.news_daily_collection_days(day, day, datetime(2026, 11, 29, tzinfo=UTC))
        assert day in days


async def test_feed_state_names_counts_and_purge(sessions) -> None:
    symbol = f"ZZ{uuid4().hex[:6].upper()}.TW"
    async with sessions() as session:
        repo = PostgresQuantRepository(session)
        state = FeedState(
            url="https://zz.test/feed.xml",
            source="rss:zz.test",
            last_status="blocked",
            last_http=403,
            blocked_until=datetime(2026, 11, 29, 6, tzinfo=UTC),
            etag='"a"',
            requests_day=date(2026, 11, 29),
            requests_count=3,
        )
        await repo.save_feed_state(state)
        await repo.save_feed_state(state.model_copy(update={"requests_count": 4}))
        saved = [s for s in await repo.feed_states() if s.url == state.url]
        assert len(saved) == 1 and saved[0].requests_count == 4 and saved[0].etag == '"a"'
        await repo.upsert_market_stock_days(
            [
                MarketStockDay(
                    symbol=symbol,
                    name="測試公司",
                    market="TW",
                    trading_date=date(2026, 11, 27),
                    open=1,
                    high=1,
                    low=1,
                    close=1,
                    volume=1,
                    turnover_value=1,
                    available_at=datetime(2026, 11, 27, 9, tzinfo=UTC),
                    source="test",
                )
            ]
        )
        assert (await repo.news_universe_names())[symbol] == "測試公司"
        await repo.upsert_feed_news(
            [feed_item(symbol, 1), feed_item(symbol, 2, source="rss:zz2.test")]
        )
        counts = await repo.feed_news_counts(
            datetime(2026, 11, 27, tzinfo=UTC), datetime(2026, 11, 28, tzinfo=UTC)
        )
        assert counts["rss:zz.test"] >= 1 and counts["rss:zz2.test"] >= 1
        removed = await repo.purge_news_before(datetime(2026, 12, 1, tzinfo=UTC))
        assert removed["news_feed_items"] >= 2


async def test_a_full_cycle_runs_on_postgres_and_as_of_reads_hold(sessions) -> None:
    suffix = uuid4().hex[:5].upper()
    symbol = f"ZZ{suffix}.TW"
    cjk = "甲乙丙丁戊己庚辛壬癸子丑寅卯辰巳"
    name = "測" + "".join(cjk[int(ch, 16)] for ch in suffix[:3].lower().replace("g", "0")) + "科技"
    async with sessions() as setup:
        repo = PostgresQuantRepository(setup)
        await repo.upsert_market_stock_days(
            [
                MarketStockDay(
                    symbol=symbol,
                    name=name,
                    market="TW",
                    trading_date=date(2026, 11, 27),
                    open=1,
                    high=1,
                    low=1,
                    close=1,
                    volume=1,
                    turnover_value=1,
                    available_at=datetime(2026, 11, 27, 9, tzinfo=UTC),
                    source="test",
                )
            ]
        )
    published = NOW - timedelta(hours=3)
    feed = (
        '<?xml version="1.0"?><rss version="2.0"><channel><link>https://zz.test/</link>'
        f"<item><title>{name}法說會 營收創高</title><link>https://zz.test/a</link>"
        f"<pubDate>{published.strftime('%a, %d %b %Y %H:%M:%S GMT')}</pubDate></item>"
        "</channel></rss>"
    )
    transport = Transport({"https://news.ltn.com.tw/rss/business.xml": feed})

    @asynccontextmanager
    async def scope() -> AsyncIterator[PostgresQuantRepository]:
        async with sessions() as session:
            yield PostgresQuantRepository(session)

    async def no_sleep(_: float) -> None:
        return None

    service = MediaIngestService(
        scope,
        FakeLLM(),
        transport.provider(),
        Settings(_env_file=None, news_default_feeds="https://news.ltn.com.tw/rss/business.xml"),
        sleep=no_sleep,
    )
    report = await service.run_cycle(NOW)
    assert report.stored == 1 and report.classified == 1 and report.revisions >= 1
    async with sessions() as session:
        media = await MediaService(
            PostgresQuantRepository(session), now=NOW + timedelta(hours=1)
        ).stock(symbol, as_of=date(2026, 11, 29), days=7)
        assert media.today.count == 1 and media.today.bullish == 1 and media.coverage == "feeds"
        assert [h.label for h in media.headlines] == ["bullish"]
        saturday = await MediaService(PostgresQuantRepository(session)).stock(
            symbol, as_of=date(2026, 11, 27), days=7
        )
        assert saturday.today.count == 0 and saturday.headlines == []  # fetched on the 29th


async def test_market_read_is_fast_at_a_realistic_row_count(sessions) -> None:
    """~2,000 symbols x 30 days (60k aggregate rows) read market-wide in a fraction of a
    second; the bound is deliberately loose, the measured number is in the report."""
    rows = []
    for number in range(2000):
        symbol = f"ZZ{number:05d}.TW"
        for offset in range(30):
            day = AS_OF - timedelta(days=offset)
            rows.append(
                NewsDaily(
                    symbol=symbol,
                    day=day,
                    revision=1,
                    count=1 + number % 5,
                    bullish=number % 3,
                    neutral=1,
                    bearish=0,
                    unclassified=0,
                    sources=1,
                    source_keys="rss:zz.test",
                    available_at=datetime.combine(day, datetime.min.time(), UTC)
                    + timedelta(hours=12),
                )
            )
    async with sessions() as session:
        repo = PostgresQuantRepository(session)
        for offset in range(0, len(rows), 5000):
            await repo.append_news_daily(rows[offset : offset + 5000])
        started = time.perf_counter()
        market = await MediaService(repo).market(as_of=AS_OF, limit=10)
        elapsed = time.perf_counter() - started
        assert len(market.most_covered) == 10
        assert elapsed < 5.0, f"market media took {elapsed:.2f}s"
        started = time.perf_counter()
        await MediaService(repo).stock("ZZ00007.TW", as_of=AS_OF, days=30)
        assert time.perf_counter() - started < 1.0


async def test_classify_failures_coverage_starts_and_a_purge_that_spares_news_items(
    sessions,
) -> None:
    symbol = f"ZZ{uuid4().hex[:6].upper()}.TW"
    async with sessions() as session:
        repo = PostgresQuantRepository(session)
        await session.execute(
            text("INSERT INTO instruments (id, symbol, name, market) VALUES (:i, :s, 'ZZ', 'TW')"),
            {"i": uuid4(), "s": symbol},
        )
        await session.commit()
        await repo.upsert_feed_news([feed_item(symbol, n) for n in range(4)])
        since = datetime(2026, 11, 1, tzinfo=UTC)
        for _ in range(3):
            await repo.note_feed_classify_failures(["zz0000", "zz0001"])
        await repo.note_feed_classify_failures(["zz0002"])
        backlog = [r for r in await repo.feed_news_unclassified(since, 2) if r.symbol == symbol]
        # the two given-up rows are skipped in SQL, so the limit of 2 still finds 2 and 3
        assert [r.headline_hash for r in backlog] == ["zz0002", "zz0003"]
        assert backlog[0].classify_failures == 1
        old = datetime(2026, 1, 5, 2, tzinfo=UTC)
        item = NewsItem(
            symbol=symbol,
            headline="測試舊新聞",
            url="https://zz.test/old-search",
            source="google_news_rss",
            published_at=old,
            retrieved_at=old,
            available_at=old,
        )
        await repo.upsert_news_items([item])
        for _ in range(3):
            await repo.note_news_item_classify_failures([(symbol, item.url, item.source)])
        assert all(
            i.url != item.url
            for i in await repo.news_items_unclassified(datetime(2026, 1, 1, tzinfo=UTC), 500)
        )
        started = await repo.news_search_started(datetime(2027, 1, 1, tzinfo=UTC), [symbol])
        assert started == {symbol: old}
        assert await repo.news_search_started(old, [symbol]) == {}
        first = datetime(2026, 11, 20, 2, tzinfo=UTC)
        await repo.save_feed_state(
            FeedState(
                url="https://zz.test/first.xml",
                source="rss:zz.test",
                first_ok_at=first,
                error_streak=2,
                retry_after=first + timedelta(hours=1),
            )
        )
        found = await repo.news_feed_first_ok(first + timedelta(seconds=1))
        assert found is not None and found <= first
        assert [s for s in await repo.feed_states() if s.url.endswith("first.xml")][
            0
        ].error_streak == 2
        removed = await repo.purge_news_before(datetime(2026, 12, 1, tzinfo=UTC))
        assert set(removed) == {"news_feed_items"}
        assert [i.url for i in await repo.list_news_items(symbol)] == [item.url]
