"""Reference price levels: adjusted highs and lows, ticks, limits and the purchase loss."""

from __future__ import annotations

from datetime import date, timedelta

from quant_signal.quant.price_levels import (
    dip_price,
    loss_per_100k,
    price_levels,
    price_rows,
)

START = date(2026, 1, 1)


def flat(count, close=100.0):
    return [(START + timedelta(days=i), close, 0.0, close + 2, close - 2) for i in range(count)]


def test_levels_of_a_flat_series():
    levels = price_levels(price_rows(flat(60)))
    assert (levels.close, levels.ma20, levels.ma60) == (100, 100, 100)
    assert (levels.high60, levels.low60) == (102, 98)
    assert levels.atr14_pct == 4.0
    assert levels.chase_line == 104
    assert (levels.limit_up, levels.limit_down) == (110, 90)


def test_an_ex_dividend_gap_is_not_a_fall():
    # The last day trades at 90 against a reference price of 90 after a 10 dividend.
    rows = flat(59) + [(START + timedelta(days=59), 90.0, 0.0, 91.0, 89.0)]
    levels = price_levels(price_rows(rows))
    assert levels.ma60 == 90
    assert 91 <= levels.high60 < 92  # the earlier highs of 102 are on today's scale
    assert levels.change_pct == 0


def test_short_history_leaves_levels_empty_and_never_guesses():
    levels = price_levels(price_rows(flat(10)))
    assert (levels.ma20, levels.ma60, levels.high60, levels.atr14_pct, levels.chase_line) == (
        None,
    ) * 5
    assert price_levels(price_rows([])) is None


def test_chase_line_stops_at_the_limit_and_limits_can_be_hidden():
    rows = [(START + timedelta(days=i), 100.0, 0.0, 130.0, 80.0) for i in range(20)]
    levels = price_levels(price_rows(rows))
    assert levels.chase_line == 110
    hidden = price_levels(price_rows(rows), show_limits=False)
    assert (hidden.limit_up, hidden.limit_down, hidden.chase_line) == (None, None, 110)
    assert price_levels(price_rows(rows), limit_pct=None).chase_line == 150


def test_sessions_without_a_row_carry_the_price():
    days = [START + timedelta(days=i) for i in range(3)]
    rows = price_rows([(days[0], 50.0, 0.0, 51.0, 49.0)], days)
    assert rows.dates == days
    assert list(rows.close) == [50.0] * 3 and list(rows.high)[1:] == [50.0] * 2


def test_dip_price_is_on_a_tick_and_the_loss_includes_both_costs():
    assert dip_price(300.0, -18.0) == 246.0
    assert dip_price(31.7, -10.0) == 28.5  # 28.53 down to the 0.05 grid
    assert loss_per_100k(-18.0, buy_pct=0.2425, sell_pct=0.5425) == 18687
