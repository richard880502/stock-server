"""Tests for the pure portfolio simulation of a rebalanced list."""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pytest

from quant_signal.quant.portfolio_backtest import (
    Rebalance,
    max_drawdown_pct,
    simulate,
)


def _sessions(count: int) -> list[date]:
    """A run of consecutive days standing in for market sessions."""
    first = date(2024, 1, 2)
    return [first + timedelta(days=offset) for offset in range(count)]


def test_one_stock_bought_and_held() -> None:
    """Equity follows the stock from the effective session on, minus the buy cost."""
    sessions = _sessions(4)
    returns = {"A": np.array([0.5, 0.1, -0.05, 0.02])}
    result = simulate(sessions, returns, np.zeros(4), [Rebalance(day=sessions[0], picks=("A",))])

    assert result is not None
    assert [point.day for point in result.points] == sessions[1:]
    assert result.points[0].equity == pytest.approx(1.0 - 0.001425, abs=1e-6)
    assert result.points[0].holdings == 1
    assert result.points[1].equity == pytest.approx((1.0 - 0.001425) * 0.95, abs=1e-6)
    assert result.points[2].equity == pytest.approx((1.0 - 0.001425) * 0.95 * 1.02, abs=1e-6)
    assert result.rebalances == 1
    assert result.periods == 1
    assert result.avg_turnover == pytest.approx(0.5)
    assert result.total_return_pct == pytest.approx(
        ((1.0 - 0.001425) * 0.95 * 1.02 - 1.0) * 100, abs=1e-4
    )


def test_zero_costs_make_equity_the_product_of_returns() -> None:
    sessions = _sessions(4)
    returns = {"A": np.array([0.5, 0.1, -0.05, 0.02])}
    result = simulate(
        sessions,
        returns,
        np.zeros(4),
        [Rebalance(day=sessions[0], picks=("A",))],
        buy_cost_pct=0.0,
        sell_cost_pct=0.0,
    )

    assert result is not None
    assert result.points[0].equity == pytest.approx(1.0)
    assert result.points[1].equity == pytest.approx(0.95)
    assert result.points[2].equity == pytest.approx(0.95 * 1.02)
    assert result.cost_paid_pct == pytest.approx(0.0)


def test_the_return_of_the_effective_session_is_not_earned() -> None:
    """Look-ahead guard: the big move of the decision day and of the switch day is missed."""
    sessions = _sessions(3)
    returns = {"A": np.array([1.0, 0.8, 0.0])}
    result = simulate(
        sessions,
        returns,
        np.zeros(3),
        [Rebalance(day=sessions[0], picks=("A",))],
        buy_cost_pct=0.0,
        sell_cost_pct=0.0,
    )

    assert result is not None
    assert result.points[0].day == sessions[1]
    assert result.points[0].equity == pytest.approx(1.0)
    assert result.total_return_pct == pytest.approx(0.0)


def test_lag_zero_and_lag_one() -> None:
    sessions = _sessions(4)
    returns = {"A": np.array([0.5, 0.1, -0.05, 0.02])}
    fast = simulate(
        sessions,
        returns,
        np.zeros(4),
        [Rebalance(day=sessions[0], picks=("A",))],
        lag=0,
        buy_cost_pct=0.0,
        sell_cost_pct=0.0,
    )
    slow = simulate(
        sessions,
        returns,
        np.zeros(4),
        [Rebalance(day=sessions[0], picks=("A",))],
        lag=1,
        buy_cost_pct=0.0,
        sell_cost_pct=0.0,
    )

    assert fast is not None and slow is not None
    assert fast.points[0].day == sessions[0]
    assert slow.points[0].day == sessions[1]
    # lag = 0 holds from the decision day's close, so it earns the switch day's move too.
    assert fast.points[1].equity == pytest.approx(1.1)
    assert slow.points[1].equity == pytest.approx(0.95)
    assert fast.points[2].equity == pytest.approx(1.1 * 0.95)
    assert slow.points[2].equity == pytest.approx(0.95 * 1.02)


def test_a_pick_that_did_not_trade_is_dropped() -> None:
    """A symbol with no column, or a nan on the effective session, cannot be bought."""
    sessions = _sessions(4)
    returns = {
        "A": np.array([0.0, 0.1, -0.05, 0.02]),
        "B": np.array([0.0, np.nan, 0.0, 0.0]),
    }
    result = simulate(
        sessions,
        returns,
        np.zeros(4),
        [Rebalance(day=sessions[0], picks=("A", "B", "C"))],
        buy_cost_pct=0.0,
        sell_cost_pct=0.0,
    )

    assert result is not None
    assert result.points[0].holdings == 1
    assert result.points[1].equity == pytest.approx(0.95)
    assert result.points[2].equity == pytest.approx(0.95 * 1.02)


