"""The statistics of ``quant/playbook_odds``."""

from __future__ import annotations

import tracemalloc
from datetime import date, timedelta

import numpy as np
import pytest

from quant_signal.domain.playbook import EvidenceGate, TradeCost
from quant_signal.quant.playbook_odds import evidence_grade, summarize, with_baseline
from quant_signal.quant.playbook_replay import Sale, Trade

DESIGNED = date(2025, 6, 1)


def trade(
    net: float,
    entry: date,
    *,
    state: str = "closed",
    mae: float = 0.0,
    sessions: int = 5,
    baseline: float | None = None,
    symbol: str = "A",
) -> Trade:
    return Trade(
        setup="s",
        symbol=symbol,
        review_date=entry - timedelta(days=1),
        state=state,
        entry_date=entry,
        net_return_pct=net,
        mae_pct=mae,
        sessions=sessions,
        baseline_pct=baseline,
    )


def sample() -> list[Trade]:
    """47 winners of +14% and 53 losers of -7%, over 100 entry days in 2024-2026."""
    return [
        trade(
            14.0 if i % 100 < 47 else -7.0,
            date(2024, 1, 1) + timedelta(days=(i * 37 % 100) * 8),
            symbol=str(i),
            baseline=1.0,
            mae=-float(i),
            sessions=i % 3,
        )
        for i in range(100)
    ]


def test_the_numbers_add_up():
    odds = summarize(sample(), designed_on=DESIGNED)
    assert (odds.trades, odds.entry_dates, odds.open_trades, odds.unfilled) == (100, 100, 0, 0)
    assert (odds.win_rate_pct, odds.avg_win_pct, odds.avg_loss_pct) == (47.0, 14.0, -7.0)
    assert odds.payoff == 2.0
    assert odds.breakeven_win_pct == pytest.approx(33.3333)
    assert 0.47 * odds.avg_win_pct + 0.53 * odds.avg_loss_pct == pytest.approx(
        odds.expectancy_pct, abs=0.01
    )
    assert (odds.median_pct, odds.worst_pct, odds.median_sessions) == (-7.0, -7.0, 1.0)
    assert odds.mae_p90_pct == pytest.approx(np.percentile(-np.arange(100.0), 10))
    assert odds.baseline_pct == 1.0
    assert odds.excess_pct == pytest.approx(odds.expectancy_pct - 1.0)
    assert odds.win_rate_low < 47 < odds.win_rate_high
    assert odds.expectancy_low < odds.expectancy_pct < odds.expectancy_high
    assert [part.label for part in odds.by_year] == ["2024", "2025", "2026"]
    assert sum(part.trades for part in odds.by_year) == 100
    assert (odds.early.label, odds.late.label) == ("前段", "後段")
    assert (odds.early.trades, odds.late.trades) == (60, 40)
    assert odds.early.last_day < odds.late.first_day
    assert odds.after_design_trades == sum(1 for t in sample() if t.entry_date > DESIGNED)
    assert (odds.first_day, odds.last_day, odds.designed_on) == (
        date(2024, 1, 1),
        date(2024, 1, 1) + timedelta(days=99 * 8),
        DESIGNED,
    )


def test_the_same_trades_in_any_order_give_the_same_result():
    first = summarize(sample(), designed_on=DESIGNED)
    assert summarize(list(reversed(sample())), designed_on=DESIGNED) == first
    assert summarize(sample(), designed_on=DESIGNED) == first


def test_counts_open_unfilled_and_leaves_pending_out():
    day = date(2025, 1, 6)
    trades = [
        trade(5.0, day),
        trade(-3.0, day, state="open", symbol="B"),
        Trade(setup="s", symbol="C", review_date=day, state="unfilled", signalled=True),
        Trade(setup="s", symbol="D", review_date=day, state="unfilled"),
        Trade(setup="s", symbol="E", review_date=day, state="pending", signalled=True),
    ]
    odds = summarize(trades, designed_on=DESIGNED)
    assert (odds.trades, odds.entry_dates, odds.open_trades, odds.unfilled) == (2, 1, 1, 1)
    assert odds.baseline_pct is None and odds.excess_pct is None


