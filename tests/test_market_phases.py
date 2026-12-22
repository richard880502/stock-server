"""The market series, its phases and the moving-average signal (pure functions)."""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pytest

from quant_signal.quant.market_phases import (
    ZIGZAG_REVERSAL_PCT,
    Basket,
    choose_weighting,
    confirmed_above_average,
    market_series,
    zigzag,
)

DAYS = [date(2027, 1, 4) + timedelta(days=n) for n in range(6)]


def basket(index, caps, symbols=("A", "B")):
    return Basket(day=DAYS[index], symbols=symbols, caps=caps)


def test_a_turn_counts_only_from_the_reversal_threshold_on() -> None:
    assert ZIGZAG_REVERSAL_PCT == 15.0
    assert zigzag([100, 120, 103, 130]) == [(0, 3)]  # -14.2% is not a turn
    assert zigzag([100, 120, 101, 90, 110]) == [(0, 1), (1, 3), (3, 4)]


def test_neighbouring_phases_share_their_turning_point() -> None:
    values = [100, 90, 80, 100, 140, 100]
    assert zigzag(values) == [(0, 2), (2, 4), (4, 5)]


def test_a_series_too_short_or_flat() -> None:
    assert zigzag([100]) == []
    assert zigzag([100, 100, 100]) == [(0, 2)]


def test_the_series_is_weighted_by_market_value_and_drifts() -> None:
    daily = {"A": np.array([0, 0, 0.1, 0.1, 0, 0]), "B": np.zeros(6)}
    levels = market_series(DAYS, daily, [basket(1, (3.0, 1.0))], weighting="cap")
    assert levels[1] == pytest.approx(1.0)
    assert levels[2] == pytest.approx(1.075)
    assert levels[3] == pytest.approx(0.75 * 1.21 + 0.25)
    equal = market_series(DAYS, daily, [basket(1, (3.0, 1.0))], weighting="equal")
    assert equal[2] == pytest.approx(1.05)


def test_the_sessions_before_the_first_sample_date_are_worked_backwards() -> None:
    daily = {"A": np.array([np.nan, 0.25, 0.0, 0, 0, 0]), "B": np.zeros(6)}
    levels = market_series(DAYS, daily, [basket(2, (1.0, 1.0))], weighting="equal")
    assert levels[2] == pytest.approx(1.0)
    assert levels[1] == pytest.approx(1.0)
    assert levels[0] == pytest.approx(0.5 / 1.25 + 0.5)


def test_later_returns_and_baskets_do_not_change_earlier_levels() -> None:
    daily = {"A": np.array([0, 0.02, 0.01, -0.03, 0.05, 0.02]), "B": np.full(6, 0.01)}
    first = [basket(2, (2.0, 1.0))]
    before = market_series(DAYS, daily, first, weighting="cap")
    changed = {**daily, "A": np.array([0, 0.02, 0.01, -0.03, -0.5, 0.9])}
    after = market_series(DAYS, changed, [*first, basket(3, (1.0, 9.0))], weighting="cap")
    assert after[:4] == pytest.approx(before[:4])


def test_cap_weights_need_market_values_on_every_date() -> None:
    assert choose_weighting([basket(0, (1.0, 2.0))]) == "cap"
    assert choose_weighting([basket(0, (1.0, 2.0)), basket(1, (1.0, None))]) == "equal"
    assert choose_weighting([]) == "equal"


def test_above_the_average_on_every_confirming_session() -> None:
    levels = np.array([1.0, 1.0, 1.0, 1.1, 1.2])
    assert confirmed_above_average(levels, 4, window=3, confirm=2)
    assert not confirmed_above_average(levels, 3, window=3, confirm=2)  # flat on session 2
    assert not confirmed_above_average(levels, 2, window=3, confirm=2)  # not enough history
    levels[4] = 0.5
    assert not confirmed_above_average(levels, 4, window=3, confirm=1)
    assert confirmed_above_average(levels, 3, window=3, confirm=1)
