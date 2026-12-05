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
    closed_trades,
    insights,
    max_drawdown,
    pnl_histogram,
    rebase,
    return_pct,
    trade_stats,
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
    buckets = pnl_histogram([trade(0, pct=p) for p in pcts])
    by_range = {(b.lo, b.hi): b.count for b in buckets}
    assert by_range[(None, -20)] == 1  # -25
    assert by_range[(-20, -10)] == 1  # -20 sits on the lower edge
    assert by_range[(-1, 0)] == 1  # -0.5
    assert by_range[(0, 1)] == 2  # 0 and 0.99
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


def test_rebase_and_return_skip_missing_values() -> None:
    assert rebase([None, 200, 210, None, 250]) == [None, 100.0, 105.0, None, 125.0]
    assert return_pct([None, 200, 210, None, 250]) == 25.0
    assert return_pct([100]) is None and rebase([None]) == [None]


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
    assert "negative_expectancy" in out  # (600 - 1000) / 7 < 0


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
    assert "輸給大盤 4.50 個百分點" in out["vs_benchmark"] and "deeper_drawdown" in out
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
    assert report.returns.benchmark_return_pct == 0.99  # 27,540 / 27,270 - 1, from Friday's base
    assert sum(b.count for b in report.histogram) == 1

    thursday_on = await PaperPerformance(service).report(user, account, "1m")
    assert thursday_on.since == date(2026, 10, 30) and thursday_on.trades.count == 1

    with pytest.raises(PaperNotFound):
        await PaperPerformance(service).report(new_user(), account, "all")
    with pytest.raises(PaperNotFound):
        await PaperPerformance(service).report(user, uuid4(), "all")
