"""Paper-trading performance maths (pure): closed trades, their statistics, drawdown.

Nothing here reads a database. The equity side is fed the time-weighted index the paper
module already publishes (``application/paper_transfers.twr_index``), so deposits and
withdrawals never look like gains or losses; this module only measures that series.

Closed trades
-------------
The paper book values positions at moving-average cost (``quant/paper_book``): every sell
fill carries a realised P&L that already contains the buy commissions folded into the cost
basis, the sell commission and the transaction tax. A **closed trade** is one holding
cycle of a symbol: it opens with the buy that takes the position from zero shares and
closes with the sell that brings it back to zero (stock dividends add shares at zero cost
and so lengthen a cycle but never close one). Its P&L is the sum of the realised P&L of
the cycle's sells (``Book.realized_by_fill``, so it is the same number the fills list
shows) plus the cash dividends received during the cycle. A position still open is not a
closed trade and appears in no statistic here.

Percentages are P&L over the cycle's cost: every buy's amount plus its commission.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Literal
from uuid import UUID

from quant_signal.quant.paper_book import ActionLike, FillLike, _ordered
from quant_signal.quant.paper_calendar import local_date

Window = Literal["all", "1m", "3m", "ytd"]
WINDOWS: tuple[str, ...] = ("all", "1m", "3m", "ytd")
Origin = Literal["ai", "manual", "mixed"]

MIN_TRADES = 5  # fewer closed trades than this: statistics are shown but not interpreted
MIN_DAYS = 20  # fewer equity days than this: the benchmark comparison is not interpreted
# Bucket edges of the per-trade P&L histogram, in percent. Buckets are [lo, hi), with an
# open bucket below the first edge and one from the last edge up.
HISTOGRAM_EDGES: tuple[float, ...] = (-20, -10, -5, -3, -1, 0, 1, 3, 5, 10, 20)


# --- windows ---------------------------------------------------------------------------


def window_start(window: str, today: date) -> date | None:
    """First calendar day of the window; ``None`` for since inception."""
    if window == "all":
        return None
    if window == "ytd":
        return date(today.year, 1, 1)
    months = {"1m": 1, "3m": 3}[window]
    index = today.year * 12 + today.month - 1 - months
    year, month = divmod(index, 12)
    month += 1
    for day in range(today.day, 27, -1):  # clamp 31 Mar -> 28/29 Feb
        try:
            return date(year, month, day)
        except ValueError:
            continue
    return date(year, month, min(today.day, 28))


# --- closed trades ---------------------------------------------------------------------


@dataclass(frozen=True)
class ClosedTrade:
    symbol: str
    opened_on: date
    closed_on: date
    holding_days: int  # calendar days from the opening buy to the closing sell
    cost: int  # every buy of the cycle: amount + commission
    trading_pnl: int  # realised on the sells, fees and tax included
    dividends: int  # cash dividends received during the cycle
    pnl: int  # trading_pnl + dividends
    pnl_pct: float | None  # pnl / cost x 100
    origin: Origin  # "ai" / "manual" when every order of the cycle was, else "mixed"


@dataclass
class _Cycle:
    opened_on: date
    shares: int = 0
    cost: int = 0
    trading_pnl: int = 0
    dividends: int = 0
    sources: set[str] = field(default_factory=set)


def closed_trades(
    fills: Iterable[FillLike],
    actions: Iterable[ActionLike],
    realized: Mapping[UUID, int],
    sources: Mapping[UUID, str] | None = None,
) -> list[ClosedTrade]:
    """Closed trades of one account epoch, oldest close first.

    ``realized`` is the book's realised P&L per sell fill (``Book.realized_by_fill``, from
    ``application/paper_actions.realized_by_fill``: this module never replays fills itself).
    ``fills`` carry ``order_id``; ``sources`` maps an order id to ``"ai"`` or ``"manual"``
    (an unknown order counts as manual).
    """
    fills, actions = list(fills), list(actions)
    sources = sources or {}
    open_cycles: dict[str, _Cycle] = {}
    trades: list[ClosedTrade] = []
    for _, kind, _, item in _ordered(fills, actions):
        cycle = open_cycles.get(item.symbol)
        if kind == 0:  # a corporate action
            if cycle is not None:
                cycle.shares += item.shares_added
                cycle.dividends += item.cash_amount
            continue
        day = local_date(item.filled_at)
        source = sources.get(getattr(item, "order_id", None), "manual")
        if item.side == "buy":
            if cycle is None:
                cycle = open_cycles[item.symbol] = _Cycle(opened_on=day)
            cycle.shares += item.shares
            cycle.cost += item.amount + item.commission
            cycle.sources.add(source)
            continue
        if cycle is None or cycle.shares <= 0:
            continue  # a sell with nothing held: the book realises 0 for it
        cycle.shares -= min(item.shares, cycle.shares)
        cycle.trading_pnl += realized.get(item.id, 0)
        cycle.sources.add(source)
        if cycle.shares == 0:
            del open_cycles[item.symbol]
            trades.append(_finish(item.symbol, cycle, day))
    return trades


def _finish(symbol: str, cycle: _Cycle, closed_on: date) -> ClosedTrade:
    pnl = cycle.trading_pnl + cycle.dividends
    origin: Origin = (
        "ai" if cycle.sources == {"ai"} else "manual" if cycle.sources == {"manual"} else "mixed"
    )
    return ClosedTrade(
        symbol=symbol,
        opened_on=cycle.opened_on,
        closed_on=closed_on,
        holding_days=(closed_on - cycle.opened_on).days,
        cost=cycle.cost,
        trading_pnl=cycle.trading_pnl,
        dividends=cycle.dividends,
        pnl=pnl,
        pnl_pct=round(pnl / cycle.cost * 100, 2) if cycle.cost > 0 else None,
        origin=origin,
    )


# --- trade statistics ------------------------------------------------------------------


@dataclass(frozen=True)
class TradeStats:
    count: int
    wins: int
    losses: int
    flats: int  # exactly zero P&L: neither a win nor a loss
    win_rate: float | None  # wins / count, a ratio
    avg_win: float | None  # NT$, positive
    avg_loss: float | None  # NT$, negative
    avg_win_pct: float | None
    avg_loss_pct: float | None
    payoff_ratio: float | None  # avg_win / |avg_loss|
    profit_factor: float | None  # gross profit / gross loss; None without a loss
    expectancy: float | None  # average P&L per trade, NT$
    expectancy_pct: float | None  # average pnl_pct per trade
    avg_holding_days: float | None
    total_pnl: int
    best: ClosedTrade | None
    worst: ClosedTrade | None


def _mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _round(value: float | None, places: int = 2) -> float | None:
    return None if value is None else round(value, places)


def trade_stats(trades: Sequence[ClosedTrade]) -> TradeStats:
    wins = [t for t in trades if t.pnl > 0]
    losses = [t for t in trades if t.pnl < 0]
    gross_win = sum(t.pnl for t in wins)
    gross_loss = -sum(t.pnl for t in losses)
    avg_win = _mean([t.pnl for t in wins])
    avg_loss = _mean([t.pnl for t in losses])
    pcts = [t.pnl_pct for t in trades if t.pnl_pct is not None]
    return TradeStats(
        count=len(trades),
        wins=len(wins),
        losses=len(losses),
        flats=len(trades) - len(wins) - len(losses),
        win_rate=_round(len(wins) / len(trades), 4) if trades else None,
        avg_win=_round(avg_win),
        avg_loss=_round(avg_loss),
        avg_win_pct=_round(_mean([t.pnl_pct for t in wins if t.pnl_pct is not None])),
        avg_loss_pct=_round(_mean([t.pnl_pct for t in losses if t.pnl_pct is not None])),
        payoff_ratio=_round(avg_win / -avg_loss, 4) if avg_win and avg_loss else None,
        profit_factor=_round(gross_win / gross_loss, 4) if gross_loss > 0 else None,
        expectancy=_round(sum(t.pnl for t in trades) / len(trades)) if trades else None,
        expectancy_pct=_round(_mean(pcts)),
        avg_holding_days=_round(_mean([t.holding_days for t in trades])),
        total_pnl=sum(t.pnl for t in trades),
        best=max(trades, key=lambda t: (t.pnl, t.closed_on), default=None),
        worst=min(trades, key=lambda t: (t.pnl, -t.closed_on.toordinal()), default=None),
    )


@dataclass(frozen=True)
class Bucket:
    lo: float | None  # None: open below
    hi: float | None  # None: open above
    count: int


def pnl_histogram(
    trades: Iterable[ClosedTrade], edges: Sequence[float] = HISTOGRAM_EDGES
) -> list[Bucket]:
    """Trades per P&L-percent bucket ``[lo, hi)``; a trade without a percent is left out."""
    counts = [0] * (len(edges) + 1)
    for trade in trades:
        if trade.pnl_pct is None:
            continue
        slot = sum(1 for edge in edges if trade.pnl_pct >= edge)
        counts[slot] += 1
    bounds: list[float | None] = [None, *edges, None]
    return [Bucket(bounds[i], bounds[i + 1], counts[i]) for i in range(len(counts))]


# --- drawdown --------------------------------------------------------------------------


@dataclass(frozen=True)
class Drawdown:
    depth_pct: float  # <= 0: the worst fall from a peak, in percent
    peak_date: date | None  # the high the worst fall started from (None: never fell)
    trough_date: date | None
    recovered: bool  # a later point got back to that peak
    recovered_date: date | None
    current_pct: float  # <= 0: how far below its running peak the series is now


def max_drawdown(dates: Sequence[date], values: Sequence[float]) -> Drawdown | None:
    """Deepest peak-to-trough fall of a positive series; ``None`` when it is empty."""
    if not values:
        return None
    peak, peak_at = values[0], 0
    worst, worst_peak, worst_trough = 0.0, 0, 0
    for i, value in enumerate(values):
        if value > peak:
            peak, peak_at = value, i
        fall = value / peak - 1 if peak > 0 else 0.0
        if fall < worst:
            worst, worst_peak, worst_trough = fall, peak_at, i
    current = values[-1] / peak - 1 if peak > 0 else 0.0
    if worst == 0.0:
        return Drawdown(0.0, None, None, True, None, round(current * 100, 2))
    target = values[worst_peak]
    back = next((j for j in range(worst_trough + 1, len(values)) if values[j] >= target), None)
    return Drawdown(
        depth_pct=round(worst * 100, 2),
        peak_date=dates[worst_peak],
        trough_date=dates[worst_trough],
        recovered=back is not None,
        recovered_date=None if back is None else dates[back],
        current_pct=round(current * 100, 2),
    )


def rebase(values: Sequence[float | None]) -> list[float | None]:
    """Scale a series to 100 at its first present value (``None`` stays ``None``)."""
    base = next((v for v in values if v is not None and v > 0), None)
    if base is None:
        return [None] * len(values)
    return [None if v is None else round(v / base * 100, 4) for v in values]


def return_pct(values: Sequence[float | None]) -> float | None:
    """Total change from the first to the last present value, in percent."""
    present = [v for v in values if v is not None]
    if len(present) < 2 or present[0] <= 0:
        return None
    return round((present[-1] / present[0] - 1) * 100, 2)


# --- plain-rule commentary -------------------------------------------------------------


@dataclass(frozen=True)
class Insight:
    code: str
    text: str


def _money(value: float) -> str:
    return f"NT${abs(value):,.0f}"


def insights(
    *,
    stats: TradeStats,
    by_origin: Mapping[str, TradeStats],
    equity_days: int,
    account_return: float | None,
    benchmark_return: float | None,
    account_drawdown: Drawdown | None,
    benchmark_drawdown: Drawdown | None,
) -> list[Insight]:
    """What the numbers say, by fixed rules (no model involved). Every rule that reads a
    statistic needs at least ``MIN_TRADES`` closed trades (or ``MIN_DAYS`` equity days for
    the benchmark rules); below that the only line says the sample is too small."""
    out: list[Insight] = []
    if stats.count < MIN_TRADES:
        if stats.count == 0:
            text = "還沒有已平倉的交易，勝率與損益分布要等賣出之後才會出現。"
        else:
            text = (
                f"已平倉的交易只有 {stats.count} 筆（至少要 {MIN_TRADES} 筆才有參考價值），"
                "樣本太少，現在還下不了結論，下面的數字只是目前的紀錄。"
            )
        out.append(Insight("thin_trades", text))
    else:
        out.extend(_trade_rules(stats, by_origin))
    if equity_days < MIN_DAYS:
        out.append(
            Insight(
                "thin_days",
                f"帳戶只有 {equity_days} 個交易日的資料（至少要 {MIN_DAYS} 天），"
                "和加權指數的比較還不具參考價值。",
            )
        )
    else:
        out.extend(
            _benchmark_rules(account_return, benchmark_return, account_drawdown, benchmark_drawdown)
        )
    return out


def _trade_rules(stats: TradeStats, by_origin: Mapping[str, TradeStats]) -> list[Insight]:
    out: list[Insight] = []
    win_rate, avg_win, avg_loss = stats.win_rate, stats.avg_win, stats.avg_loss
    if win_rate is not None and avg_win is not None and avg_loss is not None:
        if win_rate > 0.5 and -avg_loss > avg_win:
            out.append(
                Insight(
                    "high_win_small_gain",
                    f"勝率高但賺少賠多：勝率 {win_rate:.0%}，但賺的時候平均只賺 "
                    f"{_money(avg_win)}，賠的時候平均賠 {_money(avg_loss)}。"
                    "少數幾筆大虧就會吃掉很多小賺。",
                )
            )
        elif win_rate < 0.5 and avg_win > -avg_loss:
            out.append(
                Insight(
                    "low_win_big_gain",
                    f"勝率不到五成（{win_rate:.0%}），但賺的時候平均賺 {_money(avg_win)}，"
                    f"賠的時候平均賠 {_money(avg_loss)}，賺的比賠的多。",
                )
            )
    if stats.expectancy is not None:
        if stats.expectancy > 0:
            out.append(
                Insight(
                    "positive_expectancy",
                    f"平均每筆賺 {_money(stats.expectancy)}（已扣手續費與交易稅）。",
                )
            )
        elif stats.expectancy < 0:
            out.append(
                Insight(
                    "negative_expectancy",
                    f"平均每筆虧 {_money(stats.expectancy)}（已含手續費與交易稅），"
                    "照目前的做法，交易越多虧得越多。",
                )
            )
    ai, manual = by_origin.get("ai"), by_origin.get("manual")
    if (
        ai is not None
        and manual is not None
        and ai.count >= MIN_TRADES
        and manual.count >= MIN_TRADES
        and ai.expectancy_pct is not None
        and manual.expectancy_pct is not None
    ):
        better = "AI 提案" if ai.expectancy_pct > manual.expectancy_pct else "自己下單"
        out.append(
            Insight(
                "origin_compare",
                f"AI 提案的平均每筆報酬 {ai.expectancy_pct:+.2f}%，自己下單 "
                f"{manual.expectancy_pct:+.2f}%，目前{better}的表現較好。",
            )
        )
    return out


def _benchmark_rules(
    account_return: float | None,
    benchmark_return: float | None,
    account_drawdown: Drawdown | None,
    benchmark_drawdown: Drawdown | None,
) -> list[Insight]:
    out: list[Insight] = []
    if account_return is not None and benchmark_return is not None:
        gap = account_return - benchmark_return
        pair = f"帳戶 {account_return:+.2f}%、加權指數 {benchmark_return:+.2f}%"
        if gap > 0:
            text = f"期間報酬：{pair}，贏過大盤 {gap:.2f} 個百分點。"
        elif gap < 0:
            text = f"期間報酬：{pair}，輸給大盤 {-gap:.2f} 個百分點。"
        else:
            text = f"期間報酬：{pair}，和大盤持平。"
        out.append(Insight("vs_benchmark", text))
    if (
        account_drawdown is not None
        and benchmark_drawdown is not None
        and account_drawdown.depth_pct < benchmark_drawdown.depth_pct - 5
    ):
        out.append(
            Insight(
                "deeper_drawdown",
                f"最大回撤 {account_drawdown.depth_pct:.2f}%，比同期加權指數的 "
                f"{benchmark_drawdown.depth_pct:.2f}% 深很多，波動比大盤更大。",
            )
        )
    return out
