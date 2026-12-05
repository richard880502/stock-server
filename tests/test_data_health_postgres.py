"""The data-health queries against a real PostgreSQL: grouped counts per day and period,
Taipei-day bucketing of timestamps, closure detection, and a statement count that does not
grow with the window.

Skipped unless ``QUANT_TEST_DATABASE_URL`` points at a migrated, dedicated database. Rows use
dates in 2031 and are removed afterwards.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from datetime import date, datetime, time, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from quant_signal.application.data_health import DataHealthService
from quant_signal.application.data_health_catalogue import BY_KEY, DATASETS
from quant_signal.infrastructure.db import PostgresQuantRepository

DATABASE_URL = os.environ.get("QUANT_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="QUANT_TEST_DATABASE_URL not set")

TAIPEI = ZoneInfo("Asia/Taipei")
MON = date(2031, 3, 3)  # a Monday
TAG = "ZZhealth"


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
        for statement in (
            "DELETE FROM market_stock_daily WHERE source = 'ZZhealth'",
            "DELETE FROM valuation_daily WHERE source = 'ZZhealth'",
            "DELETE FROM monthly_revenue WHERE source = 'ZZhealth'",
            "DELETE FROM quarterly_financials WHERE source = 'ZZhealth'",
            "DELETE FROM news_feed_items WHERE source = 'ZZhealth'",
            "DELETE FROM social_runs WHERE source = 'ptt_stock' AND slot LIKE '2031-%'",
            "DELETE FROM social_state WHERE source = 'ptt_stock'",
            "DELETE FROM news_feed_state WHERE source = 'ZZhealth'",
            "DELETE FROM fetch_coverage WHERE source IN ('ZZhealth', 'twse_official', "
            "'tpex_official', 'taifex_derivatives') AND period LIKE '2031-%'",
            "DELETE FROM sync_jobs WHERE symbol LIKE 'ZZH%'",
        ):
            await session.execute(text(statement))
        await session.commit()


def stamp(day: date, hour: int = 12) -> datetime:
    return datetime.combine(day, time(hour), TAIPEI)


async def seed(factory) -> None:
    async with factory() as session:
        # market_stock_daily: Mon 3 rows, Tue 1 row (partial), Wed none; flows stored as 0 on Tue
        for day, count in ((MON, 3), (MON + timedelta(days=1), 1)):
            for index in range(count):
                await session.execute(
                    text(
                        "INSERT INTO market_stock_daily (symbol, trading_date, source, name,"
                        " market, open, high, low, close, volume, turnover_value, available_at,"
                        " total_net) VALUES (:s, :d, 'ZZhealth', 'n', 'TW', 1, 1, 1, 1, 1, 1,"
                        " :a, :flow)"
                    ),
                    {"s": f"ZZ{index}", "d": day, "a": stamp(day), "flow": 0 if day != MON else 5},
                )
        # feed articles: one at 23:30 Taipei Monday (= Monday 15:30 UTC) and one at 00:30 Tuesday
        for moment in (stamp(MON, 23).replace(minute=30), stamp(MON + timedelta(days=1), 0)):
            await session.execute(
                text(
                    "INSERT INTO news_feed_items (symbol, headline, headline_hash, url, source,"
                    " published_at, available_at) VALUES ('ZZ', 'h', :h, :u, 'ZZhealth', :m, :m)"
                ),
                {"h": uuid4().hex, "u": uuid4().hex, "m": moment},
            )
        # monthly revenue: two periods, revisions of one company must count once
        for period, revision in (("2031-01", 1), ("2031-01", 2), ("2031-02", 1)):
            await session.execute(
                text(
                    "INSERT INTO monthly_revenue (symbol, period, revision, revenue, source,"
                    " available_at) VALUES ('ZZ1', :p, :r, 1, 'ZZhealth', now())"
                ),
                {"p": period, "r": revision},
            )
        await session.execute(
            text(
                "INSERT INTO quarterly_financials (symbol, fiscal_year, fiscal_quarter, revision,"
                " statement_kind, cumulative, source, available_at) VALUES"
                " ('ZZ1', 2030, 3, 1, 'a', false, 'ZZhealth', now()),"
                " ('ZZ2', 2030, 3, 1, 'a', false, 'ZZhealth', now())"
            )
        )
        # PTT runs: Monday one ok, one blocked; Tuesday a failure
        runs = (
            (MON, "2031-03-03@09:40", True, False, 40),
            (MON, "2031-03-03@13:50", False, True, 2),
            (MON + timedelta(days=1), "2031-03-04@09:40", False, False, 7),
        )
        for day, slot, ok, blocked, requests in runs:
            await session.execute(
                text(
                    "INSERT INTO social_runs (source, slot, started_at, finished_at, ok, pages,"
                    " new_posts, matched, requests, blocked) VALUES ('ptt_stock', :slot, :t, :t,"
                    " :ok, 1, 0, 0, :n, :b)"
                ),
                {"slot": slot, "t": stamp(day, 10), "ok": ok, "n": requests, "b": blocked},
            )
        await session.execute(
            text(
                "INSERT INTO social_state (source, blocked_until, updated_at)"
                " VALUES ('ptt_stock', :until, now())"
            ),
            {"until": stamp(MON + timedelta(days=2), 1)},
        )
        await session.execute(
            text(
                "INSERT INTO news_feed_state (url, source, last_items, requests_count,"
                " requests_day, last_status, error_streak) VALUES ('ZZ-feed', 'ZZhealth', 0, 12,"
                " :d, 'ok', 0)"
            ),
            {"d": MON},
        )
        # closure detection: both exchanges empty after the day, futures exchange silent on
        # Tuesday; on Monday the futures exchange published, so it is not a closure
        for day in (MON, MON + timedelta(days=1)):
            for source, symbol in (("twse_official", "TW"), ("tpex_official", "TWO")):
                await session.execute(
                    text(
                        "INSERT INTO fetch_coverage (source, dataset, symbol, period, status,"
                        " row_count, fetched_at) VALUES (:s, 'market_stock_day', :y, :p, 'empty',"
                        " 0, :f) ON CONFLICT DO NOTHING"
                    ),
                    {
                        "s": source,
                        "y": symbol,
                        "p": day.isoformat(),
                        "f": stamp(day + timedelta(days=1), 3),
                    },
                )
        await session.execute(
            text(
                "INSERT INTO fetch_coverage (source, dataset, symbol, period, status, row_count,"
                " fetched_at) VALUES ('taifex_derivatives', 'futures_institutional', '*', :p,"
                " 'ok', 9, now()) ON CONFLICT DO NOTHING"
            ),
            {"p": MON.isoformat()},
        )
        await session.commit()


async def test_daily_counts_are_grouped_per_day_with_the_catalogue_rules(sessions) -> None:
    await seed(sessions)
    keys = ("market_prices", "market_flows", "news_feeds", "ptt_stock", "valuation")
    measures = {key: BY_KEY[key].measure for key in keys}
    async with sessions() as session:
        series = await PostgresQuantRepository(session).health_daily_counts(
            measures, MON - timedelta(days=3), MON + timedelta(days=3)
        )
    tue = MON + timedelta(days=1)
    assert series["market_prices"].counts == {MON: 3, tue: 1}
    # flows are only counted where the figure is not zero
    assert series["market_flows"].counts == {MON: 3}
    # a timestamp is bucketed by Taipei day: 23:30 Monday stays Monday, 00:30 is Tuesday
    assert series["news_feeds"].counts == {MON: 1, tue: 1}
    # only the successful PTT runs count
    assert series["ptt_stock"].counts == {MON: 1}
    # no rows in the window: the table's own edges are reported instead
    assert series["valuation"].counts == {}


async def test_an_empty_window_still_reports_when_the_dataset_last_had_rows(sessions) -> None:
    await seed(sessions)
    async with sessions() as session:
        series = await PostgresQuantRepository(session).health_daily_counts(
            {"market_prices": BY_KEY["market_prices"].measure}, date(2031, 6, 1), date(2031, 6, 30)
        )
    result = series["market_prices"]
    assert result.counts == {} and result.latest_any is not None
    assert result.latest_any >= MON and result.earliest_any is not None


async def test_period_counts_count_each_company_once(sessions) -> None:
    await seed(sessions)
    keys = ("monthly_revenue", "quarterly_financials")
    async with sessions() as session:
        periods = await PostgresQuantRepository(session).health_period_counts(
            {key: BY_KEY[key].measure for key in keys}
        )
    assert periods["monthly_revenue"]["2031-01"] == 1  # two revisions, one company
    assert periods["monthly_revenue"]["2031-02"] == 1
    assert periods["quarterly_financials"]["2030Q3"] == 2


async def test_closure_needs_both_exchanges_empty_and_the_futures_exchange_silent(sessions) -> None:
    await seed(sessions)
    async with sessions() as session:
        closed = await PostgresQuantRepository(session).health_closed_days(
            MON - timedelta(days=1), MON + timedelta(days=3)
        )
    assert closed == {MON + timedelta(days=1)}


async def test_source_facts(sessions) -> None:
    await seed(sessions)
    async with sessions() as session:
        facts = await PostgresQuantRepository(session).health_source_facts(
            MON - timedelta(days=1), MON + timedelta(days=2), MON + timedelta(days=2)
        )
    monday = facts.ptt[MON]
    assert (monday.runs, monday.requests, monday.blocked) == (2, 42, 1)
    assert facts.ptt[MON + timedelta(days=1)].failed == 1
    assert facts.ptt_blocked_until is not None
    feed = next(f for f in facts.feeds if f.source == "ZZhealth")
    assert feed.requests_count == 12 and feed.requests_day == MON
    assert "twse_official" in facts.coverage


async def test_the_report_runs_on_real_rows_and_uses_a_fixed_number_of_statements(sessions) -> None:
    await seed(sessions)
    statements: list[str] = []
    async with sessions() as session:
        engine = session.get_bind()
        event.listen(
            engine,
            "before_cursor_execute",
            lambda conn, cursor, statement, *args: statements.append(statement),
        )
        repository = PostgresQuantRepository(session)
        now = stamp(MON + timedelta(days=2), 20)
        short = await DataHealthService(repository).report(now=now, days=30)
        used_short = len(statements)
        statements.clear()
        long = await DataHealthService(repository).report(now=now, days=90)
        used_long = len(statements)
    # one query per table (plus a fallback for tables that are empty in the window): never
    # per day, per symbol or per dataset-day
    assert used_short == used_long
    assert used_short <= len(DATASETS) * 2 + 12
    assert len(short.days) == 30 and len(long.days) == 90
    prices = next(d for d in short.datasets if d.key == "market_prices")
    assert prices.latest_date == MON + timedelta(days=1)
