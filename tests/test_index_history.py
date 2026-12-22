"""Daily index closes (parsing of real payloads, the side feed) and the market position."""

from __future__ import annotations

import json
import os
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from quant_signal.adapters.rest.main import app, get_repository
from quant_signal.application.data_sync import TAIPEI
from quant_signal.application.index_history import (
    INDEX_DATASET,
    MAX_MONTH_FAILURES,
    expected_session,
    refresh_index_history,
    reset_index_history_state,
)
from quant_signal.domain.market_position import IndexClose, IndexReportRefused
from quant_signal.domain.models import MarketObservation
from quant_signal.infrastructure.db.repository import PostgresQuantRepository
from quant_signal.infrastructure.memory import MemoryQuantRepository
from quant_signal.infrastructure.providers.tpex import TpexProvider
from quant_signal.infrastructure.providers.twse import TwseProvider
from quant_signal.quant.market_position import market_position

FIXTURES = Path(__file__).parent / "fixtures" / "index"


def payload(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text())


# --------------------------------------------------------------------------- parsing
def test_twse_month_is_parsed_from_the_real_report():
    report = payload("twse_fmtqik_201901.json")
    closes = TwseProvider.parse_index_closes(report, date(2019, 1, 1))
    assert len(closes) == len(report["data"])
    assert closes[0] == (date(2019, 1, 2), 9554.14)
    assert all(day.month == 1 for day, _ in closes)


def test_tpex_month_is_parsed_from_the_real_report():
    closes = TpexProvider.parse_index_closes(payload("tpex_inx_201901.json"), date(2019, 1, 1))
    assert len(closes) == 21
    assert closes[0] == (date(2019, 1, 2), 123.89)


@pytest.mark.parametrize(
    "report",
    [
        # What the real endpoint answers for a future month and for one before 1990.
        {"stat": "查詢日期大於今日，請重新查詢!"},
        {"stat": "查詢日期小於79年1月4日，請重新查詢!"},
        {"stat": "OK", "fields": ["日期"], "data": []},
    ],
)
def test_twse_refusals_raise(report):
    with pytest.raises(IndexReportRefused):
        TwseProvider.parse_index_closes(report, date(2027, 3, 1))


def test_another_months_answer_is_refused():
    with pytest.raises(IndexReportRefused):
        TwseProvider.parse_index_closes(payload("twse_fmtqik_201901.json"), date(2019, 2, 1))
    with pytest.raises(IndexReportRefused):
        TpexProvider.parse_index_closes(payload("tpex_inx_201901.json"), date(2019, 2, 1))


def test_tpex_answers_a_month_without_data_with_an_empty_table():
    assert TpexProvider.parse_index_closes(payload("tpex_inx_future.json"), date(2027, 3, 1)) == []
    with pytest.raises(IndexReportRefused):
        TpexProvider.parse_index_closes({"stat": "error"}, date(2027, 3, 1))


# --------------------------------------------------------------------------- the side feed
def taipei(*args: int) -> datetime:
    return datetime(*args, tzinfo=TAIPEI)


class FakeExchange:
    """One close per weekday up to ``published``; ``refuse`` months raise."""

    def __init__(self, published: date) -> None:
        self.published = published
        self.asked: list[date] = []
        self.refuse: set[date] = set()
        self.empty: set[date] = set()

    async def fetch_index_closes(self, month: date) -> list[tuple[date, float]]:
        self.asked.append(month)
        if month in self.refuse:
            raise IndexReportRefused("no")
        if month in self.empty:
            return []
        days = [month + timedelta(days=i) for i in range(31)]
        return [
            (d, 100.0 + d.day)
            for d in days
            if d.month == month.month and d <= self.published and d.weekday() < 5
        ]


async def run(repo, providers, now, attempts=None, months=4, start=date(2026, 9, 1)):
    return await refresh_index_history(
        repo,
        providers,
        now=now,
        attempts={} if attempts is None else attempts,
        history_start=start,
        months_per_tick=months,
        retry_after=timedelta(minutes=10),
    )


@pytest.fixture(autouse=True)
def _fresh_state():
    reset_index_history_state()
    yield
    reset_index_history_state()


def test_expected_session_waits_for_the_publication_and_skips_weekends():
    assert expected_session(taipei(2026, 12, 22, 14, 59)) == date(2026, 12, 21)
    assert expected_session(taipei(2026, 12, 22, 15, 0)) == date(2026, 12, 22)
    assert expected_session(taipei(2026, 12, 20, 20, 0)) == date(2026, 12, 18)


