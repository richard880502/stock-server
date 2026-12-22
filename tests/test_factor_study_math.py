"""Focused tests for the pure factor-study maths."""

from __future__ import annotations

import math
from datetime import date, timedelta

import numpy as np
import pytest

from quant_signal.quant.factor_study import (
    MetricDay,
    PickDay,
    forward_return,
    median_by_date,
    metric_day,
    pick_day,
    sample_indexes,
    spearman,
    split_index,
    summarize_metric,
    summarize_selection,
)

START = date(2024, 1, 1)


def metric_inputs(count: int) -> tuple[list[float], list[float]]:
    """A perfectly monotonic metric: value ``i`` with forward return ``0.01 * i``."""
    values = [float(index) for index in range(count)]
    forwards = [0.01 * index for index in range(count)]
    return values, forwards


def metric_days(ics: list[float], *, names: list[int] | None = None) -> list[MetricDay]:
    """Metric days on consecutive calendar days, one per ic."""
    counts = names if names is not None else [60] * len(ics)
    return [
        MetricDay(
            day=START + timedelta(days=index),
            names=counts[index],
            ic=ic,
            bucket_excess=(0.01, 0.02, 0.03, 0.04, 0.05),
        )
        for index, ic in enumerate(ics)
    ]


def pick_days() -> list[PickDay]:
    """Six pick days whose excess is 0, 2, 4, 6, 8 and 10 percent."""
    return [
        PickDay(
            day=START + timedelta(days=index),
            count=10,
            mean_return=0.02 + 0.02 * index,
            universe_mean=0.02,
            beat_median_share=0.5,
        )
        for index in range(6)
    ]


def pick_days_with_universe(returns: list[float], universes: list[float]) -> list[PickDay]:
    """Pick days on consecutive calendar days with the given list and universe mean returns."""
    return [
        PickDay(
            day=START + timedelta(days=index),
            count=10,
            mean_return=mean_return,
            universe_mean=universe_mean,
            beat_median_share=0.5,
        )
        for index, (mean_return, universe_mean) in enumerate(zip(returns, universes, strict=True))
    ]


def test_forward_return_multiplies_daily_returns() -> None:
    returns = np.array([0.01, 0.02, 0.03, 0.04, 0.05])
    assert forward_return(returns, 0, 2) == pytest.approx(1.02 * 1.03 - 1)
    assert forward_return(returns, 1, 3) == pytest.approx(1.03 * 1.04 * 1.05 - 1)


def test_forward_return_treats_a_missing_session_as_zero() -> None:
    returns = np.array([0.01, math.nan, 0.03, 0.04, 0.05])
    assert forward_return(returns, 0, 2) == pytest.approx(0.03)


def test_forward_return_needs_a_row_on_the_entry_session() -> None:
    no_entry = np.array([math.nan, 0.02, 0.03, 0.04, 0.05])
    assert forward_return(no_entry, 0, 2) is None


def test_a_stock_that_stops_trading_keeps_its_last_price() -> None:
    # No row from the third session on (suspended or delisted): it is not dropped, or only
    # the survivors would be measured.
    stopped = np.array([0.01, -0.2, math.nan, math.nan, math.nan])
    assert forward_return(stopped, 0, 4) == pytest.approx(-0.2)


def test_forward_return_at_the_end_of_the_array() -> None:
    returns = np.array([0.01, 0.02, 0.03, 0.04, 0.05])
    assert forward_return(returns, 3, 2) is None
    assert forward_return(returns, 3, 1) == pytest.approx(0.05)
    assert forward_return(returns, 0, 0) is None


def test_sample_dates_are_the_last_session_of_each_week() -> None:
    days = [date(2026, 1, 5) + timedelta(days=n) for n in range(28)]  # four weeks from a Monday
    days = [day for day in days if day.weekday() < 5]
    days.remove(date(2026, 1, 16))  # a holiday Friday: that week ends on the Thursday
    picked = [days[i] for i in sample_indexes(days, min_history=0)]
    assert picked == [date(2026, 1, 9), date(2026, 1, 15), date(2026, 1, 23), date(2026, 1, 30)]
    # the running week counts with its newest session, and only that date moves
    running = [days[i] for i in sample_indexes(days[:-2], min_history=0)]
    assert running == [*picked[:-1], date(2026, 1, 28)]
    # sessions added before the first one move nothing
    later = days[6:]
    assert [later[i] for i in sample_indexes(later, min_history=0)] == picked[1:]
    assert sample_indexes(days, min_history=len(days)) == []
    assert sample_indexes(days, min_history=len(days) - 1) == [len(days) - 1]


