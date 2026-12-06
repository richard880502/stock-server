"""The SQL aggregation behind the weekly sector flow, on real Postgres.

Skipped unless ``QUANT_TEST_DATABASE_URL`` points at a database migrated to head. The rows
use ``ZZSF`` symbols and dates moved seven years back, so they cannot meet real data; the
in-memory twin (plain Python) is the reference the SQL answers are compared against.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from datetime import date, timedelta

import pytest
from sector_flow_support import (
    DAILY_MARKET_TURNOVER,
    NOW,
    calendar,
    holdings,
    industries,
    monday_of,
    sessions,
    stock_rows,
)
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import quant_signal.application.sector_flow as sector_flow
from quant_signal.application.sector_flow import SectorFlowService
from quant_signal.infrastructure.db.repository import PostgresQuantRepository
from quant_signal.infrastructure.memory import MemoryQuantRepository

DATABASE_URL = os.environ.get("QUANT_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="QUANT_TEST_DATABASE_URL not set")

PREFIX = "ZZSF"
SHIFT = timedelta(weeks=-364)
LATER = NOW + SHIFT
FIRST_WEEK = monday_of(sessions(SHIFT)[0])


async def _wipe(session: AsyncSession) -> None:
    for table in ("market_stock_daily", "market_industries", "shareholding_distribution_weekly"):
        await session.execute(text(f"DELETE FROM {table} WHERE symbol LIKE '{PREFIX}%'"))
    await session.commit()


@pytest.fixture
async def stores() -> AsyncIterator[tuple[PostgresQuantRepository, MemoryQuantRepository]]:
    engine = create_async_engine(DATABASE_URL)  # type: ignore[arg-type]
    factory = async_sessionmaker(engine, expire_on_commit=False)
    memory = MemoryQuantRepository()
    async with factory() as session:
        await _wipe(session)
        postgres = PostgresQuantRepository(session)
        for repo in (postgres, memory):
            await repo.upsert_market_stock_days(stock_rows(shift=SHIFT, prefix=PREFIX))
            await repo.upsert_market_industries(industries(PREFIX))
            await repo.upsert_shareholding_distribution(holdings(SHIFT, PREFIX))
        sector_flow._overview_cache.clear()
        sector_flow._detail_cache.clear()
        yield postgres, memory
        await _wipe(session)
    await engine.dispose()


def _same(left, right) -> None:
    assert len(left) == len(right)
    for a, b in zip(left, right, strict=True):
        assert type(a) is type(b)
        for x, y in zip(a, b, strict=True):
            if isinstance(x, float) or isinstance(y, float):
                assert x == pytest.approx(y, rel=1e-9, abs=1e-9)
            else:
                assert x == y


async def test_sql_aggregates_equal_the_python_reference(stores) -> None:
    postgres, memory = stores
    start, end = FIRST_WEEK, LATER.date()
    args = {"start": start, "end": None, "known_by": LATER}

    _same(await postgres.sector_flow_market(**args), await memory.sector_flow_market(**args))
    pg_groups = await postgres.sector_flow_groups(**args)
    _same(pg_groups, await memory.sector_flow_groups(**args))
    assert {row.code for row in pg_groups} == {"24", "14", "01"}  # the unclassified name is out
    _same(
        await postgres.sector_flow_concentration(**args),
        await memory.sector_flow_concentration(**args),
    )
    assert (
        await postgres.sector_flow_classification_date()
        == await memory.sector_flow_classification_date()
        == date(2026, 10, 1)
    )
    pg_holders = await postgres.sector_flow_holders(**args)
    mem_holders = await memory.sector_flow_holders(**args)
    assert pg_holders.weeks_available == mem_holders.weeks_available == 2
    _same(pg_holders.groups, mem_holders.groups)
    for code in ("24", "14", "01", "77"):
        _same(
            sorted(await postgres.sector_flow_stocks(code=code, **args)),
            sorted(await memory.sector_flow_stocks(code=code, **args)),
        )
    assert await postgres.sector_flow_weeks(
        end=end, known_by=LATER, limit=4
    ) == await memory.sector_flow_weeks(end=end, known_by=LATER, limit=4)
    assert end >= FIRST_WEEK


async def test_week_buckets_and_a_hand_summed_cell(stores) -> None:
    postgres, _ = stores
    weeks = await postgres.sector_flow_weeks(end=None, known_by=LATER, limit=20)
    assert weeks == sorted(weeks, reverse=True) and len(weeks) == 9  # ISO weeks, newest first
    assert all(week.weekday() == 0 for week in weeks)

    market = await postgres.sector_flow_market(start=FIRST_WEEK, end=None, known_by=LATER)
    holiday = next(row for row in market if row.week_start == FIRST_WEEK + timedelta(weeks=3))
    assert len(holiday.sessions) == 4  # the holiday week keeps only its real sessions
    assert holiday.tw_sessions == holiday.sessions and holiday.two_sessions == holiday.sessions
    assert holiday.turnover_value == pytest.approx(4 * DAILY_MARKET_TURNOVER)
    assert holiday.unclassified_turnover == pytest.approx(4 * 1e8)

    groups = await postgres.sector_flow_groups(start=FIRST_WEEK, end=None, known_by=LATER)
    cell = next(row for row in groups if row.code == "24" and row.week_start == holiday.week_start)
    days = sessions(SHIFT)
    week_days = [d for d in days if monday_of(d) == holiday.week_start]
    expected = sum(5_250_000 * 100 * 1.01 ** (days.index(d) + 1) for d in week_days)
    assert cell.total_net_value == pytest.approx(expected)
    assert cell.turnover_value == pytest.approx(4 * 4e9)
    assert cell.return_equal_pct == pytest.approx((1.01**4 - 1) * 100)


async def test_point_in_time_cut_off_in_sql(stores) -> None:
    postgres, _ = stores
    cutoff = sessions(SHIFT)[10]
    early = LATER.replace(year=cutoff.year, month=cutoff.month, day=cutoff.day, hour=0)
    # Rows are released at 10:00 UTC of their session: at 00:00 that day they are not known yet.
    weeks = await postgres.sector_flow_weeks(end=None, known_by=early, limit=20)
    market = await postgres.sector_flow_market(start=FIRST_WEEK, end=None, known_by=early)
    assert max(max(row.sessions) for row in market) < cutoff
    assert weeks[0] == market[-1].week_start


async def test_service_answers_agree_between_the_stores(stores) -> None:
    postgres, memory = stores
    session = calendar(SHIFT)
    from_pg = await SectorFlowService(postgres, clock=lambda: LATER, is_session=session).overview(
        weeks=8
    )
    sector_flow._overview_cache.clear()
    from_mem = await SectorFlowService(memory, clock=lambda: LATER, is_session=session).overview(
        weeks=8
    )

    assert _dump_equal(from_pg, from_mem)
    assert from_pg.weeks[-1].partial and from_pg.inflow_codes == ["24"]
    for index, week in enumerate(from_pg.weeks):
        total = sum(g.cells[index].turnover_share for g in from_pg.groups)
        assert total + week.unclassified_share == pytest.approx(1.0)


def _dump_equal(left, right) -> bool:
    def walk(a, b) -> bool:
        if isinstance(a, dict):
            return a.keys() == b.keys() and all(walk(a[k], b[k]) for k in a)
        if isinstance(a, list):
            return len(a) == len(b) and all(walk(x, y) for x, y in zip(a, b, strict=True))
        if isinstance(a, float) and b is not None:
            return a == pytest.approx(b, rel=1e-9, abs=1e-9)
        return a == b

    ignore = {"backfill_pending"}
    return walk(left.model_dump(exclude=ignore), right.model_dump(exclude=ignore))
