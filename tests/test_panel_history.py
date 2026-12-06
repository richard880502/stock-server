"""Tests for the pure panel-history helpers in quant_signal.quant.panel_history."""

from __future__ import annotations

from datetime import date

import pytest

from quant_signal.quant.panel_history import (
    MIN_VALUES,
    count_values,
    history_start,
    min_history_dates,
    window_start,
)


def _value_of(row: dict[str, object], key: str) -> object:
    """Read a key out of a dict row, the way the panel reader is called."""
    return row.get(key)


class _Scalar:
    """Stand-in for a numpy scalar: the helper unwraps it through ``item()``."""

    def __init__(self, value: object) -> None:
        self.value = value

    def item(self) -> object:
        return self.value


def test_count_values_counts_booleans_and_finite_numbers() -> None:
    rows = [
        {"a": True, "b": 3, "c": 1.5},
        {"a": False, "b": -2, "c": 0.0},
    ]
    assert count_values(rows, ["a", "b", "c"], _value_of) == {"a": 2, "b": 2, "c": 2}


def test_count_values_ignores_missing_and_unusable_values() -> None:
    rows = [
        {"a": None, "b": float("nan"), "c": float("inf"), "d": "3"},
        {"a": 1, "b": float("-inf"), "c": float("nan"), "d": None},
    ]
    assert count_values(rows, ["a", "b", "c", "d"], _value_of) == {
        "a": 1,
        "b": 0,
        "c": 0,
        "d": 0,
    }


def test_count_values_unwraps_a_scalar_with_item() -> None:
    rows = [{"a": _Scalar(1.5), "b": _Scalar(float("nan"))}]
    assert count_values(rows, ["a", "b"], _value_of) == {"a": 1, "b": 0}


def test_count_values_reports_zero_for_a_key_no_row_has() -> None:
    assert count_values([{"a": 1}], ["a", "missing"], _value_of) == {"a": 1, "missing": 0}


def test_history_start_is_the_first_date_when_every_date_is_covered() -> None:
    days = [date(2025, 1, 6), date(2025, 1, 13), date(2025, 1, 20)]
    assert history_start(days, [9, 7, 5]) == date(2025, 1, 6)


def test_history_start_moves_to_the_date_the_metric_begins() -> None:
    days = [date(2025, 1, 6), date(2025, 1, 13), date(2025, 1, 20)]
    assert history_start(days, [0, 0, 8]) == date(2025, 1, 20)


def test_history_start_ignores_a_gap_in_the_middle() -> None:
    days = [date(2025, 1, 6), date(2025, 1, 13), date(2025, 1, 20), date(2025, 1, 27)]
    assert history_start(days, [9, 9, 2, 9]) == date(2025, 1, 6)


def test_history_start_ignores_a_thin_newest_date() -> None:
    days = [date(2025, 1, 6), date(2025, 1, 13), date(2025, 1, 20)]
    assert history_start(days, [9, 9, 2]) == date(2025, 1, 6)


def test_history_start_is_none_when_no_date_has_enough() -> None:
    days = [date(2025, 1, 6), date(2025, 1, 13), date(2025, 1, 20)]
    assert history_start(days, [1, 0, 4]) is None


def test_history_start_is_none_for_empty_inputs() -> None:
    assert history_start([], []) is None


def test_history_start_honours_a_custom_minimum() -> None:
    days = [date(2025, 1, 6), date(2025, 1, 13), date(2025, 1, 20)]
    assert history_start(days, [5, 7, 9], minimum=7) == date(2025, 1, 13)
    assert history_start(days, [5, 7, 9], minimum=1) == date(2025, 1, 6)


def test_history_start_rejects_days_and_counts_of_different_length() -> None:
    with pytest.raises(ValueError):
        history_start([date(2025, 1, 6), date(2025, 1, 13)], [9])


def test_window_start_is_the_latest_start_among_the_keys() -> None:
    history = {"pe_ratio": date(2025, 1, 6), "margin_balance": date(2025, 3, 3)}
    assert window_start(["pe_ratio", "margin_balance"], history) == (date(2025, 3, 3), [])


def test_window_start_reports_the_missing_keys_sorted() -> None:
    history = {"pe_ratio": date(2025, 1, 6)}
    assert window_start(["margin_balance", "pe_ratio", "day_trade"], history) == (
        None,
        ["day_trade", "margin_balance"],
    )


def test_window_start_without_keys() -> None:
    assert window_start([], {"pe_ratio": date(2025, 1, 6)}) == (None, [])


def test_window_start_tolerates_duplicate_keys() -> None:
    history = {"pe_ratio": date(2025, 1, 6), "margin_balance": date(2025, 3, 3)}
    assert window_start(["pe_ratio", "pe_ratio", "margin_balance"], history) == (
        date(2025, 3, 3),
        [],
    )


def test_min_history_dates_for_each_hold_length() -> None:
    assert min_history_dates(5, step=5, min_periods=6) == 7
    assert min_history_dates(20, step=5, min_periods=6) == 22
    assert min_history_dates(60, step=5, min_periods=6) == 62


def test_min_history_dates_counts_one_date_per_period_when_hold_is_shorter_than_step() -> None:
    assert min_history_dates(3, step=5, min_periods=6) == 7
    assert min_history_dates(5, step=5, min_periods=1) == 2


def test_min_values_is_five() -> None:
    assert MIN_VALUES == 5
