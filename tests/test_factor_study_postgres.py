"""Factor study storage against a real PostgreSQL: the same behaviour as the in-memory twin.

Skipped unless ``QUANT_TEST_DATABASE_URL`` points at a migrated, dedicated database.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from quant_signal.domain.factor_study import (
    FactorStudyReport,
    MetricRecord,
    SelectionRecord,
    StudyParams,
)
from quant_signal.infrastructure.db import PostgresQuantRepository
from quant_signal.infrastructure.memory import MemoryQuantRepository

DATABASE_URL = os.environ.get("QUANT_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="QUANT_TEST_DATABASE_URL not set")

VERSION = "zz_study_test"
OTHER = "zz_study_other"
T0 = datetime(2031, 3, 1, 4, 0, tzinfo=UTC)


@pytest.fixture
async def sessions() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(DATABASE_URL)  # type: ignore[arg-type]
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    async with factory() as session:
        await session.execute(
            text("DELETE FROM factor_study_reports WHERE version IN (:a, :b)"),
            {"a": VERSION, "b": OTHER},
        )
        await session.commit()
    await engine.dispose()


def report(n: int, *, version: str = VERSION, as_of: date | None = None) -> FactorStudyReport:
    day = as_of or date(2031, 3, 3) + timedelta(days=n)
    return FactorStudyReport(
        id=uuid4(),
        version=version,
        as_of=day,
        computed_at=T0 + timedelta(minutes=n),
        params=StudyParams(
            step=5,
            lag=1,
            horizons=[5, 20, 60],
            buckets=5,
            min_turnover=2e7,
            top_n=20,
            cost_pct=0.585,
            early_share=0.6,
            first_day=day - timedelta(days=100),
            last_day=day,
            split_day=day - timedelta(days=40),
            sample_dates=20,
        ),
        universe_names=800,
        universe_return_pct={"5": 0.5, "20": 2.0},
        metrics=[
            MetricRecord(
                kind="metric",
                key="ret_20d",
                horizon=20,
                dates=12,
                names=800,
                first_day=day - timedelta(days=100),
                last_day=day,
                ic_mean=0.05,
                ic_ir=None,
                ic_t=None,
                ic_positive_share=0.6,
                ic_early=None,
                ic_late=-0.01,
                bucket_excess_pct=[-1.0, -0.5, 0.0, 0.5, 1.0],
                spread_pct=2.0,
                top_excess_early_pct=None,
                top_excess_late_pct=1.5,
            )
        ],
        presets=[
            SelectionRecord(
                key="potential",
                horizon=20,
                dates=12,
                avg_count=19.5,
                first_day=day - timedelta(days=100),
                last_day=day,
                excess_pct=2.4,
                median_excess_pct=2.0,
                win_share=0.66,
                hit_share=0.6,
                excess_early_pct=1.0,
                excess_late_pct=None,
                worst_excess_pct=-5.0,
                raw_return_pct=3.0,
                independent_dates=4,
                independent_net_excess_pct=None,
                independent_win_share=None,
            )
        ],
    )


async def scenario(repo) -> dict:
    """The same operations on any repository; returns what was observed."""
    assert await repo.latest_factor_study(VERSION) is None
    first, second, third = report(1), report(2), report(3)
    same_day = report(4, as_of=third.as_of)  # same as_of, later computed_at: newer
    other = report(5, version=OTHER)
    seen: dict = {}
    for item in (second, first, other, third):
        await repo.save_factor_study(item)
    latest = await repo.latest_factor_study(VERSION)
    assert latest == third
    seen["latest"] = latest.model_dump(mode="json", exclude={"id"})
    await repo.save_factor_study(same_day)
    assert (await repo.latest_factor_study(VERSION)).id == same_day.id
    with pytest.raises(ValueError):
        await repo.save_factor_study(first)  # the id is taken

    # keep 2 of this version: the oldest two go, and every other version goes with them
    removed = await repo.prune_factor_studies(VERSION, 2)
    seen["removed"] = removed
    assert removed == 3  # first, second and the other version's report
    assert await repo.latest_factor_study(OTHER) is None
    assert (await repo.latest_factor_study(VERSION)).id == same_day.id
    assert await repo.prune_factor_studies(VERSION, 2) == 0
    assert await repo.prune_factor_studies(VERSION, 1) == 1
    assert (await repo.latest_factor_study(VERSION)).id == same_day.id
    return seen


async def test_postgres_and_memory_behave_the_same(sessions) -> None:
    async with sessions() as session:
        postgres = await _observe(PostgresQuantRepository(session))
    memory = await _observe(MemoryQuantRepository())
    assert postgres["latest"] == memory["latest"]
    assert postgres["removed"] == memory["removed"]


async def _observe(repo) -> dict:
    # random ids make ``removed`` the only run-dependent numbers; they are deterministic here
    return await scenario(repo)


async def test_coverage_totals_count_days_with_rows_and_the_newest_fetch(sessions) -> None:
    from quant_signal.domain.models import FetchCoverage

    source = "zz_study_cov"
    entries = [
        FetchCoverage(
            source=source,
            dataset=dataset,
            symbol=symbol,
            period=period,
            status=status,  # type: ignore[arg-type]
            row_count=5 if status == "ok" else 0,
            fetched_at=T0 + timedelta(minutes=minute),
        )
        for dataset, symbol, period, status, minute in [
            ("feed_a", "*", "2031-03-03", "ok", 1),
            ("feed_a", "*", "2031-03-04", "ok", 2),
            ("feed_a", "*", "2031-03-05", "empty", 9),
            ("feed_a", "2330.TW", "2031-03", "ok", 30),  # a per-symbol record is not a day
            ("feed_b", "*", "bf:2031-03-03", "empty", 4),
        ]
    ]
    feeds = [(source, "feed_a"), (source, "feed_b"), (source, "feed_none")]
    try:
        async with sessions() as session:
            pg = PostgresQuantRepository(session)
            await pg.record_fetch_coverage(entries)
            stored = await pg.fetch_coverage_totals(feeds)
        memory = MemoryQuantRepository()
        await memory.record_fetch_coverage(entries)
        expected = {
            "feed_a": (2, T0 + timedelta(minutes=9)),
            "feed_b": (0, T0 + timedelta(minutes=4)),
            "feed_none": (0, None),
        }
        assert stored == expected
        assert await memory.fetch_coverage_totals(feeds) == expected
    finally:
        async with sessions() as session:
            await session.execute(
                text("DELETE FROM fetch_coverage WHERE source = :s"), {"s": source}
            )
            await session.commit()
