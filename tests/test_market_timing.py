"""The quarter-line timing rule and its endpoint."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from quant_signal.adapters.rest.main import app, get_repository
from quant_signal.application.data_sync import TAIPEI
from quant_signal.domain.market_position import IndexClose
from quant_signal.infrastructure.memory import MemoryQuantRepository
from quant_signal.quant.market_timing import holding_by_session, market_timing

# 60 flat sessions: the line can be judged and nothing has crossed it.
FLAT = [100.0] * 60


def days(values: list[float], start: date = date(2019, 1, 1)) -> list[tuple[date, float]]:
    return [(start + timedelta(days=i), value) for i, value in enumerate(values)]


def test_third_close_below_flips_and_is_executed_the_next_day():
    two = market_timing("TW", days(FLAT + [90.0, 90.0]))
    assert two.state == "holding" and two.last_switch is None
    assert two.streak_days == 2 and two.days_needed == 1

    three = market_timing("TW", days(FLAT + [90.0, 90.0, 90.0]))
    assert three.state == "cash"
    assert three.last_switch.action == "exit"
    assert three.last_switch.signal_date == date(2019, 1, 1) + timedelta(days=62)
    assert three.last_switch.execution_date is None and three.trips == []
    assert three.summary.exits == 0 and three.summary.open is False
    assert three.streak_days == 0 and three.days_needed == 3

    four = market_timing("TW", days(FLAT + [90.0, 90.0, 90.0, 80.0]))
    switch = four.last_switch
    assert switch.execution_date == date(2019, 1, 1) + timedelta(days=63)
    assert switch.execution_close == 80.0 and switch.change_since_pct == 0.0


def test_a_close_back_above_restarts_the_count():
    result = market_timing("TW", days(FLAT + [90.0, 90.0, 110.0, 90.0, 90.0]))
    assert result.state == "holding" and result.streak_days == 2


def test_track_record_of_a_cheaper_a_dearer_and_an_open_exit():
    values = (
        FLAT
        + [90.0, 90.0, 90.0, 90.0]  # out at 90
        + [70.0] * 60
        + [80.0, 80.0, 80.0, 81.0]  # back at 81: 10% cheaper
        + [81.0] * 60
        + [75.0, 75.0, 75.0, 75.0]  # out at 75
        + [90.0, 90.0, 90.0, 90.0]  # back at 90: 20% dearer
        + [90.0] * 60
        + [60.0, 60.0, 60.0, 60.0]  # out at 60, still out
        + [57.0]
    )
    result = market_timing("TW", days(values))
    assert [(t.exit_close, t.entry_close, t.diff_pct) for t in result.trips] == [
        (90.0, 81.0, -10.0),
        (75.0, 90.0, 20.0),
        (60.0, None, None),
    ]
    assert result.trips[-1].open_diff_pct == -5.0
    summary = result.summary
    assert (summary.exits, summary.cheaper, summary.dearer, summary.open) == (3, 1, 1, True)
    assert summary.average_saved_pct == 10.0 and summary.average_extra_pct == 20.0
    assert result.state == "cash" and result.last_switch.change_since_pct == -5.0


def test_comparison_trades_at_the_next_close_and_pays_the_cost():
    # Out at 80 (not at the signal's 90), then the index halves while the rule is in cash.
    values = FLAT + [90.0, 90.0, 90.0, 80.0, 40.0]
    comparison = market_timing("TW", days(values)).comparison
    # 100 -> 80 while still holding, then one 0.2% cost and nothing more.
    assert comparison.rule.max_drawdown_pct == pytest.approx((0.8 * 0.998 - 1) * 100, abs=0.01)
    assert comparison.buy_and_hold.max_drawdown_pct == -60.0
    assert comparison.rule.in_market_pct == pytest.approx(63 / 64 * 100, abs=0.1)
    assert comparison.buy_and_hold.in_market_pct == 100.0
    assert comparison.rule.annualized_pct is None  # under one year
    long = market_timing("TW", days([100.0] * 400)).comparison
    assert long.rule.annualized_pct == 0.0


def test_levels_averages_and_threshold():
    values = [100.0] * 100 + [200.0] + [100.0] * 148 + [50.0, 80.0]
    result = market_timing("TW", days(values))
    assert result.high.close == 200.0 and result.high.distance_pct == -60.0
    assert result.low.close == 50.0
    assert [a.window for a in result.averages] == [20, 60, 120, 200]
    line = (100.0 * 58 + 50.0 + 80.0) / 60
    assert result.threshold.value == round(line, 2)
    assert result.threshold.move_needed_pct == round((line / 80.0 - 1) * 100, 2)


def test_too_little_history_gives_no_state():
    short = market_timing("TW", days([100.0] * 59))
    assert short.state is None and short.threshold is None and short.comparison is None
    assert short.latest_close == 100.0 and short.averages[1].value is None
    # A line exists, but three closes against it cannot have been seen yet.
    almost = market_timing("TW", days([100.0] * 61))
    assert almost.state is None and almost.threshold is not None
    assert market_timing("TW", []).latest_close is None


async def test_rest_timing_endpoint():
    repo = MemoryQuantRepository()
    await repo.save_index_closes(
        [
            IndexClose(
                market="TW",
                trading_date=day,
                close=close,
                source="twse_official",
                available_at=datetime(2019, 6, 1, 18, tzinfo=TAIPEI),
            )
            for day, close in days(FLAT + [90.0, 90.0, 90.0, 80.0])
        ]
    )

    async def override():
        yield repo

    app.dependency_overrides[get_repository] = override
    try:
        with TestClient(app) as client:
            found = client.get("/api/v1/market/timing")
            empty = client.get("/api/v1/market/timing", params={"market": "TWO"})
            unknown = client.get("/api/v1/market/timing", params={"market": "US"})
    finally:
        app.dependency_overrides.clear()
    assert found.status_code == 200 and found.json()["state"] == "cash"
    assert found.json()["trips"][0]["exit_close"] == 80.0
    assert empty.status_code == 200 and empty.json()["as_of"] is None
    assert unknown.status_code == 422


def test_holding_by_session_agrees_with_the_timing_state():
    values = FLAT + [90.0] * 5 + [70.0] * 60 + [95.0] * 5 + [60.0] * 2
    for end in range(62, len(values) + 1):
        state = market_timing("TW", days(values[:end])).state
        assert holding_by_session(values[:end])[-1] == (state == "holding")
    holding = holding_by_session(values)
    assert len(holding) == len(values) and holding[:62].all() and not holding[62]
    slower = holding_by_session(values, confirm=5)
    assert slower[62] and not slower[64]
    assert holding_by_session([]).tolist() == []
