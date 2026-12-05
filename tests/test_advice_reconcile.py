"""The advice reconciler against the in-memory repository: entry session, windows over the
market calendar, suspended stocks, dividends, ETFs, idempotence and the worker's gate."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

from quant_signal.application.advice_reconcile import (
    BATCH_RECORDS,
    AdviceReconciler,
    _usable,
)
from quant_signal.domain.advice import AdviceRecord
from quant_signal.domain.etf import EtfDay
from quant_signal.domain.models import MarketObservation, MarketStockDay
from quant_signal.domain.short_data import DividendEvent
from quant_signal.infrastructure.memory import MemoryQuantRepository
from quant_signal.workers import advice as advice_worker

START = date(2031, 1, 6)  # a Monday
NOW = datetime(2031, 6, 2, 12, 0, tzinfo=UTC)  # a Monday, 20:00 in Taipei


def sessions(count: int) -> list[date]:
    days: list[date] = []
    day = START
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day)
        day += timedelta(days=1)
    return days


def available(day: date) -> datetime:
    return datetime.combine(day, datetime.min.time(), UTC) + timedelta(hours=10)


def stock_day(symbol: str, day: date, close: float, *, high=None, low=None) -> MarketStockDay:
    return MarketStockDay(
        symbol=symbol,
        name=symbol,
        market="TW",
        trading_date=day,
        open=close,
        high=high or close,
        low=low or close,
        close=close,
        volume=1000,
        turnover_value=close * 1000,
        available_at=available(day),
        source="test",
    )


def etf_day(symbol: str, day: date, close: float) -> EtfDay:
    return EtfDay(
        symbol=symbol,
        name=symbol,
        market="TW",
        trading_date=day,
        open=close,
        high=close,
        low=close,
        close=close,
        volume=1000,
        turnover_value=close * 1000,
        trades=10,
        available_at=available(day),
        source="test",
    )


def index_day(day: date, close: float) -> MarketObservation:
    return MarketObservation(
        market="TW",
        trading_date=day,
        index_close=close,
        total_issues=1000,
        advancing_issues=500,
        declining_issues=450,
        unchanged_issues=50,
        above_ma20_issues=500,
        above_ma60_issues=500,
        new_high_52w_issues=10,
        new_low_52w_issues=10,
        up_volume=1.0,
        down_volume=1.0,
        turnover_value=1.0,
        foreign_net_flow=0.0,
        investment_trust_net_flow=0.0,
        dealer_net_flow=0.0,
        futures_net_open_interest=0.0,
        margin_balance=0.0,
        short_balance=0.0,
        available_at=available(day),
        source="test",
    )


def advice(as_of: date, **extra) -> AdviceRecord:
    values = {
        "id": uuid4(),
        "kind": "proposal",
        "symbol": "2330",
        "name": "台積電",
        "as_of": as_of,
        "created_at": datetime(2031, 1, 1, tzinfo=UTC),
        "model": "m",
        "prompt_version": "v",
        "stance": "bullish",
        **extra,
    }
    return AdviceRecord(**values)


async def market(
    count: int = 30, *, skip: set[int] = frozenset(), stock: str = "2330"
) -> tuple[MemoryQuantRepository, list[date]]:
    """``count`` sessions: filler stock 9999 trades every day (it defines the calendar),
    ``stock`` closes 100, 101, 102 ... except on the skipped session indexes."""
    repo = MemoryQuantRepository()
    days = sessions(count)
    rows = [stock_day("9999", day, 50.0) for day in days]
    for index, day in enumerate(days):
        if index not in skip:
            close = 100.0 + index
            rows.append(stock_day(stock, day, close, high=close + 1, low=close - 1))
    await repo.upsert_market_stock_days(rows)
    await repo.upsert_market_observations(
        [index_day(day, 20000.0 + 100 * index) for index, day in enumerate(days)]
    )
    return repo, days


async def outcomes_of(repo, record: AdviceRecord) -> dict[int, object]:
    return {o.horizon: o for o in await repo.list_advice_outcomes([record.id])}


async def test_partial_and_final_horizons() -> None:
    repo, days = await market(30)
    record = advice(days[2], stop_loss=95.0, take_profit=106.0)  # entry close 102
    await repo.save_advice(record)

    stats = await AdviceReconciler(repo).run(NOW)

    found = await outcomes_of(repo, record)
    assert set(found) == {5, 20, 60}  # 27 sessions after entry: 60 is partial but measured
    assert stats.records == 1 and stats.final == 2 and stats.outcomes == 3
    five = found[5]
    assert five.final and five.sessions == 5 and five.entry_date == days[2]
    assert five.last_date == days[7] and five.last_close == 107.0
    assert five.return_pct == round((107 / 102 - 1) * 100, 4)
    assert five.benchmark_return_pct == round((20700 / 20200 - 1) * 100, 4)
    assert five.excess_pct == round(five.return_pct - five.benchmark_return_pct, 4)
    assert five.hit_target and not five.hit_stop and five.first_hit == "target"
    assert five.hit_date == days[5]  # high = close + 1 reaches 106 on that session
    sixty = found[60]
    assert not sixty.final and sixty.sessions == 27 and sixty.last_date == days[29]
    assert (await repo.get_advice(record.id)).reference_close == 102.0  # type: ignore[union-attr]


async def test_rerun_changes_only_evaluated_at_of_open_rows() -> None:
    repo, days = await market(30)
    record = advice(days[2])
    await repo.save_advice(record)
    await AdviceReconciler(repo).run(NOW)
    before = {o.horizon: o for o in await repo.list_advice_outcomes([record.id])}

    later = NOW + timedelta(hours=1)
    stats = await AdviceReconciler(repo).run(later)

    after = {o.horizon: o for o in await repo.list_advice_outcomes([record.id])}
    assert after[5] == before[5] and after[20] == before[20]  # final rows untouched
    assert after[60].evaluated_at == later
    assert after[60].model_copy(update={"evaluated_at": NOW}) == before[60]
    assert stats.outcomes == 1 and stats.final == 0


async def test_new_sessions_finish_a_partial_row() -> None:
    repo, days = await market(10)
    record = advice(days[1])
    await repo.save_advice(record)
    await AdviceReconciler(repo).run(NOW)
    found = await outcomes_of(repo, record)
    assert found[5].final and not found[20].final and found[20].sessions == 8

    more = sessions(30)[10:]
    await repo.upsert_market_stock_days(
        [stock_day("9999", d, 50.0) for d in more]
        + [stock_day("2330", d, 100.0 + i + 10) for i, d in enumerate(more)]
    )
    await AdviceReconciler(repo).run(NOW)
    found = await outcomes_of(repo, record)
    assert found[20].final and found[20].sessions == 20


async def test_nothing_after_the_entry_session_is_not_measured() -> None:
    repo, days = await market(5)
    record = advice(days[-1])
    await repo.save_advice(record)
    stats = await AdviceReconciler(repo).run(NOW)
    assert await repo.list_advice_outcomes([record.id]) == []
    assert stats.unmeasured == 3 and stats.outcomes == 0
    assert (await repo.get_advice(record.id)).reference_close == 100.0 + 4  # type: ignore[union-attr]


async def test_weekend_advice_enters_on_the_session_before() -> None:
    repo, days = await market(30)
    saturday = days[4] + timedelta(days=1)
    assert saturday.weekday() == 5
    record = advice(saturday)
    await repo.save_advice(record)
    await AdviceReconciler(repo).run(NOW)
    assert (await outcomes_of(repo, record))[5].entry_date == days[4]


async def test_before_the_calendar_is_skipped() -> None:
    repo, days = await market(30)
    record = advice(days[0] - timedelta(days=30))
    await repo.save_advice(record)
    stats = await AdviceReconciler(repo).run(NOW)
    assert stats.skipped == 1 and await repo.list_advice_outcomes([record.id]) == []


async def test_suspended_stock_counts_market_sessions_not_its_own() -> None:
    # Suspended on sessions 4..9: after entry (session 2) the first five market sessions
    # are 3..7, so only session 3 has a row; a row on session 8+ must not be counted in.
    repo, days = await market(30, skip={4, 5, 6, 7, 8, 9})
    record = advice(days[2])
    await repo.save_advice(record)
    await AdviceReconciler(repo).run(NOW)
    five = (await outcomes_of(repo, record))[5]
    assert five.final and five.sessions == 5
    assert five.last_date == days[3] and five.last_close == 103.0
    twenty = (await outcomes_of(repo, record))[20]
    assert twenty.last_date == days[22]  # resumed: sessions 3, 10..22 within 20 sessions


async def test_entry_falls_back_to_the_latest_earlier_row() -> None:
    repo, days = await market(30, skip={3, 4})
    record = advice(days[4])
    await repo.save_advice(record)
    await AdviceReconciler(repo).run(NOW)
    five = (await outcomes_of(repo, record))[5]
    assert five.entry_date == days[2] and five.entry_close == 102.0
    assert five.last_date == days[9]


async def test_no_entry_row_within_ten_sessions_is_skipped() -> None:
    repo, days = await market(40, skip=set(range(2, 20)))
    record = advice(days[19])
    await repo.save_advice(record)
    stats = await AdviceReconciler(repo).run(NOW)
    assert stats.skipped == 1 and await repo.list_advice_outcomes([record.id]) == []
    assert (await repo.get_advice(record.id)).reference_close is None  # type: ignore[union-attr]


async def test_cash_dividend_is_added_back() -> None:
    repo, days = await market(30)
    record = advice(days[2])
    await repo.save_advice(record)
    await repo.upsert_dividend_events(
        [
            DividendEvent(
                symbol="2330",
                ex_date=days[4],
                kind="ex_dividend",
                source="test",
                cash_dividend_per_share=2.0,
                available_at=available(days[0]),
            ),
            DividendEvent(  # on the entry session itself: already in the entry close
                symbol="2330",
                ex_date=days[2],
                kind="ex_dividend",
                source="test",
                cash_dividend_per_share=50.0,
                available_at=available(days[0]),
            ),
        ]
    )
    await AdviceReconciler(repo).run(NOW)
    five = (await outcomes_of(repo, record))[5]
    assert five.return_pct == round(((107 + 2) / 102 - 1) * 100, 4)
    assert not five.corporate_action


async def test_stock_dividend_and_capital_increase_flag_the_outcome() -> None:
    repo, days = await market(30)
    first, second = advice(days[2]), advice(days[2], symbol="2317")
    await repo.upsert_market_stock_days(
        [stock_day("2317", d, 80.0 + i) for i, d in enumerate(days)]
    )
    for record in (first, second):
        await repo.save_advice(record)
    await repo.upsert_dividend_events(
        [
            DividendEvent(
                symbol="2330",
                ex_date=days[3],
                kind="ex_rights",
                source="test",
                stock_dividend_per_share=0.05,
                available_at=available(days[0]),
            ),
            DividendEvent(
                symbol="2317",
                ex_date=days[6],
                kind="ex_rights",
                source="test",
                cash_capital_increase_ratio=0.1,
                available_at=available(days[0]),
            ),
        ]
    )
    await AdviceReconciler(repo).run(NOW)
    assert (await outcomes_of(repo, first))[5].corporate_action
    assert (await outcomes_of(repo, second))[5].corporate_action
    assert (await outcomes_of(repo, second))[20].corporate_action


async def test_event_published_after_now_is_ignored() -> None:
    repo, days = await market(30)
    record = advice(days[2])
    await repo.save_advice(record)
    await repo.upsert_dividend_events(
        [
            DividendEvent(
                symbol="2330",
                ex_date=days[4],
                kind="ex_rights",
                source="test",
                stock_dividend_per_share=0.05,
                available_at=NOW + timedelta(days=1),
            )
        ]
    )
    await AdviceReconciler(repo).run(NOW)
    assert not (await outcomes_of(repo, record))[5].corporate_action


async def test_etf_uses_its_own_table() -> None:
    repo, days = await market(30)
    await repo.upsert_etf_days([etf_day("0050", d, 150.0 + i) for i, d in enumerate(days)])
    record = advice(days[2], symbol="0050", stance="bearish", stop_loss=160.0)
    await repo.save_advice(record)
    await AdviceReconciler(repo).run(NOW)
    five = (await outcomes_of(repo, record))[5]
    assert five.entry_close == 152.0 and five.last_close == 157.0
    assert five.hit_stop is False  # a short is stopped on highs above 160; none reached


async def test_stance_without_a_side_has_no_levels() -> None:
    repo, days = await market(30)
    record = advice(days[2], stance="neutral", stop_loss=50.0)
    await repo.save_advice(record)
    await AdviceReconciler(repo).run(NOW)
    assert (await outcomes_of(repo, record))[5].hit_stop is None


async def test_missing_index_leaves_benchmark_empty() -> None:
    repo, days = await market(30)
    repo.market_observations.clear()
    record = advice(days[2])
    await repo.save_advice(record)
    await AdviceReconciler(repo).run(NOW)
    five = (await outcomes_of(repo, record))[5]
    assert five.benchmark_return_pct is None and five.excess_pct is None


async def test_reads_are_batched_and_the_run_is_capped() -> None:
    repo, days = await market(30)
    for index in range(BATCH_RECORDS + 20):
        await repo.save_advice(
            advice(days[2 + index % 5], created_at=NOW + timedelta(seconds=index))
        )
    calls = {"stock": 0, "calendar": 0}
    stock_rows, calendar = repo.list_market_stock_rows, repo.list_market_trading_dates

    async def counted_rows(*args, **kwargs):
        calls["stock"] += 1
        return await stock_rows(*args, **kwargs)

    async def counted_calendar(*args, **kwargs):
        calls["calendar"] += 1
        return await calendar(*args, **kwargs)

    repo.list_market_stock_rows = counted_rows  # type: ignore[method-assign]
    repo.list_market_trading_dates = counted_calendar  # type: ignore[method-assign]
    stats = await AdviceReconciler(repo).run(NOW)
    assert stats.records == BATCH_RECORDS
    assert calls["calendar"] == 1 and calls["stock"] <= BATCH_RECORDS // 50
    assert len(repo.advice_outcomes) == BATCH_RECORDS * 3


def test_missing_high_and_low_fall_back_to_the_close() -> None:
    row = SimpleNamespace(trading_date=START, high=0, low=None, close=12.5)
    price = _usable(row)
    assert (price.high, price.low, price.close) == (12.5, 12.5, 12.5)
    assert _usable(SimpleNamespace(trading_date=START, high=1, low=1, close=0)) is None


async def test_worker_tick_waits_for_the_session_to_end() -> None:
    opened: list[int] = []

    class Scope:
        async def __aenter__(self):
            opened.append(1)
            return MemoryQuantRepository()

        async def __aexit__(self, *exc):
            return False

    monday_session = datetime(2031, 6, 2, 2, 0, tzinfo=UTC)  # 10:00 in Taipei
    assert await advice_worker.tick(monday_session, open_repo=Scope) is False
    assert opened == []
    assert await advice_worker.tick(NOW, open_repo=Scope) is True
    assert opened == [1]
