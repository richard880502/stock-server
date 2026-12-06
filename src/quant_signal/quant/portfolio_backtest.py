"""Pure portfolio simulation for a rebalanced top-N list.

No I/O, no database, no pydantic. The caller supplies the sessions, the daily returns of the
symbols it cares about and the days on which a new list was chosen; this module only walks the
calendar and turns that into the equity curve the report shows. Returns are fractions
(0.05 = +5%) and percentages are in percent units (1.5 = 1.5%).

The model is deliberately simple: a list chosen after the close of day ``d`` is traded at the
close of session ``d + lag``, from that close on the portfolio holds the chosen symbols in equal
weights, and those weights drift with prices until the next switch takes effect. Before the first
switch the portfolio is in cash, and an empty pick list means all cash.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date

import numpy as np

__all__ = [
    "BUY_COST_PCT",
    "LAG",
    "MIN_VOLATILITY_DAYS",
    "SELL_COST_PCT",
    "TRADING_DAYS",
    "PortfolioPoint",
    "PortfolioResult",
    "Rebalance",
    "max_drawdown_pct",
    "simulate",
]

LAG = 1
BUY_COST_PCT = 0.1425
SELL_COST_PCT = 0.4425
MIN_VOLATILITY_DAYS = 20
TRADING_DAYS = 252


@dataclass(frozen=True)
class Rebalance:
    """One chosen list: decided after ``day``'s close, traded at the close of ``day + lag``."""

    day: date
    picks: tuple[str, ...]


@dataclass(frozen=True)
class PortfolioPoint:
    """The portfolio at the close of one session, after that day's switch if there was one."""

    day: date
    equity: float
    benchmark: float
    holdings: int


@dataclass(frozen=True)
class PortfolioResult:
    """Everything the report needs about one simulated portfolio.

    ``cost_paid_pct`` is the sum of the cost deductions, each taken against the equity at the
    moment it was charged, expressed in percent of the starting equity.

    ``periods`` counts the holding periods. Period ``k`` runs from the close of switch ``k``'s
    session, before that switch's cost, to the close of switch ``k + 1``'s session, before its
    cost, and the last one runs to the final session's equity. A switch on the final session has
    no session after it and opens no period. ``period_win_share`` is the share of periods whose
    portfolio return is strictly greater than the benchmark's over the same span, and is None
    when there is no period.
    """

    points: tuple[PortfolioPoint, ...]
    rebalances: int
    total_return_pct: float
    benchmark_return_pct: float
    excess_return_pct: float
    max_drawdown_pct: float
    benchmark_max_drawdown_pct: float
    volatility_pct: float | None
    avg_turnover: float
    cost_paid_pct: float
    periods: int
    period_win_share: float | None


def simulate(
    sessions: Sequence[date],
    returns: Mapping[str, np.ndarray],
    benchmark: np.ndarray,
    rebalances: Sequence[Rebalance],
    *,
    lag: int = LAG,
    buy_cost_pct: float = BUY_COST_PCT,
    sell_cost_pct: float = SELL_COST_PCT,
) -> PortfolioResult | None:
    """Simulate the portfolio, or None when no rebalance takes effect.

    ``returns`` maps a symbol to its daily returns aligned to ``sessions`` (nan means no row that
    day, which counts as 0 while the stock is held). The session on which a switch takes effect
    still belongs to the old holdings: the switch happens at that close, so the new list only
    starts earning on the next session.

    Each switch opens a holding period that runs to the next switch's session and holds that
    switch's own cost, so the product of (1 + period return) over all periods is the final
    equity. A switch on the final session opens no period.
    """
    switches = _switches(sessions, rebalances, lag)
    if not switches:
        return None

    columns = {symbol: np.asarray(values, dtype=float) for symbol, values in returns.items()}
    bench_values = np.asarray(benchmark, dtype=float)
    total = len(sessions)
    start = switches[0][0]
    switch_at = dict(switches)

    equity = 1.0
    bench = 1.0
    weights: dict[str, float] = {}
    points: list[PortfolioPoint] = []
    equity_curve: list[float] = []
    bench_curve: list[float] = []
    turnovers: list[float] = []
    costs: list[float] = []
    before_cost: list[float] = []

    for index in range(start, total):
        if index > start:
            equity, weights = _drift(equity, weights, columns, index)
            bench *= 1.0 + _at(bench_values, index)

        picks = switch_at.get(index)
        if picks is not None:
            # The equity a period starts from is the one before this switch's cost is taken.
            before_cost.append(equity)
            held = _tradable(picks, columns, index)
            new_weights = {symbol: 1.0 / len(held) for symbol in held}
            buys, sells = _sides(weights, new_weights)
            cost = buys * buy_cost_pct / 100.0 + sells * sell_cost_pct / 100.0
            costs.append(cost * equity * 100.0)
            equity *= 1.0 - cost
            weights = new_weights
            turnovers.append((buys + sells) / 2.0)

        equity_curve.append(equity)
        bench_curve.append(bench)
        points.append(
            PortfolioPoint(
                day=sessions[index],
                equity=round(equity, 6),
                benchmark=round(bench, 6),
                holdings=len(weights),
            )
        )

    # Period k runs from the close of switch k's session before its cost to the close of switch
    # k + 1's session before its cost: it holds that cost and the returns the new list earned.
    # The last period runs to the final session's equity. A switch on the final session has no
    # session after it, so it opens no period.
    starts = [index for index, _ in switches]
    counted = [index for index in starts if index < total - 1]
    wins = 0
    for position, start_index in enumerate(counted):
        first = start_index - start
        if position + 1 < len(counted):
            last = counted[position + 1] - start
        else:
            last = total - 1 - start
        portfolio = _ratio(equity_curve[last], before_cost[position]) - 1.0
        benchmark_move = _ratio(bench_curve[last], bench_curve[first]) - 1.0
        if portfolio > benchmark_move:
            wins += 1
    periods = len(counted)

    final_equity = equity_curve[-1]
    final_bench = bench_curve[-1]
    total_return_pct = (final_equity - 1.0) * 100.0
    benchmark_return_pct = (final_bench - 1.0) * 100.0
    daily = _daily_returns(equity_curve)

    return PortfolioResult(
        points=tuple(points),
        rebalances=len(switches),
        total_return_pct=round(total_return_pct, 4),
        benchmark_return_pct=round(benchmark_return_pct, 4),
        excess_return_pct=round(total_return_pct - benchmark_return_pct, 4),
        max_drawdown_pct=max_drawdown_pct(equity_curve),
        benchmark_max_drawdown_pct=max_drawdown_pct(bench_curve),
        volatility_pct=(
            None
            if len(daily) < MIN_VOLATILITY_DAYS
            else round(float(np.std(daily, ddof=1)) * math.sqrt(TRADING_DAYS) * 100.0, 4)
        ),
        avg_turnover=round(float(np.mean(turnovers)), 4) if turnovers else 0.0,
        cost_paid_pct=round(sum(costs), 4),
        periods=periods,
        period_win_share=None if not periods else round(wins / periods, 4),
    )


