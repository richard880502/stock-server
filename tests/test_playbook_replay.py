"""Hand-checked trades of ``quant/playbook_replay``."""

from __future__ import annotations

import math
from datetime import date, timedelta
from uuid import uuid4

import numpy as np
import pytest

from quant_signal.domain.playbook import PlaybookTradeRecord, Rulebook
from quant_signal.quant.playbook_replay import (
    NO_QUOTE_SESSIONS,
    History,
    Session,
    advance_trade,
    new_trade,
    record_fields,
    replay,
    trade_from_record,
)
from quant_signal.quant.playbook_rules import is_entry_review

NAN = math.nan
BUY, SELL = 0.2425, 0.5425
RATIO = (1 - SELL / 100) / (1 + BUY / 100)


def rulebook(
    exits: list[dict] | None = None,
    *,
    trigger: str = "weekly_review",
    valid: int = 5,
    top_n: int = 1,
    keep_top: int = 2,
) -> Rulebook:
    return Rulebook.model_validate(
        {
            "id": "test",
            "version": 1,
            "status": "active",
            "label": "test",
            "designed_on": "2026-01-01",
            "active_since": None,
            "stats_checked": False,
            "min_turnover": 0,
            "market": {"kind": "quarter_line", "index": "TW", "window": 5, "confirm": 1},
            "setups": [
                {
                    "key": "s",
                    "label": "s",
                    "preset": "revenue_surprise",
                    "top_n": top_n,
                    "keep_top": keep_top,
                }
            ],
            "entry": {"trigger": trigger, "valid_sessions": valid},
            "exits": exits or [{"kind": "market_off"}, {"kind": "rank_drop"}],
            "cost": {"buy_pct": BUY, "sell_pct": SELL},
            "gate": {"min_trades": 1, "min_entry_dates": 1},
        }
    )


def days(count: int) -> list[date]:
    """Weekdays from Monday 2026-02-02."""
    out, day = [], date(2026, 2, 2)
    while len(out) < count:
        if day.weekday() < 5:
            out.append(day)
        day += timedelta(days=1)
    return out


def history(
    returns: list[float],
    *,
    exposure: list[float] | None = None,
    ranks: dict[int, int | None] | None = None,
    closes: list[float] | None = None,
) -> History:
    """One stock "A". ``ranks`` maps a session index to its rank on that review day (None:
    reviewed but unranked); by default only session 0 is a review and A is first."""
    sessions = days(len(returns))
    ranks = {0: 1} if ranks is None else ranks
    return History(
        sessions=sessions,
        returns={"A": np.array(returns, dtype=float)},
        exposure=[1.0] * len(returns) if exposure is None else exposure,
        ranks={
            "s": {
                sessions[i]: ({} if rank is None else {"A": rank}) for i, rank in ranks.items()
            }
        },
        closes={} if closes is None else {"A": np.array(closes, dtype=float)},
    )


def only(trades):
    assert len(trades) == 1
    return trades[0]


def test_signal_day_then_next_close_and_exit_next_close():
    # review on day 0 (market on), bought at day 1, market off after day 3, sold at day 4
    h = history(
        [0.0, 0.02, 0.05, -0.01, 0.03, 0.5],
        exposure=[1, 1, 1, 0, 0, 0],
        closes=[100, 102, 107.1, 106.03, 109.21, 1],
    )
    trade = only(replay(rulebook(), h))
    assert trade.signal_date == h.sessions[0]
    assert (trade.entry_date, trade.entry_close) == (h.sessions[1], 102)
    assert (trade.exit_date, trade.exit_close) == (h.sessions[4], 109.21)
    assert (trade.state, trade.exit_reason, trade.sessions) == ("closed", "market_off", 3)
    growth = 1.05 * 0.99 * 1.03
    assert trade.net_return_pct == pytest.approx((growth * RATIO - 1) * 100)
    assert trade.mae_pct == 0.0


def test_limit_up_postpones_the_purchase():
    h = history([0.0, 0.099, 0.095, 0.01, 0.0])
    trade = only(replay(rulebook(), h))
    assert trade.entry_date == h.sessions[3]
    assert trade.state == "open"
    assert trade.sessions == 1


def test_never_bought_within_the_validity_is_unfilled():
    h = history([0.0, 0.099, 0.099, 0.099, 0.01])
    trade = only(replay(rulebook(valid=3), h))
    assert (trade.state, trade.signalled, trade.entry_date) == ("unfilled", True, None)
    assert trade.last_day == h.sessions[3]
    # the last allowed fill is exactly ``valid`` sessions after the review day
    trade = only(replay(rulebook(valid=4), h))
    assert trade.entry_date == h.sessions[4]


