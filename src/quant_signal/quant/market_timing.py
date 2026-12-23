"""The quarter-line timing rule on an index's daily closes. Pure: no I/O.

Leave after ``CONFIRM`` closes in a row below the ``WINDOW``-session average, come back after
``CONFIRM`` closes in a row above it. A signal confirmed at the close of day t is executed at
the close of day t+1. The rule starts out holding. Percentages are percent (5.0 = 5%).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

import numpy as np

from quant_signal.domain.market_position import IndexMarket, YearHigh
from quant_signal.domain.market_timing import (
    MarketTiming,
    RangeLow,
    TimingComparison,
    TimingPerformance,
    TimingRoundTrip,
    TimingSummary,
    TimingSwitch,
    TimingThreshold,
)
from quant_signal.quant.market_phases import side_of_average
from quant_signal.quant.market_position import (
    change_pct,
    moving_averages,
    unbroken_tail,
    year_window,
)
from quant_signal.quant.portfolio_backtest import max_drawdown_pct

WINDOW = 60
CONFIRM = 3
COST_PCT = 0.2  # one side, on every switch
AVERAGE_WINDOWS = (20, 60, 120, 200)


@dataclass(frozen=True)
class _Signal:
    index: int  # the session whose close confirmed it
    enter: bool


def _signals(
    levels: np.ndarray, window: int = WINDOW, confirm: int = CONFIRM
) -> tuple[list[_Signal], bool, int]:
    """Every signal, whether the rule is holding after the last one, and the running streak
    towards the next."""
    signals: list[_Signal] = []
    holding, streak = True, 0
    for index in range(len(levels)):
        flipping_side = -1 if holding else 1
        on_it = side_of_average(levels, index, window) == flipping_side
        streak = streak + 1 if on_it else 0
        if streak == confirm:
            holding, streak = not holding, 0
            signals.append(_Signal(index=index, enter=holding))
    return signals, holding, streak


def holding_by_session(
    levels: Sequence[float] | np.ndarray, window: int = WINDOW, confirm: int = CONFIRM
) -> np.ndarray:
    """For each session, whether the rule is holding after that close (it starts out holding,
    so sessions before anything can be confirmed are True). Uses no later session."""
    signals, _, _ = _signals(np.asarray(levels, dtype=float), window, confirm)
    holding = np.ones(len(levels), dtype=bool)
    for signal in signals:
        holding[signal.index :] = signal.enter
    return holding


def _round_trips(
    history: Sequence[tuple[date, float]], signals: Sequence[_Signal]
) -> list[TimingRoundTrip]:
    trips: list[TimingRoundTrip] = []
    for signal in signals:
        if signal.index + 1 >= len(history):
            continue  # not executed yet
        day, close = history[signal.index + 1]
        if not signal.enter:
            trips.append(TimingRoundTrip(exit_date=day, exit_close=close))
        else:
            trip = trips[-1]
            trip.entry_date, trip.entry_close = day, close
            trip.diff_pct = change_pct(close, trip.exit_close)
    if trips and trips[-1].entry_date is None:
        trips[-1].open_diff_pct = change_pct(history[-1][1], trips[-1].exit_close)
    return trips


def _summary(trips: Sequence[TimingRoundTrip]) -> TimingSummary:
    done = [trip for trip in trips if trip.entry_date is not None]
    saved = [-trip.diff_pct for trip in done if trip.diff_pct < 0]
    extra = [trip.diff_pct for trip in done if trip.diff_pct > 0]
    return TimingSummary(
        exits=len(trips),
        cheaper=len(saved),
        average_saved_pct=round(sum(saved) / len(saved), 2) if saved else None,
        dearer=len(extra),
        average_extra_pct=round(sum(extra) / len(extra), 2) if extra else None,
        open=len(done) < len(trips),
    )


def _performance(equity: Sequence[float], held: int, years: float) -> TimingPerformance:
    annualized = None
    if years >= 1:
        annualized = round((equity[-1] ** (1 / years) - 1) * 100, 2)
    return TimingPerformance(
        annualized_pct=annualized,
        max_drawdown_pct=round(max_drawdown_pct(equity), 2),
        in_market_pct=round(held / (len(equity) - 1) * 100, 1),
    )


def _comparison(
    history: Sequence[tuple[date, float]], signals: Sequence[_Signal]
) -> TimingComparison:
    switches = {signal.index + 1: signal.enter for signal in signals}
    holding, held = True, 0
    rule, passive = [1.0], [1.0]
    for index in range(1, len(history)):
        growth = history[index][1] / history[index - 1][1]
        passive.append(passive[-1] * growth)
        value = rule[-1]
        if holding:
            value *= growth
            held += 1
        if index in switches:  # traded at this close: it counts from the next session
            holding = switches[index]
            value *= 1 - COST_PCT / 100
        rule.append(value)
    start, end = history[0][0], history[-1][0]
    years = (end - start).days / 365.25
    return TimingComparison(
        start_date=start,
        end_date=end,
        rule=_performance(rule, held, years),
        buy_and_hold=_performance(passive, len(history) - 1, years),
    )


def market_timing(market: IndexMarket, closes: Sequence[tuple[date, float]]) -> MarketTiming:
    """``closes`` are ``(date, close)`` oldest first, all positive. Only the newest unbroken
    run is used."""
    history = unbroken_tail(closes)
    values = [close for _, close in history]
    result = MarketTiming(
        market=market,
        window=WINDOW,
        confirm=CONFIRM,
        cost_pct=COST_PCT,
        averages=moving_averages(values, AVERAGE_WINDOWS),
    )
    if not history:
        return result
    latest_date, latest = history[-1]
    result.as_of, result.latest_close = latest_date, latest
    result.history_start, result.history_sessions = history[0][0], len(history)

    found = year_window(history)
    if found is not None:
        window, high_at = found
        high_date, high_close = window[high_at]
        result.high = YearHigh(
            close=high_close, date=high_date, distance_pct=change_pct(latest, high_close)
        )
        low_date, low_close = min(window, key=lambda item: item[1])
        result.low = RangeLow(close=low_close, date=low_date)

    if len(values) >= WINDOW:
        line = sum(values[-WINDOW:]) / WINDOW
        result.threshold = TimingThreshold(
            value=round(line, 2),
            distance_pct=change_pct(latest, line),
            move_needed_pct=change_pct(line, latest),
        )
    # The first session on which the rule could have confirmed anything.
    if len(values) < WINDOW + CONFIRM - 1:
        return result

    signals, holding, streak = _signals(np.array(values, dtype=float))
    result.state = "holding" if holding else "cash"
    result.streak_days, result.days_needed = streak, CONFIRM - streak
    if signals:
        signal = signals[-1]
        switch = TimingSwitch(
            action="enter" if signal.enter else "exit", signal_date=history[signal.index][0]
        )
        if signal.index + 1 < len(history):
            switch.execution_date, switch.execution_close = history[signal.index + 1]
            switch.change_since_pct = change_pct(latest, switch.execution_close)
        result.last_switch = switch
    result.trips = _round_trips(history, signals)
    result.summary = _summary(result.trips)
    result.comparison = _comparison(history, signals)
    return result
