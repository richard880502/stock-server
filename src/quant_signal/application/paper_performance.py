"""Performance report of a paper account (績效報表): equity against 加權指數, drawdown and
closed-trade statistics.

Built on what the paper module already stores and defines: the equity curve with its
time-weighted index (``PaperService.equity``, one definition of a return), the benchmark
closes it uses, and the book's own realised P&L per sell. Nothing is stored for the report
and nothing calls a market-data vendor; the maths is in ``quant/paper_performance``.
"""

from __future__ import annotations

from datetime import date
from uuid import UUID

from quant_signal.application.paper_actions import realized_by_fill
from quant_signal.application.paper_market import benchmark_closes
from quant_signal.application.paper_trading import PaperService
from quant_signal.application.paper_transfers import twr_factors
from quant_signal.domain.paper import PaperAccountRecord
from quant_signal.domain.paper_performance import (
    ClosedTradeOut,
    DrawdownInfo,
    HistogramBucket,
    InsightOut,
    OriginStats,
    PerformancePoint,
    PerformanceReport,
    ReturnSummary,
    Sample,
    TradeStatsOut,
)
from quant_signal.quant.paper_calendar import local, previous_trading_day
from quant_signal.quant.paper_performance import (
    MIN_DAYS,
    MIN_TRADES,
    ClosedTrade,
    Drawdown,
    TradeHistory,
    TradeStats,
    benchmark_index,
    compare_period,
    insights,
    max_drawdown,
    pnl_histogram,
    trade_history,
    trade_stats,
    window_index,
    window_start,
)

RECENT_TRADES = 20
ALL_DAYS = 3650  # the longest span PaperService.equity serves


