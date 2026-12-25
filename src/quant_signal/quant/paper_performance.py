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
from decimal import Decimal
from typing import Literal
from uuid import UUID

from quant_signal.quant.paper_book import ActionLike, FillLike, _ordered
from quant_signal.quant.paper_calendar import local_date

Window = Literal["all", "1m", "3m", "ytd"]
WINDOWS: tuple[str, ...] = ("all", "1m", "3m", "ytd")
Origin = Literal["ai", "manual", "playbook", "mixed"]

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
    origin: Origin  # the source every order of the cycle had, else "mixed"


@dataclass
class _Cycle:
    opened_on: date
    shares: int = 0
    cost: int = 0
    trading_pnl: int = 0
    dividends: int = 0
    sources: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class TradeHistory:
    trades: list[ClosedTrade]  # oldest close first
    open_positions: int  # cycles still open: symbols held at the end of the history


def closed_trades(
    fills: Iterable[FillLike],
    actions: Iterable[ActionLike],
    realized: Mapping[UUID, int],
    sources: Mapping[UUID, str] | None = None,
) -> list[ClosedTrade]:
    return trade_history(fills, actions, realized, sources).trades


def trade_history(
    fills: Iterable[FillLike],
    actions: Iterable[ActionLike],
    realized: Mapping[UUID, int],
    sources: Mapping[UUID, str] | None = None,
) -> TradeHistory:
    """Closed trades of one account epoch, oldest close first, and how many cycles are open.

    ``realized`` is the book's realised P&L per sell fill (``Book.realized_by_fill``, from
    ``application/paper_actions.realized_by_fill``: this module never replays fills itself).
    ``fills`` carry ``order_id``; ``sources`` maps an order id to its source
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
    return TradeHistory(trades, len(open_cycles))


def _finish(symbol: str, cycle: _Cycle, closed_on: date) -> ClosedTrade:
    pnl = cycle.trading_pnl + cycle.dividends
    only = next(iter(cycle.sources)) if len(cycle.sources) == 1 else None
    origin: Origin = only if only in ("ai", "manual", "playbook") else "mixed"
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
    """Trades per P&L-percent bucket ``[lo, hi)``; a trade without a percent is left out.

    A trade with exactly zero P&L sits in its own zero-width bucket ``[0, 0]`` right
    before the first bucket of gains, so it is never counted as a profit (it matches
    ``TradeStats.flats``). A loss that rounds to -0.00% stays on the loss side of zero
    and a gain that rounds to 0.00% on the gain side.
    """
    counts = [0] * (len(edges) + 1)
    flat = 0
    for trade in trades:
        if trade.pnl_pct is None:
            continue
        if trade.pnl == 0:
            flat += 1
            continue
        pct = trade.pnl_pct
        if trade.pnl < 0 and pct >= 0:
            pct = -0.001
        elif trade.pnl > 0 and pct < 0:
            pct = 0.0
        counts[sum(1 for edge in edges if pct >= edge)] += 1
    bounds: list[float | None] = [None, *edges, None]
    buckets = [Bucket(bounds[i], bounds[i + 1], counts[i]) for i in range(len(counts))]
    at_zero = next((i for i, b in enumerate(buckets) if b.lo == 0), len(buckets))
    buckets.insert(at_zero, Bucket(0.0, 0.0, flat))
    return buckets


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


# --- time-weighted index against a base before the window ----------------------------


def window_index(factors: Sequence[Decimal | float], start: int) -> list[float]:
    """Index (100 = the close before ``factors[start]``) after each daily factor from ``start``.

    ``factors`` are the account's daily time-weighted factors from the opening cash on
    (``application.paper_transfers.twr_factors``), so ``start = 0`` measures from the opening
    cash and a later ``start`` from the close of the point before the window: the window's
    first step, its transfers included, is chained like any other.
    """
    base = Decimal(1)
    for factor in factors[:start]:
        base *= Decimal(factor)
    out: list[float] = []
    running = base
    for factor in factors[start:]:
        running *= Decimal(factor)
        out.append(round(float(running / base * 100), 4))
    return out


def benchmark_index(base_close: float | None, closes: Sequence[float | None]) -> list[float | None]:
    """The index closes rebased to 100 at ``base_close`` (the close of the base day);
    ``None`` where a day has no close, and everywhere without a base close."""
    if base_close is None or base_close <= 0:
        return [None] * len(closes)
    return [None if c is None else round(c / base_close * 100, 4) for c in closes]


@dataclass(frozen=True)
class Comparison:
    """Account and index over the SAME period: the base day through the last day on which
    both have a value."""

    through: date | None
    account_return_pct: float | None
    benchmark_return_pct: float | None
    excess_pct: float | None


def compare_period(
    dates: Sequence[date], account: Sequence[float], benchmark: Sequence[float | None]
) -> Comparison:
    last = max((i for i, v in enumerate(benchmark) if v is not None), default=None)
    if last is None:
        return Comparison(None, None, None, None)
    account_ret = round(account[last] - 100, 2)
    benchmark_ret = round(float(benchmark[last]) - 100, 2)  # type: ignore[arg-type]
    excess = round(account_ret - benchmark_ret, 2)
    return Comparison(dates[last], account_ret, benchmark_ret, excess)


# --- plain-rule commentary -------------------------------------------------------------
# Every sentence states what the numbers are; none tells the reader what to do or what
# will happen.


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
    the benchmark rules); below that the only line says the sample is too small.
    ``account_return`` / ``benchmark_return`` are over the same period (``compare_period``)."""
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
                    f"勝率高但賺少賠多：勝率 {win_rate:.0%}，賺的交易平均賺 {_money(avg_win)}，"
                    f"賠的交易平均賠 {_money(avg_loss)}，每筆賠的金額比每筆賺的大。",
                )
            )
        elif win_rate < 0.5 and avg_win > -avg_loss:
            out.append(
                Insight(
                    "low_win_big_gain",
                    f"勝率不到五成（{win_rate:.0%}），賺的交易平均賺 {_money(avg_win)}，"
                    f"賠的交易平均賠 {_money(avg_loss)}，每筆賺的金額比每筆賠的大。",
                )
            )
    if stats.expectancy is not None:
        if stats.expectancy > 0:
            out.append(
                Insight(
                    "positive_expectancy",
                    f"每筆交易平均獲利 {_money(stats.expectancy)}（已扣手續費與交易稅）。",
                )
            )
        elif stats.expectancy < 0:
            out.append(
                Insight(
                    "negative_expectancy",
                    f"每筆交易平均虧損 {_money(stats.expectancy)}（已含手續費與交易稅）。",
                )
            )
        else:
            out.append(Insight("flat_expectancy", "每筆交易平均損益為 0。"))
    ai, manual = by_origin.get("ai"), by_origin.get("manual")
    if (
        ai is not None
        and manual is not None
        and ai.count >= MIN_TRADES
        and manual.count >= MIN_TRADES
        and ai.expectancy_pct is not None
        and manual.expectancy_pct is not None
    ):
        head = (
            f"AI 提案的平均每筆報酬 {ai.expectancy_pct:+.2f}%（{ai.count} 筆），"
            f"自己下單 {manual.expectancy_pct:+.2f}%（{manual.count} 筆），"
        )
        if ai.expectancy_pct > manual.expectancy_pct:
            tail = "AI 提案的平均報酬較高。"
        elif ai.expectancy_pct < manual.expectancy_pct:
            tail = "自己下單的平均報酬較高。"
        else:
            tail = "兩者的平均報酬相同。"
        out.append(Insight("origin_compare", head + tail))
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
            text = f"同一段期間報酬：{pair}，帳戶高出 {gap:.2f} 個百分點。"
        elif gap < 0:
            text = f"同一段期間報酬：{pair}，帳戶低了 {-gap:.2f} 個百分點。"
        else:
            text = f"同一段期間報酬：{pair}，兩者相同。"
        out.append(Insight("vs_benchmark", text))
    if (
        account_drawdown is not None
        and benchmark_drawdown is not None
        and account_drawdown.depth_pct < benchmark_drawdown.depth_pct - 5
    ):
        out.append(
            Insight(
                "deeper_drawdown",
                f"最大回撤：帳戶 {account_drawdown.depth_pct:.2f}%，同期加權指數 "
                f"{benchmark_drawdown.depth_pct:.2f}%，帳戶的回落幅度較深。",
            )
        )
    return out