def test_empty_picks_mean_cash() -> None:
    sessions = _sessions(3)
    returns = {"A": np.array([0.5, 0.1, 0.2])}
    result = simulate(
        sessions,
        returns,
        np.zeros(3),
        [Rebalance(day=sessions[0], picks=())],
        buy_cost_pct=0.0,
        sell_cost_pct=0.0,
    )

    assert result is not None
    assert [point.holdings for point in result.points] == [0, 0]
    assert [point.equity for point in result.points] == [1.0, 1.0]
    assert result.total_return_pct == pytest.approx(0.0)
    assert result.avg_turnover == pytest.approx(0.0)
    assert result.cost_paid_pct == pytest.approx(0.0)


def test_switching_from_a_to_b_charges_a_sell_and_a_buy() -> None:
    sessions = _sessions(4)
    returns = {
        "A": np.array([0.0, 0.0, 0.1, 0.0]),
        "B": np.array([0.0, 0.0, 0.0, 0.2]),
    }
    result = simulate(
        sessions,
        returns,
        np.zeros(4),
        [Rebalance(day=sessions[0], picks=("A",)), Rebalance(day=sessions[2], picks=("B",))],
    )

    assert result is not None
    assert result.points[0].equity == pytest.approx(1.0 - 0.001425, abs=1e-6)
    assert result.points[1].equity == pytest.approx((1.0 - 0.001425) * 1.1, abs=1e-6)
    # Sell all of A (0.4425%) and buy all of B (0.1425%): 0.585% of the portfolio value.
    assert result.points[2].equity == pytest.approx(
        (1.0 - 0.001425) * 1.1 * (1.0 - 0.00585), abs=1e-6
    )
    assert result.points[2].holdings == 1
    assert result.rebalances == 2
    assert result.avg_turnover == pytest.approx(0.75)
    assert result.cost_paid_pct == pytest.approx(
        (0.001425 * 1.0 + 0.00585 * (1.0 - 0.001425) * 1.1) * 100, abs=1e-4
    )


def test_switching_to_cash_charges_only_the_sell() -> None:
    sessions = _sessions(3)
    returns = {"A": np.array([0.0, 0.0, 0.1])}
    result = simulate(
        sessions,
        returns,
        np.zeros(3),
        [Rebalance(day=sessions[0], picks=("A",)), Rebalance(day=sessions[1], picks=())],
    )

    assert result is not None
    assert result.points[1].equity == pytest.approx(
        (1.0 - 0.001425) * 1.1 * (1.0 - 0.004425), abs=1e-6
    )
    assert result.points[1].holdings == 0


def test_drifted_weights_change_the_turnover() -> None:
    """Two equal stocks, one doubles: going back to equal weight is a small trade."""
    sessions = _sessions(5)
    returns = {
        "A": np.array([0.0, 0.0, 1.0, 0.0, 0.0]),
        "B": np.array([0.0, 0.0, 0.0, 0.0, 0.0]),
    }
    result = simulate(
        sessions,
        returns,
        np.zeros(5),
        [
            Rebalance(day=sessions[0], picks=("A", "B")),
            Rebalance(day=sessions[3], picks=("A", "B")),
        ],
        buy_cost_pct=0.0,
        sell_cost_pct=0.0,
    )

    assert result is not None
    # After A doubles the weights are 2/3 and 1/3, so the rebalance trades 1/6 on each side.
    assert result.points[1].equity == pytest.approx(1.5)
    assert result.points[2].equity == pytest.approx(1.5)
    assert result.points[3].equity == pytest.approx(1.5)
    assert result.points[3].holdings == 2
    assert result.avg_turnover == pytest.approx((0.5 + 1.0 / 6.0) / 2.0, abs=1e-4)


def test_a_nan_return_while_held_counts_as_zero() -> None:
    sessions = _sessions(4)
    returns = {"A": np.array([0.0, 0.1, np.nan, 0.2])}
    result = simulate(
        sessions,
        returns,
        np.zeros(4),
        [Rebalance(day=sessions[0], picks=("A",))],
        buy_cost_pct=0.0,
        sell_cost_pct=0.0,
    )

    assert result is not None
    assert [point.equity for point in result.points] == [
        pytest.approx(1.0),
        pytest.approx(1.0),
        pytest.approx(1.2),
    ]
    assert [point.holdings for point in result.points] == [1, 1, 1]


