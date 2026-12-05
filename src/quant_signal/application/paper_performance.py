"""Performance report of a paper account (績效報表): equity against 加權指數, drawdown and
closed-trade statistics.

Built on what the paper module already stores and defines: the equity curve with its
time-weighted index (``PaperService.equity``, one definition of a return), the benchmark
closes it uses, and the book's own realised P&L per sell. Nothing is stored for the report
and nothing calls a market-data vendor; the maths is in ``quant/paper_performance``.
"""

from __future__ import annotations

from uuid import UUID

from quant_signal.application.paper_actions import load_book, realized_by_fill
from quant_signal.application.paper_market import benchmark_closes
from quant_signal.application.paper_trading import PaperService
from quant_signal.domain.paper import EquityPoint, PaperAccountRecord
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
from quant_signal.quant.paper_calendar import local
from quant_signal.quant.paper_performance import (
    MIN_DAYS,
    MIN_TRADES,
    ClosedTrade,
    Drawdown,
    TradeStats,
    closed_trades,
    insights,
    max_drawdown,
    pnl_histogram,
    rebase,
    return_pct,
    trade_stats,
    window_start,
)

RECENT_TRADES = 20
ALL_DAYS = 3650  # the longest span PaperService.equity serves


class PaperPerformance:
    def __init__(self, service: PaperService) -> None:
        self.service = service

    async def report(self, user_id: UUID, account_id: UUID, window: str) -> PerformanceReport:
        service = self.service
        account = await service._own(user_id, account_id)  # a stranger's id is a missing one
        today = local(service.clock()).date()
        since = window_start(window, today)
        days = ALL_DAYS if since is None else max(1, (today - since).days)
        curve = await service.equity(user_id, account_id, days)
        points = await self._points(curve.points, today)

        trades, open_positions = await self._trades(account)
        if since is not None:
            trades = [t for t in trades if t.closed_on >= since]
        overall = trade_stats(trades)
        by_origin = {o: trade_stats([t for t in trades if t.origin == o]) for o in _ORIGINS}

        dates = [p.date for p in points]
        account_index = [p.account_index for p in points]
        benchmark_index = [p.benchmark_index for p in points]
        account_dd = max_drawdown(dates, account_index)
        bench_pairs = [(d, v) for d, v in zip(dates, benchmark_index, strict=True) if v is not None]
        benchmark_dd = max_drawdown([d for d, _ in bench_pairs], [v for _, v in bench_pairs])
        account_ret = return_pct(account_index)
        benchmark_ret = return_pct(benchmark_index)
        running = _running_drawdown(account_index)
        for point, depth in zip(points, running, strict=True):
            point.drawdown_pct = depth

        ordered = sorted(trades, key=lambda t: (t.closed_on, t.symbol), reverse=True)
        return PerformanceReport(
            account_id=account.id,
            window=window,  # type: ignore[arg-type]
            since=since,
            as_of=today,
            sample=Sample(
                closed_trades=overall.count,
                equity_days=len(points),
                min_trades=MIN_TRADES,
                min_days=MIN_DAYS,
                enough_trades=overall.count >= MIN_TRADES,
                enough_days=len(points) >= MIN_DAYS,
                open_positions=open_positions,
            ),
            returns=ReturnSummary(
                start=dates[0] if dates else None,
                end=dates[-1] if dates else None,
                account_return_pct=account_ret,
                benchmark_return_pct=benchmark_ret,
                excess_pct=(
                    None
                    if account_ret is None or benchmark_ret is None
                    else round(account_ret - benchmark_ret, 2)
                ),
                account_drawdown=_drawdown(account_dd),
                benchmark_drawdown=_drawdown(benchmark_dd),
            ),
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
                    equity_days=len(points),
                    account_return=account_ret,
                    benchmark_return=benchmark_ret,
                    account_drawdown=account_dd,
                    benchmark_drawdown=benchmark_dd,
                )
            ],
        )

    async def _points(self, curve: list[EquityPoint], today) -> list[PerformancePoint]:
        """The curve with the benchmark rebased to the same start. A snapshot written
        before the index close existed gets it from the stored index closes by date."""
        if not curve:
            return []
        closes = await benchmark_closes(self.service.repo, curve[0].date, curve[-1].date)
        benchmark = rebase([p.benchmark_close or closes.get(p.date) for p in curve])
        return [
            PerformancePoint(
                date=p.date,
                equity=p.equity,
                account_index=p.twr_index if p.twr_index is not None else 100.0,
                benchmark_index=b,
                net_transfer=p.net_transfer,
                drawdown_pct=0.0,
            )
            for p, b in zip(curve, benchmark, strict=True)
        ]

    async def _trades(self, account: PaperAccountRecord) -> tuple[list[ClosedTrade], int]:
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
        realized = realized_by_fill(fills, actions)
        trades = closed_trades(fills, actions, realized, sources)
        book = await load_book(repo, account.id, account.epoch)
        return trades, len(book.open_positions())


_ORIGINS = ("ai", "manual", "mixed")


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