async def test_fill_runs_newest_first_and_resumes_after_a_restart():
    repo = MemoryQuantRepository()
    exchange = FakeExchange(date(2026, 12, 22))
    now = taipei(2026, 12, 22, 16)
    assert await run(repo, {"TW": exchange}, now, months=2) == 2
    assert exchange.asked == [date(2026, 12, 1), date(2026, 11, 1)]
    reset_index_history_state()  # restart: progress comes from storage, not memory
    exchange.asked.clear()
    assert await run(repo, {"TW": exchange}, now) == 2
    assert exchange.asked == [date(2026, 10, 1), date(2026, 9, 1)]
    exchange.asked.clear()
    assert await run(repo, {"TW": exchange}, now) == 0 and exchange.asked == []
    stored = await repo.list_index_closes("TW", end=date(2026, 12, 31))
    assert stored[0].trading_date == date(2026, 9, 1)
    assert stored[-1].trading_date == date(2026, 12, 22)
    assert stored[0].available_at == taipei(2026, 9, 1, 18)
    assert stored[-1].available_at == now  # today's close, fetched before 18:00


async def test_both_markets_share_the_tick_newest_first():
    repo = MemoryQuantRepository()
    twse, tpex = FakeExchange(date(2026, 12, 22)), FakeExchange(date(2026, 12, 22))
    await run(repo, {"TW": twse, "TWO": tpex}, taipei(2026, 12, 22, 16))
    assert twse.asked == tpex.asked == [date(2026, 12, 1), date(2026, 11, 1)]
    assert await repo.latest_index_close_date("TWO") == date(2026, 12, 22)


async def test_newest_days_are_kept_current():
    repo = MemoryQuantRepository()
    exchange = FakeExchange(date(2026, 12, 21))
    start = date(2026, 12, 1)
    await run(repo, {"TW": exchange}, taipei(2026, 12, 21, 16), start=start)
    exchange.asked.clear()
    # Before the next close is published there is nothing to ask for.
    assert await run(repo, {"TW": exchange}, taipei(2026, 12, 22, 7), start=start) == 0
    # After it: asked, but the report is late, so it is asked again only an hour later.
    await run(repo, {"TW": exchange}, taipei(2026, 12, 22, 15, 1), start=start)
    await run(repo, {"TW": exchange}, taipei(2026, 12, 22, 15, 30), start=start)
    assert exchange.asked == [date(2026, 12, 1)]
    exchange.published = date(2026, 12, 22)
    await run(repo, {"TW": exchange}, taipei(2026, 12, 22, 16, 2), start=start)
    assert await repo.latest_index_close_date("TW") == date(2026, 12, 22)
    assert len(exchange.asked) == 2


async def test_a_month_left_half_way_is_completed_once_it_ended():
    repo = MemoryQuantRepository()
    exchange = FakeExchange(date(2026, 11, 13))
    start = date(2026, 11, 1)
    await run(repo, {"TW": exchange}, taipei(2026, 11, 13, 16), start=start)
    exchange.published = date(2026, 12, 1)
    await run(repo, {"TW": exchange}, taipei(2026, 12, 1, 16), start=start)
    assert exchange.asked[-2:] == [date(2026, 12, 1), date(2026, 11, 1)]
    stored = await repo.list_index_closes("TW", end=date(2026, 12, 31))
    assert date(2026, 11, 30) in {row.trading_date for row in stored}


async def test_nothing_runs_during_the_trading_session():
    repo = MemoryQuantRepository()
    exchange = FakeExchange(date(2026, 12, 21))
    assert await run(repo, {"TW": exchange}, taipei(2026, 12, 22, 10)) == 0
    assert exchange.asked == []


@pytest.mark.parametrize("answer", ["refuse", "empty"])
async def test_a_refused_month_is_not_recorded_and_waits(answer):
    repo = MemoryQuantRepository()
    exchange = FakeExchange(date(2026, 12, 22))
    getattr(exchange, answer).add(date(2026, 11, 1))
    attempts: dict[str, datetime] = {}
    now = taipei(2026, 12, 22, 16)
    with pytest.raises(IndexReportRefused):
        await run(repo, {"TW": exchange}, now, attempts)
    covered = await repo.list_fetch_coverage("twse_official", INDEX_DATASET, "TW", ["2026-11"])
    assert covered == {} and attempts[INDEX_DATASET] == now
    exchange.asked.clear()
    assert await run(repo, {"TW": exchange}, now + timedelta(minutes=5), attempts) == 0
    assert exchange.asked == []


async def test_a_month_that_keeps_failing_is_set_aside_for_the_older_ones():
    repo = MemoryQuantRepository()
    exchange = FakeExchange(date(2026, 12, 22))
    exchange.refuse.add(date(2026, 11, 1))
    now = taipei(2026, 12, 22, 16)
    for attempt in range(MAX_MONTH_FAILURES):
        with pytest.raises(IndexReportRefused):
            await run(repo, {"TW": exchange}, now + timedelta(hours=attempt))
    assert await run(repo, {"TW": exchange}, now + timedelta(hours=4)) == 2
    assert exchange.asked[-2:] == [date(2026, 10, 1), date(2026, 9, 1)]


# --------------------------------------------------------------------------- the position
def sessions(values: list[float], end: date = date(2026, 12, 22)) -> list[tuple[date, float]]:
    days: list[date] = []
    day = end
    while len(days) < len(values):
        if day.weekday() < 5:
            days.append(day)
        day -= timedelta(days=1)
    return list(zip(reversed(days), values, strict=True))