def test_waits_for_the_market_and_buys_the_session_after():
    h = history([0.0] * 6, exposure=[0, 0, 1, 1, 1, 1])
    trade = only(replay(rulebook([{"kind": "rank_drop"}]), h))
    assert (trade.signal_date, trade.entry_date) == (h.sessions[2], h.sessions[3])
    never = only(replay(rulebook(valid=3), history([0.0] * 6, exposure=[0, 0, 0, 1, 1, 1])))
    assert (never.state, never.signalled) == ("unfilled", False)


def test_market_turning_off_withdraws_the_order():
    h = history([0.0, 0.099, 0.0, 0.0, 0.0], exposure=[1, 0, 0, 1, 1])
    trade = only(replay(rulebook([{"kind": "rank_drop"}]), h))
    assert (trade.signal_date, trade.entry_date) == (h.sessions[3], h.sessions[4])


def test_limit_down_and_missing_quote_postpone_the_sale():
    h = history(
        [0.0, 0.0, 0.0, -0.099, NAN, -0.095, 0.02, 0.5],
        exposure=[1, 1, 0, 0, 0, 0, 0, 0],
    )
    trade = only(replay(rulebook(), h))
    assert trade.exit_date == h.sessions[6]
    growth = (1 - 0.099) * (1 - 0.095) * 1.02
    assert trade.net_return_pct == pytest.approx((growth * RATIO - 1) * 100)
    assert trade.mae_pct == pytest.approx(((1 - 0.099) * (1 - 0.095) - 1) * 100)
    assert trade.sessions == 5


def test_suspended_for_good_ends_at_the_last_price():
    returns = [0.0, 0.0, 0.05] + [NAN] * (NO_QUOTE_SESSIONS + 3)
    closes = [10, 10, 10.5] + [NAN] * (NO_QUOTE_SESSIONS + 3)
    h = history(returns, closes=closes)
    trade = only(replay(rulebook(), h))
    assert (trade.state, trade.exit_reason) == ("closed", "no_quote")
    assert trade.exit_date == h.sessions[2 + NO_QUOTE_SESSIONS]
    assert trade.exit_close == 10.5
    assert trade.net_return_pct == pytest.approx((1.05 * RATIO - 1) * 100)


def test_open_at_the_end_is_valued_at_the_last_price():
    trade = only(replay(rulebook(), history([0.0, 0.0, 0.04, NAN])))
    assert (trade.state, trade.exit_date) == ("open", None)
    assert trade.net_return_pct == pytest.approx((1.04 * RATIO - 1) * 100)


def test_ex_dividend_gap_does_not_trigger_a_fall():
    # The close drops 100 -> 92 on the ex-dividend day, but the change against the reference
    # price is zero, so the return is too.
    book = rulebook([{"kind": "ma_break", "window": 3}])
    h = history([0.01, 0.0, 0.01, 0.0, 0.01], closes=[100, 100, 101, 92, 92.9])
    trade = only(replay(book, h))
    assert trade.state == "open"
    fallen = only(replay(book, history([0.01, 0.0, 0.01, -0.08, 0.01])))
    assert fallen.exit_reason == "ma_break"


def test_a_move_beyond_the_daily_limit_voids_the_trade():
    trade = only(replay(rulebook(), history([0.0, 0.0, 0.3, 0.0])))
    assert (trade.state, trade.net_return_pct) == ("void", None)


def test_a_return_over_several_days_is_not_judged_by_one_days_limit():
    h = history([0.0, 0.12, 0.0, 0.2, -0.12, 0.0], exposure=[1, 1, 1, 0, 0, 0])
    held = History(**{**h.__dict__, "spans": [1, 2, 1, 2, 2, 1]})
    trade = only(replay(rulebook(), held))
    # +12% over two days is no limit-up lock, +20% is possible, -12% is no limit-down lock.
    assert (trade.entry_date, trade.exit_date) == (h.sessions[1], h.sessions[4])
    assert trade.net_return_pct == pytest.approx((1.2 * 0.88 * RATIO - 1) * 100)
    # +30% in two days is still impossible.
    jump = history([0.0, 0.0, 0.3, 0.0])
    odd = History(**{**jump.__dict__, "spans": [1, 1, 2, 1]})
    assert only(replay(rulebook(), odd)).state == "void"


