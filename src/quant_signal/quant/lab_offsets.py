"""A strategy held from every possible starting week, and the average of those runs.

A list held for 20 sessions can change hands on any of four weeks, and which one it is moves
the result a lot. So every one is simulated, all are measured over the same sessions, and the
headline numbers are their average. Pure: numpy and the standard library only.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date

import numpy as np

from quant_signal.quant.portfolio_backtest import (
    BUY_COST_PCT,
    LAG,
    PortfolioResult,
    Rebalance,
    max_drawdown_pct,
    simulate,
)

__all__ = ["Offset", "Offsets", "count_switches", "run_offsets", "schedule"]

Lists = Sequence[tuple[date, tuple[str, ...]]]  # per sample date, the list chosen on it


def schedule(
    lists: Lists,
    off_days: frozenset[date],
    *,
    every: int,
    start: int,
    fallback: Mapping[date, tuple[str, ...]] | None = None,
) -> tuple[Rebalance, ...]:
    """The trades of one starting week: a new list on every ``every``-th sample date from
    ``start``, with the market filter read on every sample date in between.

    The first date the filter is off, the list is sold (for ``fallback``'s list of that date,
    or cash). The first date it is on again, the list of that date is bought, and the next
    change is on this starting week's usual date again, so starting weeks stay apart.
    ``fallback`` is renewed on the usual dates while the filter stays off.
    """
    rebalances: list[Rebalance] = []
    invested: bool | None = None
    for index in range(start, len(lists)):
        day, picks = lists[index]
        usual = (index - start) % every == 0
        on = day not in off_days
        if on and (usual or not invested):
            rebalances.append(Rebalance(day=day, picks=picks))
        elif not on and (invested or invested is None or (usual and fallback is not None)):
            other = () if fallback is None else fallback.get(day, ())
            rebalances.append(Rebalance(day=day, picks=other))
        invested = on
    return tuple(rebalances)


def count_switches(
    rebalances: Sequence[Rebalance], off_days: frozenset[date], wanted: frozenset[date]
) -> tuple[int, int]:
    """Exits and re-entries made by the trades dated in ``wanted``."""
    exits = reentries = 0
    previous: bool | None = None
    for rebalance in rebalances:
        on = rebalance.day not in off_days
        if rebalance.day in wanted and previous is not None and on != previous:
            exits += not on
            reentries += on
        previous = on
    return exits, reentries


@dataclass(frozen=True)
class Offset:
    """One starting week, measured over the sessions every starting week was running."""

    offset: int  # sample dates after the first one
    first_trade: date  # its own first purchase (or first day in cash)
    equity: np.ndarray
    benchmark: np.ndarray
    total_return_pct: float
    benchmark_return_pct: float
    excess_return_pct: float
    max_drawdown_pct: float
    benchmark_max_drawdown_pct: float
    exits: int
    reentries: int
    cash_share: float  # share of the sessions held in cash
    raw: PortfolioResult


@dataclass(frozen=True)
class Offsets:
    days: tuple[date, ...]  # the common sessions
    periods: int  # usual holding periods of the first starting week
    items: tuple[Offset, ...]


def run_offsets(
    sessions: Sequence[date],
    daily: Mapping[str, np.ndarray],
    lists: Lists,
    off_days: frozenset[date],
    *,
    every: int,
    min_picks: int,
    min_periods: int,
    benchmarks: Mapping[int, np.ndarray],
    fallback: Mapping[date, tuple[str, ...]] | None = None,
) -> Offsets | None:
    """Every starting week from the first list with ``min_picks`` stocks, or None when the
    first one has fewer than ``min_periods`` holding periods.

    All are measured from the day the last one starts, each as if the money went in there:
    one that already holds stocks then is charged one purchase fee, like the one buying.
    ``benchmarks`` is what ``hold_benchmarks`` returns (per starting week, daily returns).
    """
    first = next((i for i, (_day, picks) in enumerate(lists) if len(picks) >= min_picks), None)
    if first is None:
        return None
    position = {day: index for index, day in enumerate(sessions)}
    runs: list[tuple[int, tuple[Rebalance, ...], PortfolioResult]] = []
    for offset in range(every):
        start = first + offset
        benchmark = benchmarks.get(start % every)
        held = plan = None
        if benchmark is not None and start < len(lists):
            plan = schedule(lists, off_days, every=every, start=start, fallback=fallback)
            held = simulate(sessions, daily, benchmark, plan, lag=LAG)
        if held is not None and plan is not None:
            runs.append((offset, plan, held))
        elif offset == 0:
            return None
    # A usual holding period needs a session after its trade.
    periods = sum(
        1 for day, _picks in lists[first::every] if position[day] + LAG < len(sessions) - 1
    )
    if periods < min_periods or len(runs[0][2].points) < 2:
        return None

    common = max(len(sessions) - len(held.points) for _offset, _plan, held in runs)
    items: list[Offset] = []
    for offset, plan, held in runs:
        skipped = common - (len(sessions) - len(held.points))
        points = held.points[skipped:]
        fee = 1.0 - BUY_COST_PCT / 100.0 if points[0].holdings else 1.0
        equity = np.array([p.equity for p in points]) / points[0].equity * fee
        benchmark = np.array([p.benchmark for p in points]) / points[0].benchmark
        total = (float(equity[-1]) - 1.0) * 100.0
        market = (float(benchmark[-1]) - 1.0) * 100.0
        inside = frozenset(  # the trades that take effect inside the common sessions
            r.day for r in plan if common < position[r.day] + LAG < len(sessions)
        )
        exits, reentries = count_switches(plan, off_days, inside)
        items.append(
            Offset(
                offset=offset,
                first_trade=held.points[0].day,
                equity=equity,
                benchmark=benchmark,
                total_return_pct=total,
                benchmark_return_pct=market,
                excess_return_pct=total - market,
                max_drawdown_pct=max_drawdown_pct(list(equity)),
                benchmark_max_drawdown_pct=max_drawdown_pct(list(benchmark)),
                exits=exits,
                reentries=reentries,
                cash_share=sum(1 for p in points if not p.holdings) / len(points),
                raw=held,
            )
        )
    return Offsets(days=tuple(sessions[common:]), periods=periods, items=tuple(items))
