"""The data-health queries against a real PostgreSQL: grouped counts per day and period,
Taipei-day bucketing of timestamps, closure detection, and a statement count that does not
grow with the window.

Skipped unless ``QUANT_TEST_DATABASE_URL`` points at a migrated, dedicated database. Rows use
dates in 2031 (the minute-bar tests: the last few weeks, under a symbol id of their own) and
are removed afterwards.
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
from quant_signal.application.data_health_ports import Measure
from quant_signal.infrastructure.db import PostgresQuantRepository, health_repository
from quant_signal.infrastructure.db.health_repository import forget_settled_counts
from quant_signal.infrastructure.db.partitions import create_partition_sql, months_between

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
        # monthly revenue: two periods, revisions of one company must count once; an old
        # period (2020) lies outside the look-back
        for period, revision in (("2031-01", 1), ("2031-01", 2), ("2031-02", 1), ("2020-01", 1)):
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
                " ('ZZ2', 2030, 3, 1, 'a', false, 'ZZhealth', now()),"
                " ('ZZ1', 2019, 1, 1, 'a', false, 'ZZhealth', now())"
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
        # closure detection needs POSITIVE evidence: both exchanges AND the futures exchange
        # empty after the day. Monday: the futures exchange published. Tuesday: all three are
        # empty (a closure). Wednesday: both exchanges empty, the futures exchange recorded
        # nothing (no evidence, not a closure).
        for day in (MON, MON + timedelta(days=1), MON + timedelta(days=2)):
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
        for day, status, rows in ((MON, "ok", 9), (MON + timedelta(days=1), "empty", 0)):
            await session.execute(
                text(
                    "INSERT INTO fetch_coverage (source, dataset, symbol, period, status,"
                    " row_count, fetched_at) VALUES ('taifex_derivatives',"
                    " 'futures_institutional', '*', :p, :st, :n, :f) ON CONFLICT DO NOTHING"
                ),
                {
                    "p": day.isoformat(),
                    "st": status,
                    "n": rows,
                    "f": stamp(day + timedelta(days=1), 3),
                },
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
            {key: BY_KEY[key].measure for key in keys}, date(2030, 1, 1)
        )
    # periods before the look-back are not read at all
    assert "2020-01" not in periods["monthly_revenue"]
    assert "2019Q1" not in periods["quarterly_financials"]
    assert periods["monthly_revenue"]["2031-01"] == 1  # two revisions, one company
    assert periods["monthly_revenue"]["2031-02"] == 1
    assert periods["quarterly_financials"]["2030Q3"] == 2


async def test_closure_needs_empty_records_from_both_exchanges_and_the_futures_exchange(
    sessions,
) -> None:
    await seed(sessions)
    statements: list[str] = []
    async with sessions() as session:
        event.listen(
            session.get_bind(),
            "before_cursor_execute",
            lambda conn, cursor, statement, *args: statements.append(statement),
        )
        closed = await PostgresQuantRepository(session).health_closed_days(
            MON - timedelta(days=1), MON + timedelta(days=3)
        )
    # Tuesday: all three empty. Monday: the futures exchange published. Wednesday: no record
    # from the futures exchange at all, and an absent record is not evidence.
    assert closed == {MON + timedelta(days=1)}
    query = next(s for s in statements if "fetch_coverage" in s)
    assert "fetch_coverage.source IN" in query and "fetch_coverage.dataset IN" in query


async def test_coverage_reads_use_the_primary_key_prefix_and_count_empty_where_legitimate(
    sessions,
) -> None:
    async with sessions() as session:
        for day, status in ((MON, "ok"), (MON + timedelta(days=1), "empty")):
            await session.execute(
                text(
                    "INSERT INTO fetch_coverage (source, dataset, symbol, period, status,"
                    " row_count, fetched_at) VALUES ('official_events', :d, :sy, :p, :st, 0, :f)"
                    " ON CONFLICT DO NOTHING"
                ),
                {
                    "d": "ex_rights",
                    "sy": "ZZ",
                    "p": f"2031-{day:%m-%d}",
                    "st": status,
                    "f": stamp(day),
                },
            )
        await session.commit()
    keys = ("ex_rights", "news_search")
    statements: list[str] = []
    try:
        async with sessions() as session:
            event.listen(
                session.get_bind(),
                "before_cursor_execute",
                lambda conn, cursor, statement, *args: statements.append(statement),
            )
            series = await PostgresQuantRepository(session).health_daily_counts(
                {key: BY_KEY[key].measure for key in keys},
                MON - timedelta(days=1),
                MON + timedelta(days=3),
            )
        # ok AND empty count as collected for ex-rights, where an empty list is legitimate
        assert series["ex_rights"].counts == {MON: 1, MON + timedelta(days=1): 1}
        reads = [s for s in statements if "FROM fetch_coverage" in s]
        assert reads and all(
            "fetch_coverage.source IN" in s and "fetch_coverage.dataset IN" in s for s in reads
        )
    finally:
        async with sessions() as session:
            await session.execute(
                text(
                    "DELETE FROM fetch_coverage WHERE source = 'official_events' AND symbol = 'ZZ'"
                )
            )
            await session.commit()


async def test_the_empty_window_edges_are_raw_min_max_of_the_timestamp_column(sessions) -> None:
    await seed(sessions)
    statements: list[str] = []
    async with sessions() as session:
        event.listen(
            session.get_bind(),
            "before_cursor_execute",
            lambda conn, cursor, statement, *args: statements.append(statement),
        )
        series = await PostgresQuantRepository(session).health_daily_counts(
            {"news_feeds": BY_KEY["news_feeds"].measure}, date(2031, 6, 1), date(2031, 6, 30)
        )
    result = series["news_feeds"]
    # converted to Taipei days in Python: 23:30 Monday and 00:30 Tuesday
    assert (result.earliest_any, result.latest_any) == (MON, MON + timedelta(days=1))
    edge = next(s for s in statements if "min(news_feed_items.available_at)" in s)
    assert "timezone" not in edge.lower() and "CAST" not in edge.upper()


async def test_source_facts(sessions) -> None:
    await seed(sessions)
    async with sessions() as session:
        facts = await PostgresQuantRepository(session).health_source_facts(
            MON - timedelta(days=1),
            MON + timedelta(days=2),
            MON + timedelta(days=2),
            {"twse_official", "tpex_official"},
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


# --- a table too large to recount: past days are counted once ------------------------------

SETTLING_SYMBOL = 32001
SETTLING = Measure(
    "day",
    table="minute_bars",
    column="minute",
    timestamp=True,
    settles=True,
    where=(("symbol_id", SETTLING_SYMBOL),),
)


@pytest.fixture
async def minute_bars(sessions) -> AsyncIterator[None]:
    today = datetime.now(TAIPEI).date()
    async with sessions() as session:
        for month in months_between(today - timedelta(days=40), today):
            await session.execute(text(create_partition_sql(month)))
        await session.execute(
            text("DELETE FROM minute_bars WHERE symbol_id = :s"), {"s": SETTLING_SYMBOL}
        )
        await session.commit()
    forget_settled_counts()
    yield
    forget_settled_counts()
    async with sessions() as session:
        await session.execute(
            text("DELETE FROM minute_bars WHERE symbol_id = :s"), {"s": SETTLING_SYMBOL}
        )
        await session.commit()


async def _add_bars(sessions, day: date, minutes: range) -> None:
    async with sessions() as session:
        for minute in minutes:
            await session.execute(
                text(
                    "INSERT INTO minute_bars "
                    "(minute, open, high, low, close, volume, symbol_id, official) "
                    "VALUES (:minute, 1, 1, 1, 1, 1, :symbol, true)"
                ),
                {
                    "minute": datetime.combine(day, time(9, minute), TAIPEI),
                    "symbol": SETTLING_SYMBOL,
                },
            )
        await session.commit()


async def _settling_counts(sessions, today: date, read_from: list | None = None):
    """The counts; ``read_from`` collects the earliest moment each query asked for."""

    def note(conn, cursor, statement, parameters, *args) -> None:
        moments = [value for value in parameters if isinstance(value, datetime)]
        if read_from is not None and moments:
            read_from.append(min(moments))

    async with sessions() as session:
        engine = session.get_bind()
        event.listen(engine, "before_cursor_execute", note)
        try:
            series = await PostgresQuantRepository(session).health_daily_counts(
                {"bars": SETTLING}, today - timedelta(days=30), today + timedelta(days=7)
            )
        finally:
            event.remove(engine, "before_cursor_execute", note)
    return series["bars"].counts


async def test_past_days_of_a_settling_table_are_counted_once(sessions, minute_bars) -> None:
    today = datetime.now(TAIPEI).date()
    long_ago, recent = today - timedelta(days=20), today - timedelta(days=2)
    await _add_bars(sessions, long_ago, range(0, 4))
    await _add_bars(sessions, recent, range(0, 3))
    await _add_bars(sessions, today, range(0, 2))

    assert await _settling_counts(sessions, today) == {long_ago: 4, recent: 3, today: 2}

    # more rows everywhere: only today is read again, and the query starts at today
    await _add_bars(sessions, long_ago, range(10, 11))
    await _add_bars(sessions, recent, range(10, 11))
    await _add_bars(sessions, today, range(10, 11))
    read_from: list = []
    assert await _settling_counts(sessions, today, read_from) == {
        long_ago: 4,
        recent: 3,
        today: 3,
    }
    assert read_from == [datetime.combine(today, time.min, TAIPEI)]


async def test_recent_days_of_a_settling_table_are_rechecked(
    sessions, minute_bars, monkeypatch
) -> None:
    today = datetime.now(TAIPEI).date()
    long_ago, recent = today - timedelta(days=20), today - timedelta(days=2)
    await _add_bars(sessions, long_ago, range(0, 4))
    await _add_bars(sessions, recent, range(0, 3))
    assert await _settling_counts(sessions, today) == {long_ago: 4, recent: 3}

    # a late backfill of both days; the recheck is due
    await _add_bars(sessions, long_ago, range(10, 11))
    await _add_bars(sessions, recent, range(10, 11))
    monkeypatch.setattr(health_repository, "SETTLED_RECHECK_SECONDS", 0.0)

    assert await _settling_counts(sessions, today) == {long_ago: 4, recent: 4}

    # after a restart everything is counted afresh
    forget_settled_counts()
    assert await _settling_counts(sessions, today) == {long_ago: 5, recent: 4}


async def test_a_window_that_is_not_about_today_is_always_counted_in_full(
    sessions, minute_bars
) -> None:
    today = datetime.now(TAIPEI).date()
    day = today - timedelta(days=10)
    window = (today - timedelta(days=30), today - timedelta(days=1))
    await _add_bars(sessions, day, range(0, 2))
    async with sessions() as session:
        repository = PostgresQuantRepository(session)
        first = await repository.health_daily_counts({"bars": SETTLING}, *window)
    await _add_bars(sessions, day, range(10, 11))
    async with sessions() as session:
        repository = PostgresQuantRepository(session)
        second = await repository.health_daily_counts({"bars": SETTLING}, *window)

    assert (first["bars"].counts, second["bars"].counts) == ({day: 2}, {day: 3})
