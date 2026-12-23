"""The record of a set of trades: win rate, payoff, ranges and evidence grade (spec section 4).

Pure. Takes the trades of ``playbook_replay`` (or rebuilt from the live record) for one setup.
A trade still open counts at its latest price; a pending one does not count. Percentages are
percent, and a win is a net return above zero.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import replace
from datetime import date

import numpy as np

from quant_signal.domain.playbook import (
    EvidenceGate,
    Odds,
    OddsGrade,
    OddsSlice,
    TradeCost,
)
from quant_signal.quant.factor_study import split_index
from quant_signal.quant.playbook_replay import Trade

RESAMPLES = 1000
SEED = 20261223  # fixed, so the same trades always give the same ranges
_PERCENTILES = (5, 95)
_DIGITS = 4


def with_baseline(
    trades: Sequence[Trade],
    sessions: Sequence[date],
    returns: Mapping[str, np.ndarray],
    universe: Mapping[date, Collection[str]],
    cost: TradeCost,
) -> list[Trade]:
    """The trades with ``baseline_pct``: what buying every liquid stock of the trade's review
    day in equal parts would have returned, bought and sold (in the same parts) on the trade's
    dates, at the same costs. A stock without a quote on the entry day could not be bought;
    a later gap keeps its last price. ``returns`` are aligned to ``sessions``.

    One review day's table is held at a time, and only for the sessions its trades span: the
    whole history has hundreds of review days with hundreds of stocks each."""
    position = {day: index for index, day in enumerate(sessions)}
    ratio = (1 - cost.sell_pct / 100) / (1 + cost.buy_pct / 100)
    by_review: dict[date, list[int]] = {}
    for place, trade in enumerate(trades):
        if trade.entry_date is not None and trade.state in ("open", "closed"):
            by_review.setdefault(trade.review_date, []).append(place)

    values: list[float | None] = [None] * len(trades)
    for review, places in by_review.items():
        parts = {place: _parts(trades[place]) for place in places}
        first = min(position[trades[place].entry_date] for place in places)
        last = max(position[day] for found in parts.values() for _, day in found)
        rows = [
            returns[symbol][first : last + 1]
            for symbol in sorted(universe.get(review, ()))
            if symbol in returns
        ]
        table = np.array(rows, dtype=float).reshape(len(rows), last + 1 - first)
        chain = np.cumprod(1.0 + np.nan_to_num(table), axis=1)
        for place in places:
            entry = position[trades[place].entry_date] - first
            bought = np.isfinite(table[:, entry])
            if not bought.any():
                continue
            value = 0.0
            for fraction, day in parts[place]:
                held = chain[bought, position[day] - first] / chain[bought, entry]
                value += fraction * float(held.mean() * ratio - 1) * 100
            values[place] = value
    return [replace(trade, baseline_pct=value) for trade, value in zip(trades, values, strict=True)]


def _parts(trade: Trade) -> list[tuple[float, date]]:
    """(fraction, day) of each sale; what is still held counts at the newest session."""
    parts = [(sale.fraction, sale.day) for sale in trade.sales]
    rest = 1 - sum(fraction for fraction, _ in parts)
    if rest > 1e-9:
        parts.append((rest, trade.last_day))
    return parts


def _counted(trades: Sequence[Trade]) -> list[Trade]:
    return sorted(
        (
            trade
            for trade in trades
            if trade.state in ("open", "closed")
            and trade.entry_date is not None
            and trade.net_return_pct is not None
        ),
        key=lambda trade: (trade.entry_date, trade.setup, trade.symbol),
    )


def _payoff(values: np.ndarray) -> tuple[float, float, float] | None:
    """(average win, average loss, payoff); None without both a win and a losing amount."""
    wins, losses = values[values > 0], values[values <= 0]
    if not wins.size or not losses.size or losses.mean() >= 0:
        return None
    return float(wins.mean()), float(losses.mean()), float(wins.mean() / -losses.mean())


def _rounded(value: float) -> float:
    return round(float(value), _DIGITS)


def _excess(trades: Sequence[Trade]) -> tuple[float | None, float | None]:
    """(baseline, excess) over the trades that have a baseline."""
    pairs = [(t.net_return_pct, t.baseline_pct) for t in trades if t.baseline_pct is not None]
    if not pairs:
        return None, None
    net, base = np.array(pairs, dtype=float).T
    return _rounded(base.mean()), _rounded((net - base).mean())


def _slice(label: str, trades: Sequence[Trade]) -> OddsSlice | None:
    if not trades:
        return None
    values = np.array([trade.net_return_pct for trade in trades], dtype=float)
    payoff = _payoff(values)
    return OddsSlice(
        label=label,
        first_day=trades[0].entry_date,
        last_day=trades[-1].entry_date,
        trades=len(trades),
        expectancy_pct=_rounded(values.mean()),
        win_rate_pct=None if payoff is None else _rounded(np.mean(values > 0) * 100),
        payoff=None if payoff is None else _rounded(payoff[2]),
        median_pct=None if payoff is None else _rounded(np.median(values)),
        excess_pct=_excess(trades)[1],
    )


def _ranges(trades: Sequence[Trade]) -> tuple[float, float, float, float]:
    """5th and 95th percentiles of the win rate and of the mean, resampling whole entry months
    (trades of one month share the market they were bought in)."""
    months: dict[tuple[int, int], list[float]] = {}
    for trade in trades:
        key = (trade.entry_date.year, trade.entry_date.month)
        months.setdefault(key, []).append(trade.net_return_pct)
    groups = [np.array(months[key]) for key in sorted(months)]
    count = np.array([group.size for group in groups])
    wins = np.array([np.sum(group > 0) for group in groups])
    total = np.array([group.sum() for group in groups])
    picks = np.random.default_rng(SEED).integers(len(groups), size=(RESAMPLES, len(groups)))
    drawn = count[picks].sum(axis=1)
    win_low, win_high = np.percentile(wins[picks].sum(axis=1) / drawn * 100, _PERCENTILES)
    low, high = np.percentile(total[picks].sum(axis=1) / drawn, _PERCENTILES)
    return _rounded(win_low), _rounded(win_high), _rounded(low), _rounded(high)


def summarize(trades: Sequence[Trade], *, designed_on: date) -> Odds | None:
    """The record of one setup's trades; None when there is no winning or no losing trade.
    ``unfilled`` counts only orders the market allowed and that could not be bought."""
    counted = _counted(trades)
    values = np.array([trade.net_return_pct for trade in counted], dtype=float)
    payoff = _payoff(values)
    if payoff is None:
        return None
    avg_win, avg_loss, ratio = payoff
    days = sorted({trade.entry_date for trade in counted})
    boundary = days[split_index(len(days))]
    win_low, win_high, low, high = _ranges(counted)
    baseline, excess = _excess(counted)
    years = sorted({day.year for day in days})
    return Odds(
        trades=len(counted),
        entry_dates=len(days),
        unfilled=sum(1 for trade in trades if trade.state == "unfilled" and trade.signalled),
        open_trades=sum(1 for trade in counted if trade.state == "open"),
        void=sum(1 for trade in trades if trade.state == "void"),
        win_rate_pct=_rounded(np.mean(values > 0) * 100),
        avg_win_pct=_rounded(avg_win),
        avg_loss_pct=_rounded(avg_loss),
        payoff=_rounded(ratio),
        breakeven_win_pct=_rounded(100 / (1 + ratio)),
        expectancy_pct=_rounded(values.mean()),
        median_pct=_rounded(np.median(values)),
        worst_pct=_rounded(values.min()),
        win_rate_low=win_low,
        win_rate_high=win_high,
        expectancy_low=low,
        expectancy_high=high,
        mae_p90_pct=_rounded(min(np.percentile([t.mae_pct or 0.0 for t in counted], 10), 0.0)),
        median_sessions=float(np.median([trade.sessions for trade in counted])),
        baseline_pct=baseline,
        excess_pct=excess,
        by_year=[
            _slice(str(year), [t for t in counted if t.entry_date.year == year]) for year in years
        ],
        early=_slice("前段", [t for t in counted if t.entry_date < boundary]),
        late=_slice("後段", [t for t in counted if t.entry_date >= boundary]),
        after_design_trades=sum(1 for trade in counted if trade.entry_date > designed_on),
        first_day=days[0],
        last_day=days[-1],
        designed_on=designed_on,
    )


def evidence_grade(odds: Odds | None, gate: EvidenceGate) -> OddsGrade | None:
    """``poor``: too few trades or entry dates, or no positive mean. ``enough``: also a
    positive excess over the baseline and a positive mean in both halves. Else ``weak``.
    A missing excess or half is not a pass."""
    if odds is None:
        return None
    if (
        odds.trades < gate.min_trades
        or odds.entry_dates < gate.min_entry_dates
        or odds.expectancy_pct <= 0
    ):
        return "poor"
    others = (
        odds.excess_pct,
        None if odds.early is None else odds.early.expectancy_pct,
        None if odds.late is None else odds.late.expectancy_pct,
    )
    return "enough" if all(value is not None and value > 0 for value in others) else "weak"