class PaperPerformance:
    def __init__(self, service: PaperService) -> None:
        self.service = service

    async def report(self, user_id: UUID, account_id: UUID, window: str) -> PerformanceReport:
        service = self.service
        account = await service._readable(user_id, account_id)  # a stranger's id is 404
        today = local(service.clock()).date()
        since = window_start(window, today)

        history = await self._history(account)
        trades = history.trades
        if since is not None:
            trades = [t for t in trades if t.closed_on >= since]
        overall = trade_stats(trades)
        by_origin = {o: trade_stats([t for t in trades if t.origin == o]) for o in _ORIGINS}

        curve = (await service.equity(user_id, account_id, ALL_DAYS)).points
        # The account's daily factors chain from the opening cash, exactly like the account
        # header's total return; a window just starts the product at the point before it.
        factors = twr_factors(
            account.initial_cash,
            [(p.equity - p.post_close_transfer, p.net_transfer) for p in curve],
        )
        first = (
            0
            if since is None
            else next((i for i, p in enumerate(curve) if p.date >= since), len(curve))
        )
        inside = curve[first:]
        index = window_index(factors, first)

        points: list[PerformancePoint] = []
        notes = _window_notes(window, since)
        returns = ReturnSummary(
            start=None,
            end=None,
            base_date=None,
            account_return_pct=None,
            compared_from=None,
            compared_through=None,
            compared_account_return_pct=None,
            benchmark_return_pct=None,
            excess_pct=None,
            benchmark_note=None,
            account_drawdown=None,
            benchmark_drawdown=None,
        )
        comparison_account = comparison_benchmark = None
        account_dd = benchmark_dd = None
        if inside:
            before = curve[first - 1] if first > 0 else None
            base_date = before.date if before else previous_trading_day(inside[0].date)
            base_equity = before.equity if before else account.initial_cash
            # Only the stored index rows, chosen by ``benchmark_closes``; a live point gets
            # no value until its own close exists, never an earlier day's.
            closes = await benchmark_closes(service.repo, base_date, inside[-1].date)
            dates = [p.date for p in inside]
            series = [100.0, *index]
            all_dates = [base_date, *dates]
            all_closes = [closes.get(d) for d in all_dates]
            # The comparison starts at the base day. When the index has no close there (a
            # gap in the stored rows), it starts at the first day that has one instead, and
            # the account is measured from that same close, so both cover one period.
            anchor = next((i for i, c in enumerate(all_closes) if c), None)
            bench_series: list[float | None] = [None] * len(series)
            if anchor is not None:
                scaled = benchmark_index(all_closes[anchor], all_closes[anchor:])
                bench_series[anchor:] = [
                    None if v is None else round(v * series[anchor] / 100, 4) for v in scaled
                ]
            bench = bench_series[1:]
            running = _running_drawdown(series)
            points.append(
                PerformancePoint(
                    date=base_date,
                    equity=base_equity,
                    account_index=100.0,
                    benchmark_index=bench_series[0],
                    drawdown_pct=0.0,
                    base=True,
                )
            )
            for i, p in enumerate(inside):
                points.append(
                    PerformancePoint(
                        date=p.date,
                        equity=p.equity,
                        account_index=index[i],
                        benchmark_index=bench[i],
                        net_transfer=p.net_transfer,
                        drawdown_pct=running[i + 1],
                    )
                )
            account_dd = max_drawdown(all_dates, series)
            pairs = [(d, v) for d, v in zip(all_dates, bench_series, strict=True) if v is not None]
            benchmark_dd = max_drawdown([d for d, _ in pairs], [v for _, v in pairs])
            compared_from = None if anchor is None else all_dates[anchor]
            if anchor is None:
                compared = compare_period([], [], [])
            else:
                level = series[anchor]
                compared = compare_period(
                    all_dates[anchor + 1 :],
                    [round(v / level * 100, 4) for v in series[anchor + 1 :]],
                    [
                        None if v is None else round(v / level * 100, 4)
                        for v in bench_series[anchor + 1 :]
                    ],
                )
            comparison_account, comparison_benchmark = (
                compared.account_return_pct,
                compared.benchmark_return_pct,
            )
            returns = ReturnSummary(
                start=dates[0],
                end=dates[-1],
                base_date=base_date,
                account_return_pct=round(index[-1] - 100, 2),
                compared_from=compared_from if compared.through else None,
                compared_through=compared.through,
                compared_account_return_pct=compared.account_return_pct,
                benchmark_return_pct=compared.benchmark_return_pct,
                excess_pct=compared.excess_pct,
                benchmark_note=_benchmark_note(
                    base_date, compared_from, dates, bench, compared.through
                ),
                account_drawdown=_drawdown(account_dd),
                benchmark_drawdown=_drawdown(benchmark_dd),
            )

        ordered = sorted(trades, key=lambda t: (t.closed_on, t.symbol), reverse=True)
        return PerformanceReport(
            account_id=account.id,
            window=window,  # type: ignore[arg-type]
            since=since,
            as_of=today,
            sample=Sample(
                closed_trades=overall.count,
                equity_days=len(inside),
                min_trades=MIN_TRADES,
                min_days=MIN_DAYS,
                enough_trades=overall.count >= MIN_TRADES,
                enough_days=len(inside) >= MIN_DAYS,
                open_positions=history.open_positions,
            ),
            returns=returns,
            points=points,
            trades=_stats(overall),
            by_origin=OriginStats(**{o: _stats(by_origin[o]) for o in _ORIGINS}),
            histogram=[
                HistogramBucket(lo=b.lo, hi=b.hi, count=b.count) for b in pnl_histogram(trades)
            ],
            recent_trades=[_trade(t) for t in ordered[:RECENT_TRADES]],
            insights=[
                InsightOut(code=i.code, text=i.text)
                for i in insights(
                    stats=overall,
                    by_origin=by_origin,
                    equity_days=len(inside),
                    account_return=comparison_account,
                    benchmark_return=comparison_benchmark,
                    account_drawdown=account_dd,
                    benchmark_drawdown=benchmark_dd,
                )
            ],
            notes=notes,
        )

    async def _history(self, account: PaperAccountRecord) -> TradeHistory:
        """Fills, corporate actions and order sources, each read once."""
        repo = self.service.repo
        fills = await repo.list_paper_fills(account.id, epoch=account.epoch)
        actions = await repo.list_paper_corporate_actions(account.id, epoch=account.epoch)
        sources: dict[UUID, str] = {}
        offset = 0
        while True:  # the source (AI proposal or user) lives on the order, not the fill
            page, total = await repo.list_paper_orders(
                account.id, statuses=["filled"], epoch=account.epoch, limit=200, offset=offset
            )
            sources.update({o.id: o.source for o in page})
            offset += len(page)
            if not page or offset >= total:
                break
        return trade_history(fills, actions, realized_by_fill(fills, actions), sources)


