"""Focused tests for the pure advice-outcome measurement."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from uuid import UUID

import pytest

from quant_signal.domain.advice import AdviceOutcome
from quant_signal.quant.advice_outcome import DayPrice, evaluate_outcome

ADVICE_ID = UUID("11111111-2222-3333-4444-555555555555")
NOW = datetime(2024, 7, 1, 9, 30)
START = date(2024, 1, 1)


def days(
    start: date,
    closes: list[float],
    highs: list[float] | None = None,
    lows: list[float] | None = None,
) -> list[DayPrice]:
    """Consecutive sessions starting at ``start``; calendar days are fine."""
    highs = list(closes) if highs is None else highs
    lows = list(closes) if lows is None else lows
    return [
        DayPrice(day=start + timedelta(days=index), high=high, low=low, close=close)
        for index, (close, high, low) in enumerate(zip(closes, highs, lows, strict=True))
    ]


def measure(
    window: list[DayPrice],
    *,
    horizon: int = 5,
    direction: int | None = None,
    stop_loss: float | None = None,
    take_profit: float | None = None,
    market_sessions: int | None = None,
    benchmark_entry: float | None = None,
    benchmark_closes: dict[date, float] | None = None,
    cash_dividends: float = 0.0,
    corporate_action: bool = False,
    entry_close: float = 100.0,
) -> AdviceOutcome | None:
    """Call ``evaluate_outcome`` with the entry session fixed at ``START``."""
    return evaluate_outcome(
        advice_id=ADVICE_ID,
        horizon=horizon,
        direction=direction,
        stop_loss=stop_loss,
        take_profit=take_profit,
        entry=DayPrice(day=START, high=entry_close, low=entry_close, close=entry_close),
        window=window,
        market_sessions=len(window) if market_sessions is None else market_sessions,
        benchmark_entry=benchmark_entry,
        benchmark_closes=benchmark_closes or {},
        cash_dividends=cash_dividends,
        corporate_action=corporate_action,
        now=NOW,
    )


def test_basic_long_case() -> None:
    window = days(
        START + timedelta(days=1),
        [102.0, 104.0, 106.0],
        highs=[103.0, 105.0, 107.0],
        lows=[101.0, 103.0, 105.0],
    )
    outcome = measure(window, direction=1)
    assert outcome is not None
    assert outcome.advice_id == ADVICE_ID
    assert outcome.horizon == 5
    assert outcome.final is False
    assert outcome.sessions == 3
    assert outcome.entry_date == START
    assert outcome.entry_close == 100.0
    assert outcome.last_date == START + timedelta(days=3)
    assert outcome.last_close == 106.0
    assert outcome.return_pct == 6.0
    assert outcome.max_gain_pct == 7.0
    assert outcome.max_drawdown_pct == 1.0
    assert outcome.benchmark_return_pct is None
    assert outcome.excess_pct is None
    assert outcome.hit_stop is None
    assert outcome.hit_target is None
    assert outcome.first_hit is None
    assert outcome.hit_date is None
    assert outcome.corporate_action is False
    assert outcome.evaluated_at == NOW


def test_partial_window_is_not_final() -> None:
    window = days(
        START + timedelta(days=1),
        [101.0, 102.0, 103.0, 104.0, 105.0, 106.0, 107.0],
    )
    outcome = measure(window, horizon=20, market_sessions=7)
    assert outcome is not None
    assert outcome.final is False
    assert outcome.sessions == 7
    assert outcome.return_pct == 7.0


def test_window_longer_than_horizon_is_cut() -> None:
    window = days(
        START + timedelta(days=1),
        [101.0, 102.0, 103.0, 104.0, 105.0, 106.0, 107.0, 108.0],
    )
    outcome = measure(window, horizon=5, market_sessions=8)
    assert outcome is not None
    assert outcome.final is True
    assert outcome.sessions == 5
    assert outcome.last_date == START + timedelta(days=5)
    assert outcome.last_close == 105.0
    assert outcome.return_pct == 5.0


def test_suspended_stock_still_final() -> None:
    window = days(START + timedelta(days=1), [101.0, 102.0, 103.0])
    outcome = measure(window, horizon=5, market_sessions=6)
    assert outcome is not None
    assert outcome.final is True
    assert outcome.sessions == 5
    assert outcome.last_close == 103.0
    assert outcome.return_pct == 3.0


def test_cash_dividends_added_back() -> None:
    window = days(START + timedelta(days=1), [102.0, 103.0, 104.0])
    outcome = measure(window, cash_dividends=2.0)
    assert outcome is not None
    assert outcome.return_pct == 6.0


def test_benchmark_missing() -> None:
    window = days(START + timedelta(days=1), [102.0, 103.0])
    outcome = measure(window)
    assert outcome is not None
    assert outcome.benchmark_return_pct is None
    assert outcome.excess_pct is None

    outcome = measure(
        window, benchmark_entry=0.0, benchmark_closes={START + timedelta(days=1): 200.0}
    )
    assert outcome is not None
    assert outcome.benchmark_return_pct is None

    outcome = measure(
        window, benchmark_entry=-1.0, benchmark_closes={START + timedelta(days=1): 200.0}
    )
    assert outcome is not None
    assert outcome.benchmark_return_pct is None

    outcome = measure(window, benchmark_entry=200.0)
    assert outcome is not None
    assert outcome.benchmark_return_pct is None

    # The entry session itself is not "after the entry session".
    outcome = measure(window, benchmark_entry=200.0, benchmark_closes={START: 190.0})
    assert outcome is not None
    assert outcome.benchmark_return_pct is None


def test_benchmark_uses_latest_close_at_or_before_last_date() -> None:
    window = days(START + timedelta(days=1), [102.0, 103.0, 104.0])
    closes = {
        START + timedelta(days=1): 200.0,
        START + timedelta(days=2): 210.0,
        START + timedelta(days=3): 220.0,
        START + timedelta(days=9): 300.0,  # after the measured window
    }
    outcome = measure(window, benchmark_entry=200.0, benchmark_closes=closes)
    assert outcome is not None
    assert outcome.benchmark_return_pct == 10.0
    assert outcome.excess_pct == -6.0

    # Only the sessions inside the horizon count, so the cut window stops at day 2.
    cut = measure(
        window, horizon=2, market_sessions=3, benchmark_entry=200.0, benchmark_closes=closes
    )
    assert cut is not None
    assert cut.benchmark_return_pct == 5.0
    # Stock: 103.0 / 100.0 - 1 = 3.0%; benchmark: 210.0 / 200.0 - 1 = 5.0%; 3.0 - 5.0 = -2.0.
    assert cut.excess_pct == -2.0


def test_long_stop_first() -> None:
    window = days(
        START + timedelta(days=1),
        [100.0, 96.0],
        highs=[101.0, 102.0],
        lows=[99.0, 94.0],
    )
    outcome = measure(window, direction=1, stop_loss=95.0, take_profit=110.0)
    assert outcome is not None
    assert outcome.hit_stop is True
    assert outcome.hit_target is False
    assert outcome.first_hit == "stop"
    assert outcome.hit_date == START + timedelta(days=2)


def test_long_target_first() -> None:
    window = days(
        START + timedelta(days=1),
        [105.0, 108.0],
        highs=[111.0, 112.0],
        lows=[104.0, 106.0],
    )
    outcome = measure(window, direction=1, stop_loss=95.0, take_profit=110.0)
    assert outcome is not None
    assert outcome.hit_stop is False
    assert outcome.hit_target is True
    assert outcome.first_hit == "target"
    assert outcome.hit_date == START + timedelta(days=1)


def test_both_on_the_same_row() -> None:
    window = days(START + timedelta(days=1), [100.0], highs=[111.0], lows=[94.0])
    outcome = measure(window, direction=1, stop_loss=95.0, take_profit=110.0)
    assert outcome is not None
    assert outcome.hit_stop is True
    assert outcome.hit_target is True
    assert outcome.first_hit == "both"
    assert outcome.hit_date == START + timedelta(days=1)


def test_short_stop_first() -> None:
    window = days(
        START + timedelta(days=1),
        [101.0, 106.0],
        highs=[104.0, 107.0],
        lows=[100.0, 105.0],
    )
    outcome = measure(window, direction=-1, stop_loss=105.0, take_profit=90.0)
    assert outcome is not None
    assert outcome.hit_stop is True
    assert outcome.hit_target is False
    assert outcome.first_hit == "stop"
    assert outcome.hit_date == START + timedelta(days=2)


def test_short_target_first() -> None:
    window = days(
        START + timedelta(days=1),
        [98.0, 89.0],
        highs=[99.0, 98.5],
        lows=[97.0, 88.0],
    )
    outcome = measure(window, direction=-1, stop_loss=105.0, take_profit=90.0)
    assert outcome is not None
    assert outcome.hit_stop is False
    assert outcome.hit_target is True
    assert outcome.first_hit == "target"
    assert outcome.hit_date == START + timedelta(days=2)


def test_no_side_leaves_hit_fields_none() -> None:
    window = days(
        START + timedelta(days=1),
        [90.0, 120.0],
        highs=[121.0, 121.0],
        lows=[89.0, 119.0],
    )
    for direction in (0, None):
        outcome = measure(window, direction=direction, stop_loss=95.0, take_profit=110.0)
        assert outcome is not None
        assert outcome.hit_stop is None
        assert outcome.hit_target is None
        assert outcome.first_hit is None
        assert outcome.hit_date is None


def test_missing_level_leaves_that_field_none() -> None:
    window = days(START + timedelta(days=1), [101.0, 102.0])
    outcome = measure(window, direction=1, take_profit=110.0)
    assert outcome is not None
    assert outcome.hit_stop is None
    assert outcome.hit_target is False
    assert outcome.first_hit is None
    assert outcome.hit_date is None

    outcome = measure(window, direction=1, stop_loss=95.0)
    assert outcome is not None
    assert outcome.hit_stop is False
    assert outcome.hit_target is None
    assert outcome.first_hit is None
    assert outcome.hit_date is None


def test_empty_window_returns_none() -> None:
    assert measure([]) is None


def test_invalid_input_raises() -> None:
    window = days(START + timedelta(days=1), [101.0])
    with pytest.raises(ValueError):
        measure(window, entry_close=0.0)
    with pytest.raises(ValueError):
        measure(window, entry_close=-1.0)
    with pytest.raises(ValueError):
        measure(window, horizon=0)
    with pytest.raises(ValueError):
        measure(window, horizon=-5)


def test_corporate_action_passed_through() -> None:
    window = days(START + timedelta(days=1), [101.0, 102.0])
    outcome = measure(window, corporate_action=True)
    assert outcome is not None
    assert outcome.corporate_action is True


def test_percentages_rounded_but_prices_not() -> None:
    window = days(START + timedelta(days=1), [3.14159])
    outcome = measure(window, entry_close=3.0)
    assert outcome is not None
    assert outcome.return_pct == 4.7197
    assert outcome.max_gain_pct == 4.7197
    assert outcome.max_drawdown_pct == 4.7197

    exact = days(START + timedelta(days=1), [100.123456])
    outcome = measure(exact, entry_close=100.123456)
    assert outcome is not None
    assert outcome.entry_close == 100.123456
    assert outcome.last_close == 100.123456