def test_position_numbers_of_a_fall_and_a_bounce():
    # A rise from 100 to 200, a fall to 140 and a bounce to 154.
    values = [100.0 + i * 0.4 for i in range(251)]
    values += [200.0 - i * 2 for i in range(1, 31)]
    values += [140.0 + i for i in range(1, 15)]
    closes = sessions(values)
    result = market_position("TW", closes)
    assert result.latest_close == 154.0 and result.latest_date == date(2026, 12, 22)
    assert result.history_sessions == len(values)
    assert result.high.close == 200.0 and result.high.date == closes[250][0]
    assert result.high.distance_pct == -23.0
    assert result.low_since_high.close == 140.0 and result.low_since_high.date == closes[280][0]
    assert result.low_since_high.rebound_pct == 10.0
    for average, window in zip(result.averages, (20, 60, 120), strict=True):
        mean = sum(values[-window:]) / window
        assert average.window == window and average.value == round(mean, 2)
        assert average.distance_pct == round((154.0 / mean - 1) * 100, 2)
    assert result.phase.direction == "down" and result.phase.start_date == closes[250][0]
    assert result.phase.start_close == 200.0 and result.phase.change_pct == -23.0


def test_position_without_enough_history_is_null_not_guessed():
    result = market_position("TW", sessions([100.0 + i for i in range(59)]))
    assert result.latest_close == 158.0
    assert result.averages[0].value is not None
    assert result.averages[1].value is None and result.averages[2].distance_pct is None
    assert result.high is None and result.low_since_high is None
    assert result.phase is None  # one straight segment: no turn was seen
    empty = market_position("TW", [])
    assert empty.latest_close is None and empty.history_sessions == 0
    assert [a.window for a in empty.averages] == [20, 60, 120]


def test_nothing_is_computed_across_a_hole_in_the_history():
    old = sessions([500.0] * 300, end=date(2025, 1, 31))
    new = sessions([100.0] * 30)
    result = market_position("TW", old + new)
    assert result.history_sessions == 30 and result.high is None
    assert result.averages[1].value is None


# --------------------------------------------------------------------------- REST
async def test_rest_endpoint_reads_index_closes_only():
    repo = MemoryQuantRepository()
    await repo.save_index_closes(
        [
            IndexClose(
                market="TW",
                trading_date=day,
                close=close,
                source="twse_official",
                available_at=taipei(2026, 12, 22, 18),
            )
            for day, close in sessions([100.0 + i for i in range(30)])
        ]
    )
    # Demo seed observations must play no part.
    repo.market_observations["TW"] = [
        MarketObservation.model_construct(
            market="TW",
            trading_date=date(2026, 12, 22),
            index_close=15000,
            advancing_issues=1,
            declining_issues=1,
            total_issues=2,
            above_ma20_issues=1,
            turnover_value=1,
            foreign_net_flow=0,
            investment_trust_net_flow=0,
            dealer_net_flow=0,
            margin_balance=1,
            short_balance=1,
            futures_net_oi=0,
            available_at=taipei(2026, 12, 22, 18),
            source="synthetic_demo",
        )
    ]

    async def override():
        yield repo

    app.dependency_overrides[get_repository] = override
    try:
        with TestClient(app) as client:
            found = client.get("/api/v1/market-positions/TW", params={"as_of": "2026-12-22"})
            none = client.get("/api/v1/market-positions/TWO")
            unknown = client.get("/api/v1/market-positions/US")
    finally:
        app.dependency_overrides.clear()
    assert found.status_code == 200 and found.json()["latest_close"] == 129.0
    assert none.status_code == 200 and none.json()["latest_close"] is None
    assert unknown.status_code == 422


# --------------------------------------------------------------------------- Postgres
@pytest.mark.skipif(
    not os.environ.get("QUANT_TEST_DATABASE_URL"), reason="QUANT_TEST_DATABASE_URL not set"
)
async def test_postgres_keeps_the_first_known_time_of_a_corrected_close():
    engine = create_async_engine(os.environ["QUANT_TEST_DATABASE_URL"])
    # A date long before any real data, removed again.
    day = date(1999, 1, 4)
    row = IndexClose(
        market="TW",
        trading_date=day,
        close=1.0,
        source="twse_official",
        available_at=taipei(1999, 1, 4, 18),
    )
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            repository = PostgresQuantRepository(session)
            await repository.save_index_closes([row])
            await repository.save_index_closes(
                [row.model_copy(update={"close": 2.0, "available_at": taipei(2000, 1, 1)})]
            )
            (stored,) = await repository.list_index_closes("TW", end=day)
            assert stored.close == 2.0 and stored.available_at == row.available_at
            await session.execute(text("DELETE FROM index_daily WHERE trading_date < '2000-01-01'"))
            await session.commit()
    finally:
        await engine.dispose()