def test_split_index() -> None:
    assert split_index(0) == 0
    assert split_index(7) == 4
    assert split_index(10) == 6
    assert split_index(10, early_share=1.0) == 10


def test_spearman_perfect_and_reversed() -> None:
    assert spearman([1.0, 2.0, 3.0, 4.0], [10.0, 20.0, 30.0, 40.0]) == pytest.approx(1.0)
    assert spearman([1.0, 2.0, 3.0, 4.0], [40.0, 30.0, 20.0, 10.0]) == pytest.approx(-1.0)


def test_spearman_averages_tied_ranks() -> None:
    # x ranks [1.5, 1.5, 3.5, 3.5, 5.5, 5.5, 7.5, 7.5, 9.5, 9.5], y ranks 1..10.
    # sum dx*dy = 80, sum dx^2 = 80, sum dy^2 = 82.5.
    values = [1.0, 1.0, 2.0, 2.0, 3.0, 3.0, 4.0, 4.0, 5.0, 5.0]
    forwards = [float(index) for index in range(1, 11)]
    assert spearman(values, forwards) == pytest.approx(80 / math.sqrt(80 * 82.5))


def test_spearman_needs_variation_and_length() -> None:
    assert spearman([1.0, 2.0], [1.0, 2.0]) is None
    assert spearman([1.0, 1.0, 1.0], [1.0, 2.0, 3.0]) is None
    assert spearman([1.0, 2.0, 3.0], [1.0, 1.0, 1.0]) is None


def test_metric_day_monotonic_metric() -> None:
    values, forwards = metric_inputs(10)
    day = metric_day(START, values, forwards, min_names=5)
    assert day is not None
    assert day.day == START
    assert day.names == 10
    assert day.ic == pytest.approx(1.0)
    # Ten pairs cut into five buckets of two: the excesses are -0.04, -0.02, 0, 0.02, 0.04.
    assert day.bucket_excess == pytest.approx((-0.04, -0.02, 0.0, 0.02, 0.04))


def test_metric_day_reversed_metric() -> None:
    values, _ = metric_inputs(10)
    forwards = [-0.01 * index for index in range(10)]
    day = metric_day(START, values, forwards, min_names=5)
    assert day is not None
    assert day.ic == pytest.approx(-1.0)
    assert day.bucket_excess == pytest.approx((0.04, 0.02, 0.0, -0.02, -0.04))


def test_metric_day_drops_missing_pairs() -> None:
    values, forwards = metric_inputs(10)
    forwards[1] = None
    forwards[3] = math.nan
    day = metric_day(START, values, forwards, min_names=5)
    assert day is not None
    assert day.names == 8
    assert day.ic == pytest.approx(1.0)


def test_metric_day_treats_bools_as_missing() -> None:
    values, forwards = metric_inputs(10)
    values[0] = True
    day = metric_day(START, values, forwards, min_names=5)
    assert day is not None
    assert day.names == 9


def test_metric_day_needs_min_names() -> None:
    values, forwards = metric_inputs(10)
    assert metric_day(START, values, forwards, min_names=11) is None
    assert metric_day(START, values, forwards, min_names=10) is not None


def test_metric_day_needs_distinct_values() -> None:
    values = [1.0] * 10
    forwards = [0.01 * index for index in range(10)]
    assert metric_day(START, values, forwards, min_names=5) is None


def test_metric_day_buckets_are_fractions_and_not_rounded() -> None:
    values = [float(index) for index in range(10)]
    forwards = [0.01 * index for index in range(9)] + [0.101234567]
    day = metric_day(START, values, forwards, min_names=5)
    assert day is not None
    # The mean forward is 0.0461234567 and the lowest bucket averages 0.005.
    assert day.bucket_excess[0] == pytest.approx(-0.0411234567, abs=1e-9)
    assert day.bucket_excess[0] != round(-0.0411234567, 4)


def test_summarize_metric() -> None:
    days = metric_days([0.1, 0.2, 0.3, 0.4, 0.5, 0.6], names=[10, 20, 30, 40, 50, 60])
    summary = summarize_metric("pe", 5, days, split_day=START + timedelta(days=3))
    assert summary is not None
    assert summary.key == "pe"
    assert summary.horizon == 5
    assert summary.dates == 6
    assert summary.names == 35
    assert summary.first_day == START
    assert summary.last_day == START + timedelta(days=5)
    assert summary.ic_mean == pytest.approx(0.35)
    std = float(np.std([0.1, 0.2, 0.3, 0.4, 0.5, 0.6], ddof=1))
    assert summary.ic_ir == pytest.approx(round(0.35 / std, 4))
    assert summary.ic_t == pytest.approx(round((0.35 / std) * math.sqrt(6), 4))
    assert summary.ic_positive_share == pytest.approx(1.0)
    assert summary.ic_early == pytest.approx(0.2)
    assert summary.ic_late == pytest.approx(0.5)
    assert summary.bucket_excess_pct == pytest.approx((1.0, 2.0, 3.0, 4.0, 5.0))
    assert summary.spread_pct == pytest.approx(4.0)
    assert summary.top_excess_early_pct == pytest.approx(5.0)
    assert summary.top_excess_late_pct == pytest.approx(5.0)