def max_drawdown_pct(values: Sequence[float]) -> float:
    """The most negative peak-to-trough move of a value series, in percent.

    0.0 for fewer than two values and for a series that never falls below an earlier peak.
    """
    if len(values) < 2:
        return 0.0
    peak = float(values[0])
    worst = 0.0
    for value in values:
        number = float(value)
        peak = max(peak, number)
        if peak > 0.0:
            worst = min(worst, number / peak - 1.0)
    return round(worst * 100.0, 4)


def _switches(
    sessions: Sequence[date], rebalances: Sequence[Rebalance], lag: int
) -> list[tuple[int, tuple[str, ...]]]:
    """The rebalances that take effect, as (session index, picks) in day order.

    A rebalance whose day is not a session, or whose effective session is past the last one, is
    dropped. Two rebalances on the same day collapse into the one that came later in the input.
    """
    index_of = {day: index for index, day in enumerate(sessions)}
    latest: dict[date, Rebalance] = {}
    for rebalance in rebalances:
        if rebalance.day in index_of:
            latest[rebalance.day] = rebalance

    chosen: list[tuple[int, tuple[str, ...]]] = []
    for day in sorted(latest):
        index = index_of[day] + lag
        if 0 <= index < len(sessions):
            chosen.append((index, latest[day].picks))
    return chosen


def _drift(
    equity: float,
    weights: Mapping[str, float],
    columns: Mapping[str, np.ndarray],
    index: int,
) -> tuple[float, dict[str, float]]:
    """Apply one session's returns to the holdings and let the weights drift with the prices."""
    if not weights:
        return equity, {}
    portfolio_return = 0.0
    drifted: dict[str, float] = {}
    for symbol, weight in weights.items():
        value = _at(columns[symbol], index)
        portfolio_return += weight * value
        drifted[symbol] = weight * (1.0 + value)
    equity *= 1.0 + portfolio_return
    total = sum(drifted.values())
    if total <= 0.0:
        return equity, {}
    return equity, {symbol: value / total for symbol, value in drifted.items()}


def _tradable(
    picks: Sequence[str], columns: Mapping[str, np.ndarray], index: int
) -> tuple[str, ...]:
    """The picks that could actually be bought at the close of ``index``, duplicates removed."""
    held: list[str] = []
    for symbol in picks:
        if symbol in held:
            continue
        column = columns.get(symbol)
        if column is None or index >= len(column):
            continue
        if not math.isfinite(float(column[index])):
            continue
        held.append(symbol)
    return tuple(held)


def _sides(old: Mapping[str, float], new: Mapping[str, float]) -> tuple[float, float]:
    """Buys and sells of a switch, as fractions of the portfolio value."""
    symbols = set(old) | set(new)
    buys = sum(max(0.0, new.get(symbol, 0.0) - old.get(symbol, 0.0)) for symbol in symbols)
    sells = sum(max(0.0, old.get(symbol, 0.0) - new.get(symbol, 0.0)) for symbol in symbols)
    return buys, sells


def _daily_returns(values: Sequence[float]) -> list[float]:
    """Session-to-session returns of an equity curve; the first point has no return."""
    out: list[float] = []
    for previous, current in zip(values, values[1:], strict=False):
        if previous > 0.0:
            out.append(current / previous - 1.0)
    return out


def _ratio(numerator: float, denominator: float) -> float:
    """A safe ratio: 0.0 when the denominator cannot be used."""
    return numerator / denominator if denominator > 0.0 else 0.0


def _at(values: np.ndarray, index: int) -> float:
    """The value at ``index``, or 0.0 when the array is too short."""
    return _clean(values[index]) if index < len(values) else 0.0


def _clean(value: object) -> float:
    """A return that can be used: nan and infinity stand for "no row that day", i.e. 0."""
    number = float(value)
    return number if math.isfinite(number) else 0.0
