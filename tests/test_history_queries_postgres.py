"""The reads that must not grow with the stored history, against a real PostgreSQL.

Each one is compared with the in-memory repository (which scans everything) on the same
rows. Skipped unless ``QUANT_TEST_DATABASE_URL`` points at a migrated, dedicated database.
Rows use dates in 1995 and symbols ``ZQ*``, and are removed afterwards.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from quant_signal.domain.models import ForeignHolding, MarketStockDay
from quant_signal.domain.short_data import DayTradeDay, ShortLendingDay
from quant_signal.infrastructure.db import PostgresQuantRepository
from quant_signal.infrastructure.memory import MemoryQuantRepository

DATABASE_URL = os.environ.get("QUANT_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="QUANT_TEST_DATABASE_URL not set")

TAIPEI = ZoneInfo("Asia/Taipei")
D1, D2, D3, D4 = (date(1995, 3, day) for day in (6, 7, 8, 9))
SOURCE = "ZZhistory"


def at(day: date, hour: int = 23) -> datetime:
    return datetime.combine(day, time(hour), TAIPEI)


@pytest.fixture
async def repos() -> AsyncIterator[tuple[PostgresQuantRepository, MemoryQuantRepository]]:
    engine = create_async_engine(DATABASE_URL)  # type: ignore[arg-type]
    async with AsyncSession(engine, expire_on_commit=False) as session:

        async def clean() -> None:
            for table in (
                "market_stock_daily",
                "foreign_holding_daily",
                "short_lending_daily",
                "day_trade_daily",
            ):
                await session.execute(text(f"DELETE FROM {table} WHERE symbol LIKE 'ZQ%'"))
            await session.commit()

        await clean()
        yield PostgresQuantRepository(session), MemoryQuantRepository()
        await session.rollback()
        await clean()
    await engine.dispose()


def quote(symbol: str, market: str, day: date, foreign_net: int | None) -> MarketStockDay:
    return MarketStockDay(
        symbol=symbol,
        name=symbol,
        market=market,
        trading_date=day,
        open=1,
        high=1,
        low=1,
        close=1,
        volume=1,
        turnover_value=1,
        change=0,
        foreign_net=foreign_net,
        available_at=at(day, 18),
        source=SOURCE,
    )


async def test_market_flow_through_is_the_newest_reported_day_per_market(repos) -> None:
    rows = [
        quote("ZQ01.TW", "TW", D1, 5),
        quote("ZQ02.TW", "TW", D2, 0),  # zero is a published report
        quote("ZQ01.TW", "TW", D3, None),  # not published yet
        quote("ZQ01.TW", "TW", D4, 7),
        quote("ZQ03.TWO", "TWO", D1, 3),
        quote("ZQ03.TWO", "TWO", D3, None),
    ]
    for repo in repos:
        await repo.upsert_market_stock_days(rows)
    postgres, memory = repos
    for end in (date(1995, 1, 1), D1, D2, D3, D4):
        assert await postgres.market_flow_through(end) == await memory.market_flow_through(end)
    assert await postgres.market_flow_through(D3) == {"TW": D2, "TWO": D1}


def holding(symbol: str, day: date, shares: int, *, known: datetime | None = None, source=SOURCE):
    return ForeignHolding(
        symbol=symbol,
        trading_date=day,
        shares_outstanding=shares,
        foreign_shares=1,
        foreign_holding_pct=1.0,
        source=source,
        available_at=known or at(day, 21),
    )


async def test_latest_foreign_holdings_per_symbol_at_a_past_cutoff(repos) -> None:
    rows = [
        holding("ZQ01.TW", D1, 1),
        holding("ZQ01.TW", D2, 2, known=at(D2, 21)),
        holding("ZQ01.TW", D2, 3, known=at(D2, 22), source="ZZhistory2"),
        holding("ZQ01.TW", D4, 4),
        holding("ZQ02.TWO", D1, 5),  # stopped reporting: still its newest row
        holding("ZQ03.TW", D4, 6),  # first row after the earlier cutoffs
    ]
    for repo in repos:
        await repo.upsert_foreign_holding(rows)
    postgres, memory = repos
    for cutoff in (at(D1, 20), at(D1), at(D2, 21), at(D2), at(D3), at(D4)):
        found, expected = [
            {s: v for s, v in (await r.latest_foreign_holdings(cutoff)).items() if s[:2] == "ZQ"}
            for r in (postgres, memory)
        ]
        assert found == expected
        assert list(found) == list(expected)
    newest = await postgres.latest_foreign_holdings(at(D3))
    assert newest["ZQ01.TW"].shares_outstanding == 3
    assert newest["ZQ02.TWO"].shares_outstanding == 5 and "ZQ03.TW" not in newest


async def test_short_data_reads_stop_at_the_cutoff(repos) -> None:
    def sbl(symbol: str, day: date, balance: int, known: datetime | None = None):
        return ShortLendingDay(
            symbol=symbol,
            trading_date=day,
            source=SOURCE,
            sbl_balance=balance,
            available_at=known or at(day),
        )

    def day_trade(symbol: str, day: date, published: date):
        return DayTradeDay(
            symbol=symbol,
            trading_date=day,
            source=SOURCE,
            day_trade_volume=1,
            available_at=at(published),
        )

    for repo in repos:
        await repo.upsert_short_lending([sbl("ZQ01.TW", D1, 1), sbl("ZQ02.TW", D1, 2)])
        await repo.upsert_short_lending([sbl("ZQ01.TW", D2, 3), sbl("ZQ01.TW", D4, 4)])
        await repo.upsert_short_lending([sbl("ZQ01.TW", D1, 9, at(D3))])  # a correction
        await repo.upsert_day_trade(
            [day_trade("ZQ01.TW", D1, D3), day_trade("ZQ01.TW", D2, D4)]
        )
    postgres, memory = repos

    def ordered(rows):
        return sorted(rows, key=lambda r: (r.symbol, r.trading_date))

    for cutoff in (at(D1), at(D2), at(D3), at(D4)):
        for kind in ("sbl", "daytrade"):
            assert await postgres.sd_latest_date(kind, cutoff) == await memory.sd_latest_date(
                kind, cutoff
            )
        for symbol in (None, "ZQ01.TW"):
            for name in ("sd_sbl_rows", "sd_day_trade_rows"):
                found, expected = [
                    ordered(await getattr(r, name)(D1, cutoff, symbol)) for r in (postgres, memory)
                ]
                assert found == expected
    assert await postgres.sd_latest_date("sbl", at(D3)) == D2
    assert await postgres.sd_latest_date("daytrade", at(D2)) is None
    assert [r.sbl_balance for r in ordered(await postgres.sd_sbl_rows(D1, at(D3)))] == [9, 3, 2]