def test_summarize_metric_sorts_the_days() -> None:
    days = metric_days([0.1, 0.2, 0.3, 0.4, 0.5, 0.6])
    summary = summarize_metric("pe", 5, list(reversed(days)), split_day=START + timedelta(days=3))
    assert summary is not None
    assert summary.first_day == START
    assert summary.last_day == START + timedelta(days=5)
    assert summary.ic_early == pytest.approx(0.2)
    assert summary.ic_late == pytest.approx(0.5)


def test_summarize_metric_constant_ic_has_no_ir() -> None:
    summary = summarize_metric("pe", 5, metric_days([0.123456789] * 6), split_day=START)
    assert summary is not None
    assert summary.ic_mean == pytest.approx(0.1235)
    assert summary.ic_ir is None
    assert summary.ic_t is None
    assert summary.ic_early is None
    assert summary.ic_late == pytest.approx(0.1235)


def test_summarize_metric_t_scales_with_the_horizon() -> None:
    days = metric_days([0.1, 0.2, 0.3, 0.4, 0.5, 0.6])
    summary = summarize_metric("pe", 20, days, split_day=START)
    assert summary is not None
    std = float(np.std([0.1, 0.2, 0.3, 0.4, 0.5, 0.6], ddof=1))
    assert summary.ic_t == pytest.approx(round((0.35 / std) * math.sqrt(6 * 0.25), 4))


def test_summarize_metric_needs_min_dates() -> None:
    days = metric_days([0.1] * 5)
    assert summarize_metric("pe", 5, days, split_day=START) is None
    assert summarize_metric("pe", 5, days, split_day=START, min_dates=5) is not None


def test_pick_day() -> None:
    picks = [0.1, 0.2, None, math.nan, 0.3]
    universe = [0.0, 0.1, 0.2, 0.3, 0.4]
    day = pick_day(START, picks, universe, min_picks=3)
    assert day is not None
    assert day.day == START
    assert day.count == 3
    assert day.mean_return == pytest.approx(0.2)
    assert day.universe_mean == pytest.approx(0.2)
    # The universe median is 0.2 and only 0.3 of the list is above it.
    assert day.beat_median_share == pytest.approx(1 / 3)


def test_pick_day_is_not_rounded() -> None:
    day = pick_day(START, [0.123456789] * 5, [0.0] * 5, min_picks=5)
    assert day is not None
    assert day.mean_return == pytest.approx(0.123456789)


def test_pick_day_needs_min_picks_and_a_universe() -> None:
    assert pick_day(START, [0.1] * 4, [0.0] * 5, min_picks=5) is None
    assert pick_day(START, [0.1] * 5, [], min_picks=5) is None
    assert pick_day(START, [0.1] * 5, [None, math.nan], min_picks=5) is None


def test_summarize_selection() -> None:
    summary = summarize_selection("momentum", 5, pick_days(), split_day=START + timedelta(days=3))
    assert summary is not None
    assert summary.key == "momentum"
    assert summary.horizon == 5
    assert summary.dates == 6
    assert summary.avg_count == pytest.approx(10.0)
    assert summary.first_day == START
    assert summary.last_day == START + timedelta(days=5)
    assert summary.excess_pct == pytest.approx(5.0)
    assert summary.median_excess_pct == pytest.approx(5.0)
    assert summary.win_share == pytest.approx(round(5 / 6, 4))
    assert summary.hit_share == pytest.approx(0.5)
    assert summary.excess_early_pct == pytest.approx(2.0)
    assert summary.excess_late_pct == pytest.approx(8.0)
    assert summary.worst_excess_pct == pytest.approx(0.0)
    assert summary.raw_return_pct == pytest.approx(7.0)
    # horizon 5 with step 5: every date is independent.
    assert summary.independent_dates == 6
    assert summary.independent_net_excess_pct == pytest.approx(5.0 - 0.585)
    assert summary.independent_win_share == pytest.approx(round(5 / 6, 4))


