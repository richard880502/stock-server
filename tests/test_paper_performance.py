"""Paper-trading performance report: closed trades, statistics, drawdown, plain-rule
commentary (pure maths on hand-checkable inputs) and the service on the in-memory repository."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from paper_support import FRI, MON, THU, Clock, at, market_repo, new_user, quote, taiex

from quant_signal.application.paper_jobs import PaperJobs
from quant_signal.application.paper_performance import PaperPerformance
from quant_signal.application.paper_trading import PaperNotFound, PaperService
from quant_signal.domain.paper import AccountCreate, OrderRequest, TransferRequest
from quant_signal.quant.paper_book import replay
from quant_signal.quant.paper_calendar import TAIPEI
from quant_signal.quant.paper_performance import (
    MIN_TRADES,
    ClosedTrade,
    benchmark_index,
    closed_trades,
    compare_period,
    insights,
    max_drawdown,
    pnl_histogram,
    trade_stats,
    window_index,
    window_start,
)

D = Decimal


def when(day: date, hour: int = 10) -> datetime:
    return datetime(day.year, day.month, day.day, hour, 0, tzinfo=TAIPEI)


def fill(side, shares, amount, commission, tax, day, symbol="2330.TW", order=None):
    return SimpleNamespace(
        id=uuid4(),
        order_id=order or uuid4(),
        symbol=symbol,
        side=side,
        shares=shares,
        amount=amount,
        commission=commission,
        tax=tax,
        filled_at=when(day),
        unit="lot",
    )


def action(day, symbol="2330.TW", cash=0, added=0):
    return SimpleNamespace(
        id=uuid4(), symbol=symbol, ex_at=when(day, 8), cash_amount=cash, shares_added=added
    )


def closed(fills, actions=(), sources=None):
    return closed_trades(fills, actions, replay(fills, actions).realized_by_fill, sources)


def trade(pnl, pct=None, days=1, origin="manual", closed=date(2026, 11, 2)) -> ClosedTrade:
    cost = 100_000
    return ClosedTrade(
        symbol="X",
        opened_on=closed - timedelta(days=days),
        closed_on=closed,
        holding_days=days,
        cost=cost,
        trading_pnl=pnl,
        dividends=0,
        pnl=pnl,
        pnl_pct=round(pnl / cost * 100, 2) if pct is None else pct,
        origin=origin,
    )


D1, D2, D3, D4 = date(2026, 11, 2), date(2026, 11, 9), date(2026, 11, 16), date(2026, 11, 23)


# --- closed trades ---------------------------------------------------------------------


def test_one_round_trip_pnl_is_net_proceeds_minus_cost_by_hand() -> None:
    # buy 1,000 @ 100: cost 100,000 + 142 = 100,142.  sell 1,000 @ 110: 110,000 - 157 - 330
    # = 109,513 net.  realised = 109,513 - 100,142 = 9,371 = 9.36% of the cost.
    fills = [
        fill("buy", 1000, 100_000, 142, 0, D1),
        fill("sell", 1000, 110_000, 157, 330, D2),
    ]
    [t] = closed(fills)
    assert (t.cost, t.trading_pnl, t.dividends, t.pnl) == (100_142, 9_371, 0, 9_371)
    assert t.pnl_pct == 9.36 and t.holding_days == 7 and t.origin == "manual"
    assert (t.opened_on, t.closed_on) == (D1, D2)


def test_partial_sells_are_one_trade_with_moving_average_cost() -> None:
    # buy 2,000 @ 100: cost 200,285. sell 1,000 @ 120: removes 100,142.5 -> 100,143 (half up),
    # net 120,000 - 171 - 360 = 119,469, realised 19,326. sell 1,000 @ 90: removes the
    # remaining 100,142, net 90,000 - 128 - 270 = 89,602, realised -10,540. Together +8,786.
    fills = [
        fill("buy", 2000, 200_000, 285, 0, D1),
        fill("sell", 1000, 120_000, 171, 360, D2),
        fill("sell", 1000, 90_000, 128, 270, D3),
    ]
    [t] = closed(fills)
    assert (t.cost, t.trading_pnl, t.closed_on) == (200_285, 8_786, D3)


def test_an_open_position_is_not_a_closed_trade_and_cycles_are_separate() -> None:
    fills = [
        fill("buy", 1000, 100_000, 142, 0, D1),
        fill("sell", 1000, 90_000, 128, 270, D2),
        fill("buy", 1000, 50_000, 71, 0, D3),  # re-bought: a second cycle, still open
    ]
    trades = closed(fills)
    assert len(trades) == 1 and trades[0].pnl == (90_000 - 128 - 270) - 100_142 == -10_540


def test_cash_dividends_count_but_a_stock_dividend_does_not_close_a_cycle() -> None:
    fills = [
        fill("buy", 1000, 100_000, 142, 0, D1),
        fill("sell", 1000, 100_000, 142, 300, D3),
    ]
    [t] = closed(fills, [action(D2, cash=2_000)])
    assert (t.trading_pnl, t.dividends, t.pnl) == (100_000 - 142 - 300 - 100_142, 2_000, 1_416)
    # 50 bonus shares: selling the first 1,000 leaves 50 held, so nothing is closed yet
    assert closed(fills, [action(D2, added=50)]) == []


def test_origin_is_ai_manual_or_mixed_over_every_order_of_the_trade() -> None:
    a, b, c = uuid4(), uuid4(), uuid4()
    both_ai = [fill("buy", 1000, 1, 0, 0, D1, order=a), fill("sell", 1000, 2, 0, 0, D2, order=b)]
    [t] = closed(both_ai, sources={a: "ai", b: "ai"})
    assert t.origin == "ai"
    [t] = closed(both_ai, sources={a: "ai", b: "manual"})
    assert t.origin == "mixed"
    [t] = closed(both_ai, sources={})
    assert t.origin == "manual"
    assert c  # unused id keeps the three-order shape obvious


# --- statistics ------------------------------------------------------------------------


def test_stats_by_hand() -> None:
    # +1,000 +500 -2,000 -300 and one at exactly 0
    stats = trade_stats(
        [trade(1000, days=2), trade(500, days=4), trade(-2000, days=6), trade(-300), trade(0)]
    )
    assert (stats.count, stats.wins, stats.losses, stats.flats) == (5, 2, 2, 1)
    assert stats.win_rate == 0.4
    assert (stats.avg_win, stats.avg_loss) == (750.0, -1150.0)
    assert stats.profit_factor == round(1500 / 2300, 4) == 0.6522
    assert stats.payoff_ratio == round(750 / 1150, 4)
    assert stats.expectancy == -160.0  # (1000 + 500 - 2000 - 300 + 0) / 5
    assert stats.avg_holding_days == 2.8  # (2 + 4 + 6 + 1 + 1) / 5
    assert stats.total_pnl == -800
    assert (stats.best.pnl, stats.worst.pnl) == (1000, -2000)
    assert (stats.avg_win_pct, stats.avg_loss_pct) == (0.75, -1.15)


def test_stats_with_no_loss_or_no_trade() -> None:
    assert trade_stats([trade(100), trade(50)]).profit_factor is None
    empty = trade_stats([])
    assert empty.count == 0 and empty.win_rate is None and empty.expectancy is None
    assert empty.best is None and empty.total_pnl == 0


def test_histogram_buckets_are_half_open_and_cover_everything() -> None:
    pcts = [-25, -20, -0.5, 0, 0.99, 1, 4.9, 5, 25]
    buckets = pnl_histogram([trade((p > 0) - (p < 0), pct=p) for p in pcts])
    by_range = {(b.lo, b.hi): b.count for b in buckets}
    assert by_range[(None, -20)] == 1  # -25
    assert by_range[(-20, -10)] == 1  # -20 sits on the lower edge
    assert by_range[(-1, 0)] == 1  # -0.5
    assert by_range[(0, 1)] == 1  # 0.99; the trade at exactly 0 has its own bucket
    assert by_range[(0.0, 0.0)] == 1
    assert by_range[(1, 3)] == 1 and by_range[(3, 5)] == 1 and by_range[(5, 10)] == 1
    assert by_range[(20, None)] == 1
    assert sum(by_range.values()) == len(pcts)


# --- drawdown --------------------------------------------------------------------------


def days(n: int) -> list[date]:
    return [date(2026, 11, 2) + timedelta(days=i) for i in range(n)]


def test_max_drawdown_not_recovered() -> None:
    # peak 121 (day 4) -> trough 90 (day 5): 90 / 121 - 1 = -25.62%; the earlier 110 -> 99
    # fall is only -10%. 95 now is 21.49% below the peak.
    values = [100, 110, 99, 105, 121, 90, 95]
    dd = max_drawdown(days(7), values)
    assert dd.depth_pct == -25.62 and not dd.recovered and dd.recovered_date is None
    assert (dd.peak_date, dd.trough_date) == (days(7)[4], days(7)[5])
    assert dd.current_pct == -21.49


def test_max_drawdown_recovered_and_flat_series() -> None:
    dd = max_drawdown(days(5), [100, 120, 90, 120, 130])
    assert dd.depth_pct == -25.0 and dd.recovered and dd.recovered_date == days(5)[3]
    assert dd.current_pct == 0.0
    rising = max_drawdown(days(3), [100, 101, 103])
    assert rising.depth_pct == 0.0 and rising.peak_date is None and rising.recovered
    assert max_drawdown([], []) is None


def test_window_index_chains_from_the_point_before_the_window() -> None:
    # daily factors 1.10, 1.05, 0.90 from the opening cash
    factors = [D("1.10"), D("1.05"), D("0.90")]
    assert window_index(factors, 0) == [110.0, 115.5, 103.95]  # the first day's move counts
    # a window that starts on day 2: base is the close of day 1 (1.10)
    assert window_index(factors, 1) == [105.0, 94.5]
    assert window_index(factors, 3) == []


def test_benchmark_index_and_the_common_period() -> None:
    assert benchmark_index(200, [210, None, 250]) == [105.0, None, 125.0]
    assert benchmark_index(None, [210]) == [None]
    dates = days(3)
    # the index has no close on the last day: both sides are measured through day 2 only
    comparison = compare_period(dates, [101.0, 103.0, 120.0], [100.5, 102.0, None])
    assert comparison.through == dates[1]
    assert (comparison.account_return_pct, comparison.benchmark_return_pct) == (3.0, 2.0)
    assert comparison.excess_pct == 1.0
    none = compare_period(dates, [101.0, 102.0, 103.0], [None, None, None])
    assert none.through is None and none.excess_pct is None and none.benchmark_return_pct is None


def test_a_zero_pnl_trade_has_its_own_neutral_bucket() -> None:
    buckets = pnl_histogram([trade(0, pct=0.0), trade(5, pct=0.0), trade(-5, pct=-0.0)])
    by_range = {(b.lo, b.hi): b.count for b in buckets}
    assert by_range[(0.0, 0.0)] == 1  # exactly zero: neither profit nor loss
    assert by_range[(0, 1)] == 1  # +5 NT$ that rounds to 0.00%: still a gain
    assert by_range[(-1, 0)] == 1  # -5 NT$ that rounds to -0.00%: still a loss
    keys = [(b.lo, b.hi) for b in buckets]
    assert keys.index((0.0, 0.0)) + 1 == keys.index((0, 1))  # right before the gains


def test_window_start() -> None:
    assert window_start("all", date(2026, 12, 5)) is None
    assert window_start("ytd", date(2026, 12, 5)) == date(2026, 1, 1)
    assert window_start("1m", date(2026, 12, 5)) == date(2026, 11, 5)
    assert window_start("3m", date(2026, 12, 5)) == date(2026, 9, 5)
    assert window_start("1m", date(2026, 3, 31)) == date(2026, 2, 28)
    assert window_start("3m", date(2026, 2, 5)) == date(2025, 11, 5)
    assert window_start("1m", date(2026, 1, 15)) == date(2025, 12, 15)


# --- commentary ------------------------------------------------------------------------


def run_insights(trades, equity_days=30, **kw):
    by_origin = {o: trade_stats([t for t in trades if t.origin == o]) for o in ("ai", "manual")}
    args = dict(
        stats=trade_stats(trades),
        by_origin=by_origin,
        equity_days=equity_days,
        account_return=None,
        benchmark_return=None,
        account_drawdown=None,
        benchmark_drawdown=None,
    )
    return {i.code: i.text for i in insights(**{**args, **kw})}


def test_thin_samples_are_said_plainly_and_nothing_is_concluded() -> None:
    out = run_insights([trade(100), trade(-50)], equity_days=3)
    assert set(out) == {"thin_trades", "thin_days"}
    assert "2 筆" in out["thin_trades"] and "樣本太少" in out["thin_trades"]
    assert "3 個交易日" in out["thin_days"]
    assert "還沒有已平倉" in run_insights([], equity_days=30)["thin_trades"]


def test_high_win_rate_but_small_gains_big_losses() -> None:
    trades = [trade(100)] * 4 + [trade(-1000)] * 1 + [trade(100)] * 2  # 6 of 7 win
    out = run_insights(trades)
    assert "high_win_small_gain" in out and "勝率高但賺少賠多" in out["high_win_small_gain"]
    assert "每筆交易平均虧損" in out["negative_expectancy"]  # (600 - 1000) / 7 < 0


def test_low_win_rate_with_big_wins_and_positive_expectancy() -> None:
    out = run_insights([trade(3000)] * 2 + [trade(-500)] * 3)
    assert "low_win_big_gain" in out and "positive_expectancy" in out
    assert "high_win_small_gain" not in out


def test_origin_comparison_needs_five_trades_each() -> None:
    ai = [trade(500, origin="ai")] * MIN_TRADES
    manual = [trade(-200, origin="manual")] * MIN_TRADES
    assert "AI 提案的平均每筆報酬 +0.50%" in run_insights(ai + manual)["origin_compare"]
    assert "origin_compare" not in run_insights(ai + manual[:-1])


def test_benchmark_lines_only_with_enough_days() -> None:
    from quant_signal.quant.paper_performance import Drawdown

    deep = Drawdown(-20.0, date(2026, 1, 1), date(2026, 2, 1), False, None, -5.0)
    shallow = Drawdown(-8.0, date(2026, 1, 1), date(2026, 2, 1), True, date(2026, 3, 1), 0.0)
    out = run_insights(
        [trade(1)] * 5,
        account_return=3.0,
        benchmark_return=7.5,
        account_drawdown=deep,
        benchmark_drawdown=shallow,
    )
    assert "帳戶低了 4.50 個百分點" in out["vs_benchmark"] and "deeper_drawdown" in out
    thin = run_insights([trade(1)] * 5, equity_days=5, account_return=3.0, benchmark_return=1.0)
    assert "vs_benchmark" not in thin and "thin_days" in thin


# --- service on the in-memory repository ------------------------------------------------


async def test_report_end_to_end_numbers_and_ownership() -> None:
    repo = await market_repo()
    repo.market_observations["TW"] = [
        taiex(THU, 27_000.0),
        taiex(FRI, 27_270.0),
        taiex(MON, 27_540.0),
    ]
    repo.quotes_latest["1101.TW"] = quote("1101.TW", 100, at(FRI, 9, 59))
    clock = Clock(at(FRI, 10, 0))
    service = PaperService(repo, clock=clock)
    jobs, user = PaperJobs(), new_user()
    account = (await service.create_account(user, AccountCreate(name="主帳戶"))).id

    await service.place_order(
        user, account, OrderRequest(symbol="1101.TW", side="buy", order_type="market", lots=2)
    )
    repo.quotes_latest["1101.TW"] = quote("1101.TW", 100, at(FRI, 10, 0, 5))
    await jobs.tick(repo, at(FRI, 10, 0, 6))
    repo.quotes_latest["1101.TW"] = quote("1101.TW", 103, at(FRI, 13, 30))
    await jobs.tick(repo, at(FRI, 14, 50))  # Friday's snapshot

    clock.now = at(MON, 8, 0)
    await service.transfer(
        user, account, TransferRequest(direction="in", amount=500_000, request_id=uuid4())
    )
    clock.now = at(MON, 10, 0)
    repo.quotes_latest["1101.TW"] = quote("1101.TW", 110, at(MON, 9, 59), reference=103)
    await service.place_order(
        user,
        account,
        OrderRequest(symbol="1101.TW", side="sell", order_type="market", lots=2),
    )
    repo.quotes_latest["1101.TW"] = quote("1101.TW", 110, at(MON, 10, 0, 5), reference=103)
    await jobs.tick(repo, at(MON, 10, 0, 6))

    report = await PaperPerformance(service).report(user, account, "all")
    buy, sell = sorted(await repo.list_paper_fills(account, epoch=0), key=lambda f: f.filled_at)
    cost = buy.amount + buy.commission
    expected = sell.amount - sell.commission - sell.tax - cost  # moving average, one buy
    assert report.trades.count == 1 and report.sample.closed_trades == 1
    assert report.trades.total_pnl == expected > 0
    assert report.trades.best.pnl == expected and report.trades.win_rate == 1.0
    assert report.trades.best.pnl_pct == round(expected / cost * 100, 2)
    assert report.by_origin.manual.count == 1 and report.by_origin.ai.count == 0
    assert report.sample.open_positions == 0 and not report.sample.enough_trades
    assert any(i.code == "thin_trades" for i in report.insights)
    # the 500,000 deposit is not a gain: the index only moves with trading
    assert report.points[0].account_index == 100.0
    assert report.points[-1].equity > 1_500_000
    assert report.points[-1].account_index < 110  # a 500,000 deposit would show ~ +50%
    assert (
        report.returns.benchmark_return_pct == 2.0
    )  # 27,540 / 27,000 - 1: from Thursday's close, the day before the first snapshot
    assert sum(b.count for b in report.histogram) == 1

    thursday_on = await PaperPerformance(service).report(user, account, "1m")
    assert thursday_on.since == date(2026, 10, 30) and thursday_on.trades.count == 1

    with pytest.raises(PaperNotFound):
        await PaperPerformance(service).report(new_user(), account, "all")
    with pytest.raises(PaperNotFound):
        await PaperPerformance(service).report(user, uuid4(), "all")


def test_origin_compare_says_equal_when_equal_and_no_sentence_instructs_or_predicts() -> None:
    ai = [trade(500, origin="ai")] * MIN_TRADES
    manual = [trade(500, origin="manual")] * MIN_TRADES
    assert "兩者的平均報酬相同" in run_insights(ai + manual)["origin_compare"]
    from quant_signal.quant.paper_performance import Drawdown

    deep = Drawdown(-20.0, date(2026, 1, 1), date(2026, 2, 1), False, None, -5.0)
    shallow = Drawdown(-8.0, date(2026, 1, 1), date(2026, 2, 1), True, date(2026, 3, 1), 0.0)
    samples = [
        run_insights(
            [trade(100)] * 6 + [trade(-1000)],
            account_return=3.0,
            benchmark_return=7.5,
            account_drawdown=deep,
            benchmark_drawdown=shallow,
        ),
        run_insights([trade(3000)] * 2 + [trade(-500)] * 3),
        run_insights([trade(500, origin="ai")] * 5 + [trade(-200, origin="manual")] * 5),
    ]
    banned = ("越多", "就會", "應該", "建議", "將會", "吃掉", "更大")
    for out in samples:
        for text in out.values():
            assert not any(word in text for word in banned), text


# --- the base of the return, the index source, the windows --------------------------------


async def seeded(deposit=500_000):
    """Friday: buy 2 lots and snapshot. Monday 08:00: deposit, sell, snapshot."""
    repo = await market_repo()
    repo.market_observations["TW"] = [
        taiex(THU, 27_000.0),
        taiex(FRI, 27_270.0),
        taiex(MON, 27_540.0),
    ]
    repo.quotes_latest["1101.TW"] = quote("1101.TW", 100, at(FRI, 9, 59))
    clock = Clock(at(FRI, 10, 0))
    service = PaperService(repo, clock=clock)
    jobs, user = PaperJobs(), new_user()
    account = (await service.create_account(user, AccountCreate(name="主帳戶"))).id
    await service.place_order(
        user, account, OrderRequest(symbol="1101.TW", side="buy", order_type="market", lots=2)
    )
    repo.quotes_latest["1101.TW"] = quote("1101.TW", 100, at(FRI, 10, 0, 5))
    await jobs.tick(repo, at(FRI, 10, 0, 6))
    repo.quotes_latest["1101.TW"] = quote("1101.TW", 103, at(FRI, 13, 30))
    await jobs.tick(repo, at(FRI, 14, 50))
    clock.now = at(MON, 8, 0)
    await service.transfer(
        user, account, TransferRequest(direction="in", amount=deposit, request_id=uuid4())
    )
    clock.now = at(MON, 10, 0)
    repo.quotes_latest["1101.TW"] = quote("1101.TW", 110, at(MON, 9, 59), reference=103)
    await service.place_order(
        user, account, OrderRequest(symbol="1101.TW", side="sell", order_type="market", lots=2)
    )
    repo.quotes_latest["1101.TW"] = quote("1101.TW", 110, at(MON, 10, 0, 5), reference=103)
    await jobs.tick(repo, at(MON, 10, 0, 6))
    repo.quotes_latest["1101.TW"] = quote("1101.TW", 110, at(MON, 13, 30), reference=103)
    await jobs.tick(repo, at(MON, 14, 50))
    return repo, clock, service, user, account


async def test_all_window_return_equals_the_account_header_and_counts_the_first_day() -> None:
    repo, clock, service, user, account = await seeded()
    clock.now = at(MON, 15, 0)
    header = await service.get_account(user, account)
    report = await PaperPerformance(service).report(user, account, "all")
    friday, monday = sorted(
        await repo.list_paper_snapshots(account, epoch=0), key=lambda s: s.trading_date
    )
    assert report.returns.account_return_pct == header.total_return_pct != 0
    # the base is the opening cash, so Friday's own move is in the index (not 100)
    base, first, second = report.points[0], report.points[1], report.points[2]
    assert base.base and base.account_index == 100.0 and base.equity == 1_000_000
    assert first.account_index == round(friday.equity / 1_000_000 * 100, 4) != 100.0
    # Monday: the 500,000 deposit arrives at the start of its window
    expected = friday.equity / 1_000_000 * monday.equity / (friday.equity + 500_000)
    assert second.account_index == round(expected * 100, 4)


async def test_a_window_starts_at_the_close_before_it_with_its_first_transfer_chained() -> None:
    repo, clock, service, user, account = await seeded()
    clock.now = at(date(2026, 12, 29), 12, 0)  # 1m = since 2026-11-29: Friday is before it
    report = await PaperPerformance(service).report(user, account, "1m")
    friday, monday = sorted(
        await repo.list_paper_snapshots(account, epoch=0), key=lambda s: s.trading_date
    )
    base, first = report.points[0], report.points[1]
    assert base.base and base.date == FRI and base.equity == friday.equity
    assert first.date == MON
    assert first.account_index == round(monday.equity / (friday.equity + 500_000) * 100, 4)
    # the index is rebased on Friday's close, the same previous day
    assert first.benchmark_index == round(27_540 / 27_270 * 100, 4)
    assert report.returns.base_date == FRI


async def test_a_live_point_without_its_own_index_close_has_no_benchmark() -> None:
    repo, clock, service, user, account = await seeded()
    clock.now = at(date(2026, 12, 29), 12, 0)
    report = await PaperPerformance(service).report(user, account, "1m")
    live = report.points[-1]
    assert live.date > MON and live.benchmark_index is None  # not Monday's close carried over
    returns = report.returns
    assert returns.compared_through == MON and returns.benchmark_return_pct == 0.99
    assert returns.excess_pct == round(returns.compared_account_return_pct - 0.99, 2)
    assert returns.benchmark_note and str(MON) in returns.benchmark_note


async def test_no_benchmark_comparison_when_only_the_last_day_has_an_index_close() -> None:
    repo, clock, service, user, account = await seeded()
    repo.market_observations["TW"] = [taiex(MON, 27_540.0)]  # nothing on the base days
    clock.now = at(MON, 15, 0)
    report = await PaperPerformance(service).report(user, account, "all")
    assert report.returns.benchmark_return_pct is None and report.returns.excess_pct is None
    assert report.returns.compared_from is None and report.returns.compared_through is None
    assert report.returns.benchmark_note and str(MON) in report.returns.benchmark_note
    assert all(i.code != "vs_benchmark" for i in report.insights)
    assert report.returns.account_return_pct is not None


async def test_the_comparison_starts_at_the_first_index_close_when_the_base_day_has_none() -> None:
    repo, clock, service, user, account = await seeded()
    # the base day (the session before Friday) has no index row; Friday and Monday do
    repo.market_observations["TW"] = [taiex(FRI, 27_270.0), taiex(MON, 27_540.0)]
    clock.now = at(MON, 15, 0)
    report = await PaperPerformance(service).report(user, account, "all")
    base, friday, monday = report.points[0], report.points[1], report.points[2]
    assert base.benchmark_index is None
    # the index line starts where the account is on its first close, so the two lines meet
    assert friday.benchmark_index == friday.account_index
    assert monday.benchmark_index == round(27_540 / 27_270 * friday.account_index, 4)
    returns = report.returns
    assert returns.base_date == base.date
    assert returns.compared_from == FRI and returns.compared_through == MON
    assert returns.benchmark_return_pct == 0.99
    # the account over the same two closes, not from the opening cash
    assert returns.compared_account_return_pct == round(
        monday.account_index / friday.account_index * 100 - 100, 2
    )
    assert returns.compared_account_return_pct != returns.account_return_pct
    assert returns.excess_pct == round(returns.compared_account_return_pct - 0.99, 2)
    assert returns.benchmark_note and str(FRI) in returns.benchmark_note


async def test_ytd_on_new_years_day_pulls_in_nothing_from_the_old_year() -> None:
    repo, clock, service, user, account = await seeded()
    clock.now = at(date(2027, 1, 1), 12, 0)
    report = await PaperPerformance(service).report(user, account, "ytd")
    assert report.since == date(2027, 1, 1)
    assert report.points == [] and report.sample.equity_days == 0
    assert report.returns.account_return_pct is None


async def test_benchmark_closes_never_picks_a_synthetic_row() -> None:
    from quant_signal.application.paper_market import benchmark_closes

    repo = await market_repo()
    real = [taiex(date(2026, 3, 2) + timedelta(days=i), 40_000.0 + i) for i in range(61)]
    demo_same_day = taiex(real[5].trading_date, 12_000.0).model_copy(
        update={"source": "synthetic_demo", "revision": 9}
    )
    demo_before = taiex(date(2026, 2, 20), 11_000.0).model_copy(update={"source": "synthetic_demo"})
    repo.market_observations["TW"] = [demo_same_day, demo_before, *real]
    closes = await benchmark_closes(repo, date(2026, 2, 1))
    assert closes[real[5].trading_date] == 40_005.0  # the real row, though the demo one is newer
    # 61 real dates exist: the engine's rule drops synthetic dates, so the demo-only day is absent
    assert date(2026, 2, 20) not in closes and len(closes) == 61
    # a window bound is applied after the choice
    assert min(await benchmark_closes(repo, real[10].trading_date)) == real[10].trading_date

    few = [taiex(date(2026, 3, 2) + timedelta(days=i), 40_000.0 + i) for i in range(5)]
    repo.market_observations["TW"] = [demo_before, *few]
    kept = await benchmark_closes(repo, date(2026, 2, 1))
    assert kept[date(2026, 2, 20)] == 11_000.0  # too little real history: the engine keeps it


async def test_the_trade_history_reads_fills_and_actions_once() -> None:
    repo, clock, service, user, account = await seeded()
    calls = {"fills": 0, "actions": 0}
    real_fills, real_actions = repo.list_paper_fills, repo.list_paper_corporate_actions

    async def fills(*args, **kwargs):
        calls["fills"] += 1
        return await real_fills(*args, **kwargs)

    async def actions(*args, **kwargs):
        calls["actions"] += 1
        return await real_actions(*args, **kwargs)

    repo.list_paper_fills, repo.list_paper_corporate_actions = fills, actions
    record = await repo.get_paper_account(account)
    history = await PaperPerformance(service)._history(record)
    assert calls == {"fills": 1, "actions": 1}
    assert len(history.trades) == 1 and history.open_positions == 0
