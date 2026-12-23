"""Position of a market index from its daily closes. Pure: the standard library and the
zigzag of ``market_phases`` only. Percentages are percent (5.0 = 5%)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta

from quant_signal.domain.market_position import (
    IndexMarket,
    MarketPhase,
    MarketPosition,
    MovingAverage,
    SinceHighLow,
    YearHigh,
)
from quant_signal.quant.market_phases import ZIGZAG_REVERSAL_PCT, zigzag

# Sessions of the "one-year" high.
HIGH_WINDOW = 250
AVERAGE_WINDOWS = (20, 60, 120)
# The longest Taiwan market closure (Lunar New Year) is well under this; a wider hole means
# months are still missing, and nothing is computed across it.
MAX_GAP = timedelta(days=20)


def change_pct(value: float, base: float) -> float:
    return round((value / base - 1.0) * 100.0, 2)


def unbroken_tail(closes: Sequence[tuple[date, float]]) -> Sequence[tuple[date, float]]:
    """The newest run of ``closes`` (oldest first) without a hole wider than ``MAX_GAP``."""
    for index in range(len(closes) - 1, 0, -1):
        if closes[index][0] - closes[index - 1][0] > MAX_GAP:
            return closes[index:]
    return closes


def moving_averages(values: Sequence[float], windows: Sequence[int]) -> list[MovingAverage]:
    """The average of the newest ``window`` closes and the distance of the latest close from
    it; both None with less history than that."""
    averages = []
    for window in windows:
        average = MovingAverage(window=window, value=None, distance_pct=None)
        if len(values) >= window:
            mean = sum(values[-window:]) / window
            average.value = round(mean, 2)
            average.distance_pct = change_pct(values[-1], mean)
        averages.append(average)
    return averages


def year_window(
    history: Sequence[tuple[date, float]],
) -> tuple[Sequence[tuple[date, float]], int] | None:
    """The newest ``HIGH_WINDOW`` sessions and the position of their highest close; None with
    less history than a full window."""
    if len(history) < HIGH_WINDOW:
        return None
    window = history[-HIGH_WINDOW:]
    # Of equal closes the newest one: "since the high" starts at the last time it was there.
    return window, max(range(len(window)), key=lambda i: (window[i][1], i))


def market_position(market: IndexMarket, closes: Sequence[tuple[date, float]]) -> MarketPosition:
    """``closes`` are ``(date, close)`` oldest first, all positive."""
    history = unbroken_tail(closes)
    values = [close for _, close in history]
    averages = moving_averages(values, AVERAGE_WINDOWS)
    if not history:
        return MarketPosition(market=market, averages=averages)
    latest_date, latest = history[-1]
    high = low = None
    found = year_window(history)
    if found is not None:
        window, high_at = found
        high_date, high_close = window[high_at]
        high = YearHigh(
            close=high_close, date=high_date, distance_pct=change_pct(latest, high_close)
        )
        low_date, low_close = min(window[high_at:], key=lambda item: item[1])
        low = SinceHighLow(
            close=low_close, date=low_date, rebound_pct=change_pct(latest, low_close)
        )

    phase = None
    segments = zigzag(values, ZIGZAG_REVERSAL_PCT)
    # A single segment has no confirmed turn: its "start" is only where the history begins.
    if len(segments) > 1:
        start, end = segments[-1]
        start_date, start_close = history[start]
        phase = MarketPhase(
            direction="up" if values[end] > start_close else "down",
            start_date=start_date,
            start_close=start_close,
            change_pct=change_pct(latest, start_close),
        )
    return MarketPosition(
        market=market,
        latest_date=latest_date,
        latest_close=latest,
        history_sessions=len(history),
        high=high,
        low_since_high=low,
        averages=averages,
        phase=phase,
    )