def test_summarize_selection_sorts_the_days() -> None:
    summary = summarize_selection(
        "momentum", 5, list(reversed(pick_days())), split_day=START + timedelta(days=3)
    )
    assert summary is not None
    assert summary.first_day == START
    assert summary.last_day == START + timedelta(days=5)
    assert summary.excess_early_pct == pytest.approx(2.0)


def test_summarize_selection_independent_subset_is_thinned() -> None:
    summary = summarize_selection("momentum", 20, pick_days(), split_day=START)
    assert summary is not None
    # ceil(20 / 5) = 4, so only the dates at index 0 and 4 survive: too few to report.
    assert summary.independent_dates == 2
    assert summary.independent_net_excess_pct is None
    assert summary.independent_win_share is None

    summary = summarize_selection("momentum", 60, pick_days(), split_day=START)
    assert summary is not None
    assert summary.independent_dates == 1
    assert summary.independent_net_excess_pct is None


def test_summarize_selection_cost_is_configurable() -> None:
    summary = summarize_selection("momentum", 5, pick_days(), split_day=START, cost_pct=0.0)
    assert summary is not None
    assert summary.independent_net_excess_pct == pytest.approx(5.0)
    assert summary.independent_win_share == pytest.approx(round(5 / 6, 4))


def test_summarize_selection_needs_min_dates() -> None:
    days = pick_days()[:5]
    assert summarize_selection("momentum", 5, days, split_day=START) is None
    assert summarize_selection("momentum", 5, days, split_day=START, min_dates=5) is not None


def test_summarize_selection_splits_up_and_down_market_dates() -> None:
    days = pick_days_with_universe(
        [0.03, 0.05, 0.04, 0.06, 0.01, -0.02],
        [0.01, 0.02, 0.04, 0.03, -0.01, -0.03],
    )
    summary = summarize_selection("momentum", 5, days, split_day=START + timedelta(days=3))
    assert summary is not None
    # Four rising-universe dates with excesses 2, 3, 0 and 3 percent.
    assert summary.up_market_dates == 4
    assert summary.excess_up_market_pct == pytest.approx(2.0)
    # Two falling-universe dates with excesses 2 and 1 percent.
    assert summary.down_market_dates == 2
    assert summary.excess_down_market_pct == pytest.approx(1.5)
    # The list still beat the market there but lost money: (0.01 - 0.02) / 2 = -0.5%.
    assert summary.raw_down_market_pct == pytest.approx(-0.5)


def test_summarize_selection_all_up_market_dates() -> None:
    summary = summarize_selection("momentum", 5, pick_days(), split_day=START)
    assert summary is not None
    assert summary.up_market_dates == 6
    assert summary.excess_up_market_pct == pytest.approx(5.0)
    assert summary.down_market_dates == 0
    assert summary.excess_down_market_pct is None
    assert summary.raw_down_market_pct is None


def test_summarize_selection_counts_a_flat_universe_as_down() -> None:
    days = pick_days_with_universe([0.02] * 6, [0.0] * 6)
    summary = summarize_selection("momentum", 5, days, split_day=START)
    assert summary is not None
    assert summary.up_market_dates == 0
    assert summary.excess_up_market_pct is None
    assert summary.down_market_dates == 6
    assert summary.excess_down_market_pct == pytest.approx(2.0)
    assert summary.raw_down_market_pct == pytest.approx(2.0)


def test_median_by_date_averages_the_date_medians() -> None:
    # The medians are 3.0 and 30.0, so the mean of the two medians is 16.5.
    lists = [[1.0, 2.0, 3.0, 4.0, 5.0], [10.0, 20.0, 30.0, 40.0, 100.0]]
    assert median_by_date(lists) == pytest.approx(16.5)


def test_median_by_date_ignores_unusable_values() -> None:
    messy = [1.0, 2.0, 3.0, 4.0, 5.0, None, math.nan, math.inf, -math.inf, True, False]
    assert median_by_date([messy, [10.0, 20.0, 30.0, 40.0, 50.0]]) == pytest.approx(16.5)


def test_median_by_date_skips_short_dates() -> None:
    # The first date has only three usable values, so only the second one counts.
    lists = [[1.0, 2.0, 3.0], [10.0, 20.0, 30.0, 40.0, 50.0]]
    assert median_by_date(lists) == pytest.approx(30.0)


def test_median_by_date_needs_a_counting_date() -> None:
    assert median_by_date([[1.0, 2.0], [3.0]]) is None
    assert median_by_date([]) is None


def test_median_by_date_min_values_is_configurable() -> None:
    lists = [[7.0], [1.0, 2.0, 3.0, 4.0, 5.0]]
    assert median_by_date(lists, min_values=1) == pytest.approx(5.0)
    assert median_by_date(lists) == pytest.approx(3.0)
