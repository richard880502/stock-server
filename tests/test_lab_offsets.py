"""Starting weeks, the daily-read market filter and their average (pure functions)."""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pytest

from quant_signal.application.factor_study import build_hold_curves, hold_benchmarks
from quant_signal.quant.lab_offsets import count_switches, run_offsets, schedule

SESSIONS = [date(2027, 1, 1) + timedelta(days=n) for n in range(100)]
SAMPLES = SESSIONS[0:96:5]  # 20 sample dates
NAMES = tuple(f"S{n}" for n in range(6))
LISTS = [(day, NAMES) for day in SAMPLES]


def days(*indexes: int) -> frozenset[date]:
    return frozenset(SAMPLES[i] for i in indexes)


def trades(rebalances) -> list[tuple[int, bool]]:
    """(sample index, holds a list) of every trade."""
    return [(SAMPLES.index(r.day), bool(r.picks)) for r in rebalances]


def test_without_a_filter_a_list_is_taken_on_every_usual_date() -> None:
    plan = schedule(LISTS[:12], frozenset(), every=4, start=1)
    assert trades(plan) == [(1, True), (5, True), (9, True)]


def test_the_filter_is_read_between_the_usual_dates_and_the_week_is_kept() -> None:
    plan = schedule(LISTS[:14], days(3, 4, 5, 6), every=4, start=1)
    # Sold the week the market turns (3), bought back the week it recovers (7), and the next
    # change is the starting week's own (9, 13), not four weeks after the re-entry.
    assert trades(plan) == [(1, True), (3, False), (7, True), (9, True), (13, True)]
    assert count_switches(plan, days(3, 4, 5, 6), frozenset(SAMPLES)) == (1, 1)
    assert count_switches(plan, days(3, 4, 5, 6), days(7, 9)) == (0, 1)


def test_starting_while_the_filter_is_off_waits_in_cash() -> None:
    off = days(0, 1, 2)
    plan = schedule(LISTS[:6], off, every=4, start=0)
    assert trades(plan) == [(0, False), (3, True), (4, True)]
    assert count_switches(plan, off, frozenset(SAMPLES)) == (0, 1)


def test_a_second_list_is_held_and_renewed_while_the_filter_is_off() -> None:
    other = {day: (f"D{i}",) for i, day in enumerate(SAMPLES)}
    plan = schedule(LISTS[:12], days(2, 3, 4, 5, 6), every=4, start=0, fallback=other)
    assert [(SAMPLES.index(r.day), r.picks[0]) for r in plan] == [
        (0, "S0"),
        (2, "D2"),  # the turn
        (4, "D4"),  # the usual date renews the second list
        (7, "S0"),
        (8, "S0"),
    ]


def market():
    rng = np.random.default_rng(1)
    daily = {name: rng.normal(0.001, 0.02, len(SESSIONS)) for name in NAMES}
    universe = [(day, NAMES[:4]) for day in SAMPLES]
    return daily, universe


def run(daily, universe, every, off=frozenset(), lists=LISTS):
    return run_offsets(
        SESSIONS,
        daily,
        lists,
        off,
        every=every,
        min_picks=5,
        min_periods=3,
        benchmarks=hold_benchmarks(SESSIONS, daily, universe, hold_sessions=every * 5),
    )


def test_one_starting_week_is_the_study_curve() -> None:
    daily, universe = market()
    [curve] = build_hold_curves(
        SESSIONS, daily, universe, {"x": LISTS}, hold_sessions=5, top_n=6, min_periods=3
    )
    runs = run(daily, universe, 1)
    [only] = runs.items
    assert runs.periods == curve.periods
    for field in ("total_return_pct", "benchmark_return_pct", "max_drawdown_pct"):
        assert getattr(only, field) == pytest.approx(getattr(curve, field), abs=1e-3), field


def test_every_starting_week_is_measured_over_the_same_sessions() -> None:
    daily, universe = market()
    runs = run(daily, universe, 4)
    assert [item.offset for item in runs.items] == [0, 1, 2, 3]
    assert runs.days[0] == SAMPLES[3 + 1 - 1] + timedelta(days=1)  # the last one's first buy
    for item in runs.items:
        assert len(item.equity) == len(item.benchmark) == len(runs.days)
        # Each starts as if the money went in on the first common session.
        assert item.equity[0] == pytest.approx(1 - 0.1425 / 100)
        assert item.benchmark[0] == 1.0
    assert runs.items[-1].first_trade == runs.days[0]


def test_exits_and_time_in_cash_are_counted_inside_the_common_sessions() -> None:
    daily, universe = market()
    off = days(8, 9)
    runs = run(daily, universe, 4, off)
    assert all((item.exits, item.reentries) == (1, 1) for item in runs.items)
    assert all(0 < item.cash_share < 0.2 for item in runs.items)


def test_no_list_or_too_little_history_gives_nothing() -> None:
    daily, universe = market()
    assert run(daily, universe, 4, lists=[(day, ()) for day in SAMPLES]) is None
    assert run(daily, universe, 4, lists=LISTS[:5]) is None