def test_a_list_known_a_session_late_is_not_used_before_that():
    # Session 3 was a review day, which only session 4 showed.
    h = history([0.0] * 9, ranks={0: 1, 3: None, 5: 1})
    late = {h.sessions[3]: h.sessions[4]}
    sold, bought = replay(rulebook(), History(**{**h.__dict__, "known_on": late}))
    assert sold.exit_date == h.sessions[5]
    assert bought.review_date == h.sessions[5]
    h = history([0.0] * 9, ranks={3: 1})
    trade = only(replay(rulebook(), History(**{**h.__dict__, "known_on": late})))
    assert (trade.review_date, trade.signal_date, trade.entry_date) == (
        h.sessions[3],
        h.sessions[4],
        h.sessions[5],
    )
    # Its validity still counts from the review day.
    off = [0.0] * 7 + [1.0] * 2
    h = history([0.0] * 9, ranks={3: 1}, exposure=off)
    trade = only(replay(rulebook(), History(**{**h.__dict__, "known_on": late})))
    assert trade.signal_date == h.sessions[7]
    h = history([0.0] * 10, ranks={3: 1}, exposure=[0.0] * 8 + [1.0] * 2)
    trade = only(replay(rulebook(), History(**{**h.__dict__, "known_on": late})))
    assert (trade.state, trade.signal_date) == ("unfilled", None)


def test_rank_drop_is_checked_on_review_days_only():
    h = history([0.0] * 9, ranks={0: 1, 3: 2, 6: 3})
    trade = only(replay(rulebook(), h))
    assert (trade.exit_date, trade.exit_reason) == (h.sessions[7], "rank_drop")
    gone = only(replay(rulebook(), history([0.0] * 9, ranks={0: 1, 3: None})))
    assert gone.exit_date == days(9)[4]


def test_no_second_trade_while_one_is_unfinished():
    h = history([0.0] * 12, ranks={0: 1, 3: 1, 6: 3, 9: 1})
    first, second = replay(rulebook(), h)
    assert first.exit_date == h.sessions[7]
    assert (second.review_date, second.entry_date) == (h.sessions[9], h.sessions[10])


def test_avoided_stocks_and_lower_ranks_are_not_opened():
    h = history([0.0] * 4, ranks={0: 2})
    assert replay(rulebook(), h) == []
    h = history([0.0] * 4)
    avoided = History(**{**h.__dict__, "avoided": {h.sessions[0]: {"A"}}})
    assert replay(rulebook(), avoided) == []


def test_half_taken_at_the_target_and_the_rest_on_time():
    book = rulebook(
        [
            {"kind": "time_stop", "sessions": 5},
            {"kind": "take_profit", "pct": 20, "fraction": 0.5},
        ]
    )
    h = history([0.0, 0.0, 0.09, 0.09, 0.02, 0.09, 0.01, 0.0, 0.0], exposure=[1] * 2 + [0] * 7)
    trade = only(replay(book, h))
    # entry day 1; above +20% after day 4; half sold at day 5; 5 sessions held at day 6
    half = 1.09 * 1.09 * 1.02 * 1.09
    assert [(sale.day, sale.fraction, sale.kind) for sale in trade.sales] == [
        (h.sessions[5], 0.5, "take_profit"),
        (h.sessions[6], 0.5, "time_stop"),
    ]
    expected = 0.5 * (half * RATIO - 1) + 0.5 * (half * 1.01 * RATIO - 1)
    assert trade.net_return_pct == pytest.approx(expected * 100)
    assert (trade.exit_reason, trade.sessions) == ("time_stop", 5)


def test_relisting_restarts_the_clock():
    h = history([0.0] * 9, ranks={0: 1, 3: 1})
    kept = only(replay(rulebook([{"kind": "time_stop", "sessions": 4}]), h))
    assert kept.exit_date == h.sessions[5]
    book = rulebook([{"kind": "time_stop", "sessions": 4, "restart_on_relist": True}])
    restarted = only(replay(book, h))
    assert restarted.exit_date == h.sessions[7]
    assert restarted.sessions == 6


def test_ignore_market_buys_only_the_lists_made_while_it_was_off():
    h = history([0.0] * 10, exposure=[0] * 5 + [1] * 5, ranks={0: 1, 6: 1})
    trade = only(replay(rulebook(), h, ignore_market=True))
    assert (trade.review_date, trade.entry_date) == (h.sessions[0], h.sessions[1])
    assert trade.state == "open"  # the market rule never sells it


def test_an_unsignalled_order_is_replaced_by_the_newer_list():
    # A short week: the next review comes before the first order expired.
    h = history([0.0] * 9, exposure=[0, 0, 0, 0, 0, 1, 1, 1, 1], ranks={0: 1, 4: 1})
    trade = only(replay(rulebook(), h))
    assert (trade.review_date, trade.entry_date) == (h.sessions[4], h.sessions[6])


def test_revenue_day_opens_on_the_first_review_after_the_tenth():
    book = rulebook([{"kind": "time_stop", "sessions": 2}], trigger="revenue_day")
    sessions = days(20)
    reviews = {i: 1 for i, day in enumerate(sessions) if day.weekday() == 4}
    h = history([0.0] * 20, ranks=reviews)
    opened = [trade.review_date for trade in replay(book, h)]
    previous, expected = None, []
    for i in reviews:
        if is_entry_review(book.entry, sessions[i], previous):
            expected.append(sessions[i])
        previous = sessions[i]
    assert opened == expected == [date(2026, 2, 13)]