def test_a_rebalance_past_the_end_is_ignored() -> None:
    sessions = _sessions(3)
    returns = {"A": np.array([0.0, 0.1, 0.2])}
    late = simulate(
        sessions,
        returns,
        np.zeros(3),
        [Rebalance(day=sessions[2], picks=("A",))],
        buy_cost_pct=0.0,
        sell_cost_pct=0.0,
    )
    mixed = simulate(
        sessions,
        returns,
        np.zeros(3),
        [Rebalance(day=sessions[0], picks=("A",)), Rebalance(day=sessions[2], picks=("A",))],
        buy_cost_pct=0.0,
        sell_cost_pct=0.0,
    )

    assert late is None
    assert mixed is not None
    assert mixed.rebalances == 1
    assert [point.day for point in mixed.points] == sessions[1:]


def test_none_when_nothing_takes_effect() -> None:
    sessions = _sessions(3)
    returns = {"A": np.array([0.0, 0.1, 0.2])}
    assert simulate(sessions, returns, np.zeros(3), []) is None
    assert (
        simulate(
            sessions,
            returns,
            np.zeros(3),
            [Rebalance(day=date(2019, 5, 5), picks=("A",))],
        )
        is None
    )


def test_the_later_rebalance_of_a_day_wins() -> None:
    sessions = _sessions(3)
    returns = {
        "A": np.array([0.0, 0.0, 0.5]),
        "B": np.array([0.0, 0.0, -0.5]),
    }
    result = simulate(
        sessions,
        returns,
        np.zeros(3),
        [Rebalance(day=sessions[0], picks=("A",)), Rebalance(day=sessions[0], picks=("B",))],
        buy_cost_pct=0.0,
        sell_cost_pct=0.0,
    )

    assert result is not None
    assert result.rebalances == 1
    assert result.points[-1].equity == pytest.approx(0.5)


def test_the_benchmark_is_rebased_on_the_first_effective_session() -> None:
    sessions = _sessions(4)
    returns = {"A": np.zeros(4)}
    benchmark = np.array([0.5, 0.1, -0.1, 0.0])
    result = simulate(
        sessions,
        returns,
        benchmark,
        [Rebalance(day=sessions[0], picks=("A",))],
        buy_cost_pct=0.0,
        sell_cost_pct=0.0,
    )

    assert result is not None
    assert [point.benchmark for point in result.points] == [1.0, 0.9, 0.9]
    assert result.benchmark_return_pct == pytest.approx(-10.0)
    assert result.excess_return_pct == pytest.approx(10.0)


def test_period_win_share() -> None:
    """One holding period beats the benchmark, the next one loses."""
    sessions = _sessions(5)
    returns = {
        "A": np.array([0.0, 0.0, 0.2, 0.0, 0.0]),
        "B": np.array([0.0, 0.0, 0.0, 0.0, -0.5]),
    }
    benchmark = np.array([0.0, 0.05, 0.05, 0.05, 0.05])
    result = simulate(
        sessions,
        returns,
        benchmark,
        [Rebalance(day=sessions[0], picks=("A",)), Rebalance(day=sessions[2], picks=("B",))],
        buy_cost_pct=0.0,
        sell_cost_pct=0.0,
    )

    assert result is not None
    assert result.periods == 2
    assert result.period_win_share == pytest.approx(0.5)
    assert result.total_return_pct == pytest.approx(-40.0)
    assert result.benchmark_return_pct == pytest.approx(15.7625)
    assert result.excess_return_pct == pytest.approx(-55.7625)


def test_period_returns_multiply_to_the_final_equity() -> None:
    """Each period holds its own switch's cost, so the periods chain up to the final equity."""
    sessions = _sessions(4)
    # A is bought at the close of session 1 (lag 1), so its +10% of that session is not earned.
    returns = {
        "A": np.array([0.0, 0.1, -0.05, 0.02]),
        "B": np.array([0.0, 0.0, 0.0, 0.3]),
    }
    benchmark = np.array([0.0, 0.02, -0.1, 0.5])
    result = simulate(
        sessions,
        returns,
        benchmark,
        [Rebalance(day=sessions[0], picks=("A",)), Rebalance(day=sessions[1], picks=("B",))],
    )

    assert result is not None
    # Period 1: the 0.1425% buy of A, then A's -5% on session 2, where the switch happens.
    first_period = (1.0 - 0.001425) * 0.95 - 1.0
    # Period 2: the 0.585% sell-and-buy into B, then B's +30% on the final session.
    second_period = (1.0 - 0.00585) * 1.3 - 1.0
    assert result.periods == 2
    # The product of the two period returns is the final equity, 1.2260...
    assert result.points[-1].equity == pytest.approx(
        (1.0 + first_period) * (1.0 + second_period), abs=1e-6
    )
    # Period 1 (-5.1%) beats the benchmark's -10%, period 2 (+29.2%) loses to its +50%.
    assert result.period_win_share == pytest.approx(0.5)


