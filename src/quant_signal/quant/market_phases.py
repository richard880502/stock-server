"""The market series of a backtest, its up and down phases and the moving-average timing signal.

Pure: numpy and the standard library only. Returns are fractions; levels start at 1 on the first
sample date.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date

import numpy as np

__all__ = [
    "MIN_CAP_COVERAGE",
    "ZIGZAG_REVERSAL_PCT",
    "Basket",
    "choose_weighting",
    "confirmed_above_average",
    "market_series",
    "side_of_average",
    "zigzag",
]

# A new phase starts when the market turns this far from the running high (or low).
ZIGZAG_REVERSAL_PCT = 15.0
# Cap weights are used only when this share of the liquid universe has a market value, on
# every sample date; otherwise the whole series is equal-weighted (never a mix of the two).
MIN_CAP_COVERAGE = 0.8


@dataclass(frozen=True)
class Basket:
    """The liquid universe of one sample date and each stock's market value (None: unknown)."""

    day: date
    symbols: tuple[str, ...]
    caps: tuple[float | None, ...]


def choose_weighting(baskets: Sequence[Basket]) -> str:
    """"cap" when market values cover enough of every non-empty basket, else "equal"."""
    filled = [basket for basket in baskets if basket.symbols]
    if not filled:
        return "equal"
    for basket in filled:
        known = sum(1 for cap in basket.caps if cap is not None and cap > 0)
        if known < MIN_CAP_COVERAGE * len(basket.symbols):
            return "equal"
    return "cap"


def _members(
    basket: Basket, daily: Mapping[str, np.ndarray], weighting: str
) -> tuple[np.ndarray, np.ndarray]:
    """Weights (summing to 1) and the daily-return matrix [stock, session] of one basket."""
    columns: list[np.ndarray] = []
    weights: list[float] = []
    for symbol, cap in zip(basket.symbols, basket.caps, strict=True):
        column = daily.get(symbol)
        if column is None:
            continue
        if weighting == "cap":
            if cap is None or cap <= 0:
                continue
            weights.append(cap)
        else:
            weights.append(1.0)
        columns.append(column)
    if not columns:
        return np.zeros(0), np.zeros((0, 0))
    weight = np.array(weights, dtype=float)
    # No row on a session counts as no move, the same as in the portfolio simulation.
    moves = np.nan_to_num(np.vstack(columns), nan=0.0, posinf=0.0, neginf=0.0)
    return weight / weight.sum(), moves


def market_series(
    sessions: Sequence[date],
    daily: Mapping[str, np.ndarray],
    baskets: Sequence[Basket],
    *,
    weighting: str,
) -> np.ndarray:
    """One level per session: each basket is held, drifting, until the next sample date.

    The sessions up to the first sample date are worked backwards from the first basket (its
    members' own past prices), so a moving average has history to start from. Every level on or
    before a date uses only what was known on that date or on the first sample date.
    """
    total = len(sessions)
    levels = np.ones(total)
    if not total or not baskets:
        return levels
    position = {day: index for index, day in enumerate(sessions)}
    ordered = sorted((b for b in baskets if b.day in position), key=lambda b: b.day)
    filled = [b for b in ordered if b.symbols]
    if not filled:
        return levels

    first = position[filled[0].day]
    weight, moves = _members(filled[0], daily, weighting)
    if weight.size and first > 0:
        # Value of the basket on an earlier session: what grows into today's weights.
        factors = 1.0 + moves[:, 1 : first + 1]
        factors[factors <= 0] = 1.0
        back = np.cumprod(factors[:, ::-1], axis=1)[:, ::-1]
        levels[:first] = weight @ (1.0 / back)

    for number, basket in enumerate(filled):
        start = position[basket.day]
        end = position[filled[number + 1].day] if number + 1 < len(filled) else total - 1
        if end <= start:
            continue
        weight, moves = _members(basket, daily, weighting)
        if not weight.size:
            levels[start + 1 : end + 1] = levels[start]
            continue
        growth = np.cumprod(1.0 + moves[:, start + 1 : end + 1], axis=1)
        levels[start + 1 : end + 1] = levels[start] * (weight @ growth)
    return levels


def side_of_average(levels: np.ndarray, index: int, window: int) -> int | None:
    """1 when session ``index`` closed above its own ``window``-session average, -1 below it,
    0 exactly on it. None when there is not enough history to say."""
    if index - window + 1 < 0 or index >= len(levels):
        return None
    average = float(np.mean(levels[index - window + 1 : index + 1]))
    return int(levels[index] > average) - int(levels[index] < average)


def confirmed_above_average(levels: np.ndarray, index: int, window: int, confirm: int) -> bool:
    """True when each of the ``confirm`` sessions ending at ``index`` closed above its own
    ``window``-session average. False when there is not enough history to say."""
    return all(
        side_of_average(levels, end, window) == 1
        for end in range(index - confirm + 1, index + 1)
    )


def zigzag(
    values: Sequence[float], reversal_pct: float = ZIGZAG_REVERSAL_PCT
) -> list[tuple[int, int]]:
    """Split a series into phases at its turning points: ``[(start, end), ...]`` positions.

    A turn counts once the series has moved ``reversal_pct`` percent away from the running
    high (or low); the phase then ends at that high (or low), so neighbours share a point.
    """
    count = len(values)
    if count < 2:
        return []
    step = reversal_pct / 100.0
    pivots = [0]
    trend = 0  # 1 rising, -1 falling, 0 not decided yet
    high = low = 0
    for index in range(1, count):
        value = values[index]
        if not math.isfinite(value):
            continue
        if value > values[high]:
            high = index
        if value < values[low]:
            low = index
        if trend >= 0 and value <= values[high] * (1.0 - step):
            if high > pivots[-1]:
                pivots.append(high)
            trend, low = -1, index
        elif trend <= 0 and value >= values[low] * (1.0 + step):
            if low > pivots[-1]:
                pivots.append(low)
            trend, high = 1, index
    if pivots[-1] != count - 1:
        pivots.append(count - 1)
    return list(zip(pivots, pivots[1:], strict=False))
