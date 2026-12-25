"""The advice reconciler against the in-memory repository: entry session, windows over the
market calendar, suspended stocks, dividends, ETFs, idempotence and the worker's gate."""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, time, timedelta
from types import SimpleNamespace
from uuid import uuid4

from quant_signal.application import advice_reconcile as reconcile
from quant_signal.application.advice_reconcile import (
    BATCH_RECORDS,
    AdviceReconciler,
    _usable,
)
from quant_signal.domain.advice import ABANDON_AFTER_DAYS, AdviceRecord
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


def evening(day: date) -> datetime:
    """20:00 in Taipei on ``day``: after that session's close."""
    return datetime.combine(day, time(12), UTC)


def advice(as_of: date, **extra) -> AdviceRecord:
    """Given on the evening of ``as_of`` unless ``created_at`` says otherwise."""
    values = {
        "id": uuid4(),
        "kind": "proposal",
        "symbol": "2330",
        "name": "台積電",
        "as_of": as_of,
        "created_at": evening(as_of),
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
    # no window yet, so no reference close either: it is set with the first outcome
    assert (await repo.get_advice(record.id)).reference_close is None  # type: ignore[union-attr]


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


def counting(repo, *names: str) -> dict[str, list]:
    """Record the arguments of each call to the named repository reads."""
    calls: dict[str, list] = {name: [] for name in names}
    for name in names:
        original = getattr(repo, name)

        def counted(*args, _name=name, _original=original, **kwargs):
            calls[_name].append((args, kwargs))
            return _original(*args, **kwargs)

        setattr(repo, name, counted)
    return calls


async def test_one_run_pages_through_the_whole_queue_with_batched_reads() -> None:
    repo, days = await market(30)
    for index in range(BATCH_RECORDS + 20):
        day = days[2 + index % 5]
        await repo.save_advice(advice(day, created_at=evening(day) + timedelta(seconds=index)))
    calls = counting(repo, "list_market_stock_rows", "list_market_trading_dates")

    stats = await AdviceReconciler(repo).run(NOW)

    assert stats.records == BATCH_RECORDS + 20
    assert len(calls["list_market_trading_dates"]) == 1
    # 10 chunks of 50 for the first page, 1 for the second
    assert len(calls["list_market_stock_rows"]) <= BATCH_RECORDS // 50 + 1
    assert len(repo.advice_outcomes) == (BATCH_RECORDS + 20) * 3


async def test_unmeasurable_records_at_the_head_do_not_starve_the_queue(monkeypatch) -> None:
    monkeypatch.setattr(reconcile, "BATCH_RECORDS", 3)
    repo, days = await market(30)
    stuck = [advice(days[0] - timedelta(days=10 + n)) for n in range(4)]  # before the calendar
    fresh = advice(days[2])
    for record in [*stuck, fresh]:
        await repo.save_advice(record)

    stats = await AdviceReconciler(repo).run(NOW)

    assert stats.records == 5 and stats.skipped == 4
    assert set(await outcomes_of(repo, fresh)) == {5, 20, 60}
    # still awaiting, skipped again next time (until they fall out of the look-back)
    again = await AdviceReconciler(repo).run(NOW)
    assert again.skipped == 4


async def test_records_older_than_the_abandon_window_are_left_alone() -> None:
    repo, days = await market(30)
    old = advice(days[2])
    await repo.save_advice(old)
    later = NOW + timedelta(days=ABANDON_AFTER_DAYS)  # as_of is now more than 200 days back

    stats = await AdviceReconciler(repo).run(later)

    assert stats.records == 0 and await repo.list_advice_outcomes([old.id]) == []


async def test_page_limit_logs_a_warning(monkeypatch, caplog) -> None:
    monkeypatch.setattr(reconcile, "BATCH_RECORDS", 1)
    monkeypatch.setattr(reconcile, "MAX_PAGES", 2)
    repo, days = await market(30)
    for index in range(3):
        await repo.save_advice(advice(days[2 + index]))

    with caplog.at_level(logging.WARNING):
        stats = await AdviceReconciler(repo).run(NOW)

    assert stats.records == 2
    assert "stopped after 2 pages" in caplog.text


async def test_morning_proposal_enters_on_the_day_it_was_given() -> None:
    repo, days = await market(30)
    # 10:00 in Taipei on days[5]; the newest official data was days[4]
    morning = datetime.combine(days[5], time(2), UTC)
    record = advice(days[4], created_at=morning)
    await repo.save_advice(record)

    await AdviceReconciler(repo).run(NOW)

    five = (await outcomes_of(repo, record))[5]
    assert five.entry_date == days[5] and five.entry_close == 105.0
    assert five.last_date == days[10]


async def test_a_future_as_of_is_clamped_to_the_day_the_advice_was_given() -> None:
    repo, days = await market(30)
    record = advice(days[20], created_at=evening(days[2]))
    await repo.save_advice(record)

    await AdviceReconciler(repo).run(NOW)

    assert (await outcomes_of(repo, record))[5].entry_date == days[2]


async def test_a_backdated_record_enters_on_its_as_of() -> None:
    repo, days = await market(30)
    record = advice(days[2], created_at=evening(days[20]), backdated=True)
    await repo.save_advice(record)

    await AdviceReconciler(repo).run(NOW)

    assert (await outcomes_of(repo, record))[5].entry_date == days[2]


async def test_reference_close_comes_with_the_first_outcome() -> None:
    repo, days = await market(5)
    record = advice(days[-1])
    await repo.save_advice(record)
    await AdviceReconciler(repo).run(NOW)
    assert (await repo.get_advice(record.id)).reference_close is None  # type: ignore[union-attr]

    nxt = sessions(6)[-1]
    await repo.upsert_market_stock_days([stock_day("9999", nxt, 50.0), stock_day("2330", nxt, 105)])
    stats = await AdviceReconciler(repo).run(NOW)

    first = (await outcomes_of(repo, record))[5]
    assert stats.reference_closes == 1
    stored = await repo.get_advice(record.id)
    assert stored.reference_close == first.entry_close == 104.0  # type: ignore[union-attr]


async def test_missing_horizon_row_waits_for_the_grace_sessions() -> None:
    # Entry on session 2; the stock has no row on session 7, the fifth after entry.
    record = advice(sessions(30)[2])
    for count, final in ((8, False), (9, False), (10, False), (11, True)):
        repo, days = await market(count, skip={7})
        await repo.save_advice(record)
        await AdviceReconciler(repo).run(NOW)
        five = (await outcomes_of(repo, record))[5]
        assert five.final is final, count
        assert five.sessions == (5 if final else 4)
        assert five.last_date == days[6]


async def test_missing_index_close_on_the_last_day_waits_for_the_grace_sessions() -> None:
    for count, final in ((9, False), (11, True)):
        repo, days = await market(count)
        repo.market_observations["TW"] = [
            o for o in repo.market_observations["TW"] if o.trading_date != days[7]
        ]
        record = advice(days[2])
        await repo.save_advice(record)
        await AdviceReconciler(repo).run(NOW)
        five = (await outcomes_of(repo, record))[5]
        assert five.final is final and five.last_date == days[7]
        # the running figure keeps today's fallback: the index close before the last day
        assert five.benchmark_return_pct == round((20600 / 20200 - 1) * 100, 4)


async def test_a_jump_beyond_the_daily_limit_flags_the_outcome() -> None:
    repo, days = await market(30)
    # a 1:2 split on session 9: the close halves (the 20-session window sees it)
    await repo.upsert_market_stock_days(
        [stock_day("2330", day, (100.0 + i) / 2) for i, day in enumerate(days) if i >= 9]
    )
    record = advice(days[2])
    await repo.save_advice(record)

    await AdviceReconciler(repo).run(NOW)

    found = await outcomes_of(repo, record)
    assert not found[5].corporate_action  # sessions 3..7: ordinary moves
    assert found[20].corporate_action


async def test_a_limit_move_is_not_a_discontinuity() -> None:
    repo, days = await market(30)
    await repo.upsert_market_stock_days([stock_day("2330", days[3], 102.0 * 1.1)])
    record = advice(days[2])
    await repo.save_advice(record)

    await AdviceReconciler(repo).run(NOW)

    assert not (await outcomes_of(repo, record))[5].corporate_action


async def test_records_without_a_next_session_cost_no_price_reads() -> None:
    repo, days = await market(30)
    await repo.save_advice(advice(days[-1]))
    calls = counting(repo, "list_market_stock_rows", "list_etf_rows")

    stats = await AdviceReconciler(repo).run(NOW)

    assert stats.unmeasured == 3
    assert calls == {"list_market_stock_rows": [], "list_etf_rows": []}


async def test_a_distant_record_does_not_widen_the_read_for_the_others() -> None:
    repo, days = await market(150)
    first, distant = advice(days[2]), advice(days[130])
    for record in (first, distant):
        await repo.save_advice(record)
    calls = counting(repo, "list_market_stock_rows")

    await AdviceReconciler(repo).run(evening(days[135]))

    ((args, _),) = calls["list_market_stock_rows"]  # one chunk, one read
    read = set(args[1])
    assert days[100] not in read  # between the two records' windows
    assert {days[2], days[62], days[120], days[149]} <= read
    assert set(await outcomes_of(repo, first)) == {5, 20, 60}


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
    assert opened == [1, 1, 1]  # advice review, playbook record, playbook paper