_ORIGINS = ("ai", "manual", "playbook", "mixed")


def _window_notes(window: str, since: date | None) -> list[str]:
    if since is None:
        start = "報酬從帳戶目前這一期的起始資金算起"
    else:
        start = f"報酬從 {since} 之前最後一個交易日的收盤算起"
    return [
        f"{start}，是時間加權報酬：入金與出金不算賺賠，和帳戶頁的總報酬用同一種算法。",
        "交易統計取這段期間內賣出了結的交易；這些交易的損益有一部分可能是區間開始前就累積的，"
        "所以交易統計和上面的報酬不是同一個起算點。",
        "一筆交易 ＝ 從買進到全部賣出的一個來回，損益含手續費、證交稅與期間收到的現金股利；"
        "還抱著的持股不算。",
    ]


def _benchmark_note(
    base_date: date,
    compared_from: date | None,
    dates: list[date],
    bench: list[float | None],
    through: date | None,
) -> str | None:
    if compared_from is None:
        return "這段期間還沒有加權指數的收盤資料，無法與大盤比較。"
    moved = compared_from != base_date
    if through is None:
        if moved:
            return (
                f"加權指數在 {base_date} 沒有收盤資料，最早的一筆是 {compared_from}；"
                "之後還沒有下一筆收盤，暫時無法與大盤比較。"
            )
        return "這段期間還沒有加權指數的收盤資料，無法與大盤比較。"
    parts: list[str] = []
    if moved:
        parts.append(
            f"加權指數在 {base_date} 沒有收盤資料，與大盤的比較改從 {compared_from} 的收盤算起，"
            "帳戶也從同一天算，所以和上面的帳戶報酬不是同一段期間。"
        )
    if through < dates[-1]:
        parts.append(f"加權指數的收盤資料只到 {through}，與大盤的比較只算到這一天。")
    missing = sum(
        1 for d, v in zip(dates, bench, strict=True) if v is None and compared_from < d <= through
    )
    if missing:
        parts.append(
            f"有 {missing} 天沒有加權指數收盤資料，圖上不畫這些日子的大盤線；比較以起點與終點為準。"
        )
    return "".join(parts) or None


def _running_drawdown(index: list[float]) -> list[float]:
    out: list[float] = []
    peak = 0.0
    for value in index:
        peak = max(peak, value)
        out.append(round((value / peak - 1) * 100, 2) if peak > 0 else 0.0)
    return out


def _drawdown(value: Drawdown | None) -> DrawdownInfo | None:
    if value is None:
        return None
    return DrawdownInfo(
        depth_pct=value.depth_pct,
        peak_date=value.peak_date,
        trough_date=value.trough_date,
        recovered=value.recovered,
        recovered_date=value.recovered_date,
        current_pct=value.current_pct,
    )


def _trade(trade: ClosedTrade) -> ClosedTradeOut:
    return ClosedTradeOut(
        symbol=trade.symbol,
        opened_on=trade.opened_on,
        closed_on=trade.closed_on,
        holding_days=trade.holding_days,
        cost=trade.cost,
        trading_pnl=trade.trading_pnl,
        dividends=trade.dividends,
        pnl=trade.pnl,
        pnl_pct=trade.pnl_pct,
        origin=trade.origin,
    )


def _stats(stats: TradeStats) -> TradeStatsOut:
    return TradeStatsOut(
        count=stats.count,
        wins=stats.wins,
        losses=stats.losses,
        flats=stats.flats,
        win_rate=stats.win_rate,
        avg_win=stats.avg_win,
        avg_loss=stats.avg_loss,
        avg_win_pct=stats.avg_win_pct,
        avg_loss_pct=stats.avg_loss_pct,
        payoff_ratio=stats.payoff_ratio,
        profit_factor=stats.profit_factor,
        expectancy=stats.expectancy,
        expectancy_pct=stats.expectancy_pct,
        avg_holding_days=stats.avg_holding_days,
        total_pnl=stats.total_pnl,
        best=None if stats.best is None else _trade(stats.best),
        worst=None if stats.worst is None else _trade(stats.worst),
    )