def test_levels_start_at_the_first_quote():
    book = rulebook([{"kind": "ma_break", "window": 4}])
    # listed at day 2: days without a quote must not pad the average
    h = history([NAN, NAN, 0.0, 0.09, -0.01, 0.0], ranks={2: 1})
    trade = only(replay(book, h))
    assert trade.state == "open"
    assert trade.order is None


# --------------------------------------------------------------------------- properties


def random_history(seed: int, count: int = 120) -> History:
    rng = np.random.default_rng(seed)
    symbols = [f"S{i}" for i in range(12)]
    sessions = days(count)
    returns = {}
    for symbol in symbols:
        series = rng.normal(0.002, 0.035, count).clip(-0.1, 0.1)
        series[rng.random(count) < 0.04] = NAN
        returns[symbol] = series
    exposure = np.repeat(rng.integers(0, 2, count // 10).astype(float), 10)
    exposure[:10] = 1
    exposure[-10:] = 1
    ranks = {}
    for day in sessions:
        if day.weekday() == 4:
            order = rng.permutation(symbols)[:8]
            ranks[day] = {str(symbol): place + 1 for place, symbol in enumerate(order)}
    return History(sessions, returns, exposure, {"s": ranks})


BOOK = rulebook(
    [
        {"kind": "market_off"},
        {"kind": "rank_drop"},
        {"kind": "take_profit", "pct": 8, "fraction": 0.5},
        {"kind": "time_stop", "sessions": 15, "restart_on_relist": True},
        {"kind": "ma_break", "window": 10, "only_when_market_off": True},
    ],
    top_n=3,
    keep_top=6,
)


def decided_by(trade, day):
    """What had happened to a trade by ``day``."""
    return (
        trade.symbol,
        trade.review_date,
        trade.signal_date if trade.signal_date and trade.signal_date <= day else None,
        trade.entry_date if trade.entry_date and trade.entry_date <= day else None,
        tuple(sale for sale in trade.sales if sale.day <= day),
        trade.exit_date if trade.exit_date and trade.exit_date <= day else None,
    )


@pytest.mark.parametrize("ignore_market", [False, True])
def test_later_prices_change_no_earlier_decision(ignore_market):
    h = random_history(3)
    cut = 70
    day = h.sessions[cut]
    changed = {}
    for symbol, series in h.returns.items():
        series = series.copy()
        series[cut + 1 :] = np.where(np.isfinite(series[cut + 1 :]), -series[cut + 1 :], 0.01)
        changed[symbol] = series
    other = History(h.sessions, changed, h.exposure, h.ranks)
    short = History(
        h.sessions[: cut + 1],
        {symbol: series[: cut + 1] for symbol, series in h.returns.items()},
        h.exposure[: cut + 1],
        h.ranks,
    )

    def past(history):
        trades = replay(BOOK, history, ignore_market=ignore_market)
        return [decided_by(t, day) for t in trades if t.review_date <= day]

    assert past(h) == past(other) == past(short)
    assert any(t.sales for t in replay(BOOK, h, ignore_market=ignore_market))


def test_replay_equals_advancing_day_by_day_through_stored_records():
    h = random_history(5)
    trades = replay(BOOK, h)
    assert {t.state for t in trades} >= {"open", "closed"}
    assert any(len(t.sales) == 2 for t in trades)
    for expected in trades:
        series = h.returns[expected.symbol]
        chain = np.cumprod(1 + np.nan_to_num(series))
        first = int(np.flatnonzero(np.isfinite(series))[0])
        trade = new_trade(expected.setup, expected.symbol, expected.review_date)
        for i in range(h.sessions.index(expected.review_date), len(h.sessions)):
            day = h.sessions[i]
            ranked = h.ranks["s"].get(day)
            session = Session(
                day=day,
                ret=float(series[i]),
                exposure=float(h.exposure[i]),
                is_review_day=ranked is not None,
                rank=None if ranked is None else ranked.get(expected.symbol),
                levels=chain[first : i + 1],
            )
            trade = advance_trade(trade, session, BOOK)
            assert advance_trade(trade, session, BOOK) == trade  # the same day twice
            # through the stored form, as the live record does it
            record = PlaybookTradeRecord(
                id=uuid4(),
                rulebook_id="test",
                version=1,
                symbol=trade.symbol,
                name=trade.symbol,
                setup=trade.setup,
                review_date=trade.review_date,
                book="live",
                rulebook={},
                **record_fields(trade),
            )
            stored = PlaybookTradeRecord.model_validate_json(record.model_dump_json())
            trade = trade_from_record(stored)
        assert trade == expected