@pytest.mark.parametrize("nets", [[], [3.0, 4.0], [-1.0, -2.0], [2.0, 0.0]])
def test_no_odds_without_a_win_and_a_loss(nets):
    trades = [trade(net, date(2025, 1, 6) + timedelta(days=i)) for i, net in enumerate(nets)]
    assert summarize(trades, designed_on=DESIGNED) is None


def test_a_half_without_losses_hides_the_group_together():
    trades = [trade(net, date(2025, 1, 6) + timedelta(days=i)) for i, net in enumerate([1, 2, -1])]
    odds = summarize(trades, designed_on=DESIGNED)
    assert odds.early.payoff is None and odds.early.win_rate_pct is None
    assert odds.early.median_pct is None and odds.early.expectancy_pct == 1.0


def test_evidence_grades():
    gate = EvidenceGate(min_trades=10, min_entry_dates=10)
    good = [
        trade(10.0 if i % 2 else -4.0, date(2025, 1, 6) + timedelta(days=i), baseline=1.0)
        for i in range(20)
    ]
    odds = summarize(good, designed_on=DESIGNED)
    assert evidence_grade(odds, gate) == "enough"
    assert evidence_grade(odds, EvidenceGate(min_trades=21, min_entry_dates=1)) == "poor"
    assert evidence_grade(odds, EvidenceGate(min_trades=1, min_entry_dates=21)) == "poor"
    assert evidence_grade(odds.model_copy(update={"excess_pct": None}), gate) == "weak"
    assert evidence_grade(odds.model_copy(update={"excess_pct": -0.1}), gate) == "weak"
    assert evidence_grade(odds.model_copy(update={"expectancy_pct": 0.0}), gate) == "poor"
    assert evidence_grade(None, gate) is None


def test_baseline_buys_the_universe_on_the_same_dates():
    sessions = [date(2025, 1, 6) + timedelta(days=i) for i in range(4)]
    returns = {
        "A": np.array([0.0, 0.0, 0.10, 0.10]),
        "B": np.array([0.0, 0.0, -0.05, np.nan]),  # keeps its price through the gap
        "C": np.array([0.0, np.nan, 0.5, 0.5]),  # no quote on the entry day: not bought
    }
    cost = TradeCost(buy_pct=0.2425, sell_pct=0.5425)
    ratio = (1 - cost.sell_pct / 100) / (1 + cost.buy_pct / 100)
    sold_twice = Trade(
        setup="s",
        symbol="A",
        review_date=sessions[0],
        state="closed",
        entry_date=sessions[1],
        sales=(Sale(sessions[2], 0.5, 1.1, "x"), Sale(sessions[3], 0.5, 1.21, "x")),
        last_day=sessions[3],
    )
    unfilled = Trade(setup="s", symbol="A", review_date=sessions[0], state="unfilled")
    done, skipped = with_baseline(
        [sold_twice, unfilled],
        sessions,
        returns,
        {sessions[0]: {"A", "B", "C", "Z"}},
        cost,
    )
    first = (1.10 + 0.95) / 2 * ratio - 1
    second = (1.21 + 0.95) / 2 * ratio - 1
    assert done.baseline_pct == pytest.approx(50 * (first + second))
    assert skipped.baseline_pct is None


def test_the_baseline_of_a_long_history_stays_small_in_memory():
    """Production has about 250 review days of 700 liquid stocks over 1,900 sessions; one
    full table per review day would be 2.9 GB."""
    count, stocks, reviews = 1900, 700, 250
    sessions = [date(2019, 1, 1) + timedelta(days=i) for i in range(count)]
    block = np.zeros((stocks, count))
    returns = {str(i): block[i] for i in range(stocks)}
    trades, universe = [], {}
    for place in range(reviews):
        first = place * 7
        review = sessions[first]
        universe[review] = tuple(returns)
        trades.append(
            Trade(
                setup="s",
                symbol="1",
                review_date=review,
                state="closed",
                entry_date=sessions[first + 1],
                sales=(Sale(sessions[first + 60], 1.0, 1.0, "x"),),
                last_day=sessions[first + 60],
            )
        )
    tracemalloc.start()
    done = with_baseline(trades, sessions, returns, universe, TradeCost(buy_pct=0, sell_pct=0))
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert [trade.baseline_pct for trade in done] == [0.0] * reviews
    assert peak < 50_000_000