def test_a_period_loses_when_its_switching_cost_eats_the_edge() -> None:
    """A switch's cost belongs to its period, so it can turn a win into a loss."""
    sessions = _sessions(3)
    returns = {"A": np.array([0.0, 0.0, 0.1])}
    even = np.array([0.0, 0.0, 0.1])
    just_below = np.array([0.0, 0.0, 0.099])
    picks = [Rebalance(day=sessions[0], picks=("A",))]

    charged = simulate(sessions, returns, even, picks)
    free = simulate(sessions, returns, even, picks, buy_cost_pct=0.0, sell_cost_pct=0.0)
    charged_edge = simulate(sessions, returns, just_below, picks)
    free_edge = simulate(sessions, returns, just_below, picks, buy_cost_pct=0.0, sell_cost_pct=0.0)

    assert charged is not None and free is not None
    assert charged.periods == 1 and free.periods == 1
    # The stock and the benchmark both earn +10%: the buy cost makes the period a loss.
    assert charged.period_win_share == pytest.approx(0.0)
    # Without the cost the period only ties the benchmark, and a tie is not a win.
    assert free.period_win_share == pytest.approx(0.0)
    assert charged_edge is not None and free_edge is not None
    # The benchmark is 0.1% below the stock, less than the 0.1425% cost: charged, it still loses.
    assert charged_edge.period_win_share == pytest.approx(0.0)
    assert free_edge.period_win_share == pytest.approx(1.0)


def test_a_switch_on_the_final_session_opens_no_period() -> None:
    """The last switch has no session after it: it is traded and charged, but it is no period."""
    sessions = _sessions(3)
    returns = {
        "A": np.array([0.0, 0.1, 0.2]),
        "B": np.array([0.0, 0.0, 0.0]),
    }
    mixed = simulate(
        sessions,
        returns,
        np.zeros(3),
        [Rebalance(day=sessions[0], picks=("A",)), Rebalance(day=sessions[1], picks=("B",))],
    )
    alone = simulate(
        sessions,
        returns,
        np.zeros(3),
        [Rebalance(day=sessions[1], picks=("A",))],
        buy_cost_pct=0.0,
        sell_cost_pct=0.0,
    )

    assert mixed is not None and alone is not None
    # The switch on the last session is charged and counted as a rebalance, but opens no period.
    assert mixed.rebalances == 2
    assert mixed.periods == 1
    assert mixed.period_win_share == pytest.approx(1.0)
    # 0.1425% of 1.0 to buy A, then 0.585% of the equity after A's +20% to switch into B.
    assert mixed.cost_paid_pct == pytest.approx(0.1425 + 0.585 * (1.0 - 0.001425) * 1.2, abs=1e-4)
    # A single switch on the last session leaves no period at all.
    assert alone.rebalances == 1
    assert alone.periods == 0
    assert alone.period_win_share is None


def test_max_drawdown_pct() -> None:
    assert max_drawdown_pct([]) == 0.0
    assert max_drawdown_pct([1.0]) == 0.0
    assert max_drawdown_pct([1.0, 2.0, 3.0]) == 0.0
    assert max_drawdown_pct([1.0, 2.0, 1.0]) == pytest.approx(-50.0)
    assert max_drawdown_pct([1.0, 1.2, 1.1]) == pytest.approx(-8.3333, abs=1e-4)


def test_volatility_is_none_under_twenty_days() -> None:
    sessions = _sessions(21)
    returns = {"A": np.full(21, 0.01)}
    result = simulate(
        sessions,
        returns,
        np.zeros(21),
        [Rebalance(day=sessions[0], picks=("A",))],
        buy_cost_pct=0.0,
        sell_cost_pct=0.0,
    )

    assert result is not None
    assert len(result.points) == 20
    assert result.volatility_pct is None


def test_volatility_of_a_constant_series_is_zero() -> None:
    sessions = _sessions(22)
    returns = {"A": np.full(22, 0.01)}
    result = simulate(
        sessions,
        returns,
        np.zeros(22),
        [Rebalance(day=sessions[0], picks=("A",))],
        buy_cost_pct=0.0,
        sell_cost_pct=0.0,
    )

    assert result is not None
    assert len(result.points) == 21
    assert result.volatility_pct == pytest.approx(0.0)
