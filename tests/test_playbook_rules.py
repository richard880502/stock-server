"""The playbook's rule engine: loading, hashing, computing and describing."""

from __future__ import annotations

import json
from datetime import date
from importlib import resources

import numpy as np
import pytest

from quant_signal.application.screener import PRESET_BY_KEY
from quant_signal.domain.playbook import (
    AlwaysMarket,
    EntryRule,
    MaBreakExit,
    MarginCrowdedWeakAvoid,
    QuarterLineMarket,
    TakeProfitExit,
    TimeStopExit,
    TwoLinesMarket,
)
from quant_signal.quant import playbook_rules as rules
from quant_signal.quant.market_timing import holding_by_session

PACKAGED = resources.files("quant_signal").joinpath("rulebooks")
ACTIVE_TEXT = PACKAGED.joinpath("quarter_line_lists_v1.json").read_text(encoding="utf-8")


def document(**changes) -> str:
    return json.dumps({**json.loads(ACTIVE_TEXT), **changes}, ensure_ascii=False)


def parse(text: str = ACTIVE_TEXT):
    return rules.parse_rulebook(text, PRESET_BY_KEY)


def test_packaged_rulebooks_load():
    books = rules.load_rulebooks(PRESET_BY_KEY)
    assert [(book.id, book.status) for book in books] == [
        ("quarter_line_lists", "active"),
        ("revenue_hold", "shadow"),
    ]
    assert rules.active_rulebook(books).id == "quarter_line_lists"
    for book in books:
        assert rules.describe_rulebook(book)


@pytest.mark.parametrize(
    "changes",
    [
        {"market": {"kind": "moon_phase"}},
        {"entry": {"trigger": "daily", "valid_sessions": 5}},
        {"exits": [{"kind": "stop_loss"}]},
        {"avoid": [{"kind": "rumour"}]},
        {"surprise_field": 1},
    ],
)
def test_unknown_kinds_and_fields_are_refused(changes):
    with pytest.raises(rules.RulebookError):
        parse(document(**changes))


def test_unknown_preset_and_bad_json_are_refused():
    with pytest.raises(rules.RulebookError, match="revenue_surprise"):
        rules.parse_rulebook(ACTIVE_TEXT, {"chip_momentum"})
    with pytest.raises(rules.RulebookError):
        parse("{")


def test_exactly_one_active_and_unique_versions(tmp_path):
    (tmp_path / "a.json").write_text(ACTIVE_TEXT, encoding="utf-8")
    (tmp_path / "b.json").write_text(document(id="other"), encoding="utf-8")
    with pytest.raises(rules.RulebookError, match="active"):
        rules.load_rulebooks(PRESET_BY_KEY, tmp_path)
    (tmp_path / "a.json").write_text(document(status="retired"), encoding="utf-8")
    (tmp_path / "b.json").write_text(document(id="other", status="shadow"), encoding="utf-8")
    with pytest.raises(rules.RulebookError, match="active"):
        rules.load_rulebooks(PRESET_BY_KEY, tmp_path)
    (tmp_path / "b.json").write_text(document(), encoding="utf-8")
    with pytest.raises(rules.RulebookError, match="same id"):
        rules.load_rulebooks(PRESET_BY_KEY, tmp_path)


def test_spec_hash_ignores_words_and_follows_parameters():
    data = json.loads(ACTIVE_TEXT)
    base = rules.spec_hash(parse())
    setups = data["setups"]
    renamed = [{**setup, "label": "別的名字"} for setup in setups]
    same = document(
        label="新名字",
        status="shadow",
        stats_checked=True,
        setups=renamed[::-1],
        exits=data["exits"][::-1],
    )
    assert rules.spec_hash(parse(same)) == base
    changed = [{**setups[0], "top_n": 19}, setups[1]]
    assert rules.spec_hash(parse(document(setups=changed))) != base
    market = {**data["market"], "confirm": 5}
    assert rules.spec_hash(parse(document(market=market))) != base
    assert len(base) == 64


def test_description_follows_the_parameters():
    market = {"kind": "quarter_line", "index": "TW", "window": 60, "confirm": 5}
    text = rules.describe_rulebook(parse(document(market=market)))[0]
    assert "連續 5 日站上 60 日均線（季線）" in text and "3 日" not in text


def test_shadow_rules_say_a_weak_market_does_not_sell():
    books = rules.load_rulebooks(PRESET_BY_KEY)
    active, shadow = (rules.describe_rulebook(book) for book in books)
    sentence = "大盤轉弱只停止進新股票，已持有的不因此賣出。"
    assert sentence in shadow and sentence not in active
    assert any("先賣出一半" in line for line in shadow)
    assert any("抱滿 60 個交易日" in line for line in shadow)
    assert any("5,000 萬元" in line for line in active)


def test_exposure_of_each_market_kind():
    levels = [100.0] * 60 + [90.0] * 3 + [110.0] * 3
    quarter = QuarterLineMarket(kind="quarter_line", index="TW", window=60, confirm=3)
    exposure = rules.exposure_by_session(quarter, levels)
    assert exposure[61] == 1.0 and exposure[62] == 0.0 and exposure[-1] == 1.0
    assert exposure.tolist() == holding_by_session(levels, 60, 3).astype(float).tolist()
    assert rules.min_history(quarter) == 62 and rules.market_index(quarter) == "TW"

    two = TwoLinesMarket(
        kind="two_lines", windows=[5, 20], confirm=2, levels=[0.3, 0.65, 1.0]
    )
    # A long fall, then a short rise: above the short line only.
    series = [200.0 - i for i in range(40)] + [170.0, 172.0]
    shares = rules.exposure_by_session(two, series)
    assert shares[39] == 0.3 and shares[-1] == 0.65 and shares[0] == 1.0
    assert rules.min_history(two) == 21 and "65%" in rules.describe_market(two)

    always = AlwaysMarket(kind="always")
    assert rules.exposure_by_session(always, levels).tolist() == [1.0] * len(levels)
    assert rules.market_index(always) is None and rules.min_history(always) == 0


def test_exposure_uses_no_later_session():
    rng = np.random.default_rng(1)
    levels = 100 * np.cumprod(1 + rng.normal(0, 0.02, 300))
    full = holding_by_session(levels, 20, 3)
    assert holding_by_session(levels[:150], 20, 3).tolist() == full[:150].tolist()


def test_revenue_day_is_the_first_review_after_the_tenth():
    entry = EntryRule(trigger="revenue_day", valid_sessions=5)
    reviews = [date(2025, 1, d) for d in (3, 10, 17, 24, 31)] + [date(2025, 2, 14)]
    opened = [
        day
        for previous, day in zip([None, *reviews], reviews, strict=False)
        if rules.is_entry_review(entry, day, previous)
    ]
    assert opened == [date(2025, 1, 17), date(2025, 2, 14)]
    # A history that starts late in a month does not know whether that month's list is out.
    assert not rules.is_entry_review(entry, date(2020, 3, 27), None)
    assert rules.is_entry_review(entry, date(2020, 4, 17), date(2020, 4, 10))
    assert rules.is_entry_review(entry, date(2020, 4, 17), None)
    weekly = EntryRule(trigger="weekly_review", valid_sessions=5)
    assert all(rules.is_entry_review(weekly, day, None) for day in reviews)


def test_the_words_about_the_list_follow_the_trigger():
    weekly = EntryRule(trigger="weekly_review", valid_sessions=5)
    monthly = EntryRule(trigger="revenue_day", valid_sessions=5)
    assert "每週" in rules.describe_refresh(weekly) and "每月" in rules.describe_refresh(monthly)
    assert rules.describe_listed(weekly, 1) == "本週新上榜"
    assert rules.describe_listed(monthly, 1) == "本月新上榜"
    assert "3 週" in rules.describe_listed(weekly, 3)
    assert "3 個月" in rules.describe_listed(monthly, 3)


def context(**changes) -> rules.ExitContext:
    values = {
        "exposure": 1.0,
        "is_review_day": False,
        "rank": 1,
        "keep_top": 60,
        "sessions_held": 1,
        "return_pct": 0.0,
    }
    return rules.ExitContext(**{**values, **changes})


def test_market_off_and_rank_drop():
    exits = parse().exits
    assert rules.exit_signal(exits, context()) is None
    assert rules.exit_signal(exits, context(exposure=0.0)).kind == "market_off"
    assert rules.exit_signal(exits, context(rank=None)) is None  # not a review day
    for rank in (None, 61):
        signal = rules.exit_signal(exits, context(is_review_day=True, rank=rank))
        assert (signal.kind, signal.fraction) == ("rank_drop", 1.0)
    assert rules.exit_signal(exits, context(is_review_day=True, rank=60)) is None


def test_time_stop_and_take_profit():
    exits = [
        TimeStopExit(kind="time_stop", sessions=60, restart_on_relist=True),
        TakeProfitExit(kind="take_profit", pct=20, fraction=0.5),
    ]
    assert rules.exit_signal(exits, context(sessions_held=58, return_pct=19.9)) is None
    assert rules.exit_signal(exits, context(sessions_held=59)).kind == "time_stop"
    half = rules.exit_signal(exits, context(return_pct=20.0))
    assert (half.kind, half.fraction) == ("take_profit", 0.5)
    assert rules.exit_signal(exits, context(return_pct=30.0, partial_taken=True)) is None
    # The full exit wins over the partial one.
    assert rules.exit_signal(exits, context(sessions_held=59, return_pct=30.0)).fraction == 1.0
    assert rules.exit_signal(exits, context(exposure=0.0)) is None
    stop = exits[0]
    assert rules.restarts_clock(stop, is_review_day=True, rank=5, top_n=10)
    assert not rules.restarts_clock(stop, is_review_day=True, rank=11, top_n=10)
    assert not rules.restarts_clock(stop, is_review_day=False, rank=5, top_n=10)
    assert "重新起算" in rules.describe_exit(stop, [])


def test_ma_break():
    rule = MaBreakExit(kind="ma_break", window=3, only_when_market_off=True)
    falling, rising = [10.0, 10.0, 9.0], [9.0, 10.0, 11.0]
    assert rules.exit_holds(rule, context(exposure=0.0, levels=falling))
    assert not rules.exit_holds(rule, context(exposure=1.0, levels=falling))
    assert not rules.exit_holds(rule, context(exposure=0.0, levels=rising))
    assert not rules.exit_holds(rule, context(exposure=0.0, levels=falling[1:]))
    assert "大盤轉為空手期間" in rules.describe_exit(rule, [])


def test_margin_crowded_weak_and_avoid():
    rule = MarginCrowdedWeakAvoid(
        kind="margin_crowded_weak", usage_top_pct=10, ret_60d_bottom_pct=30
    )
    usage = {f"s{i}": float(i) for i in range(20)}
    ret = {f"s{i}": float(-i) for i in range(20)}
    ret["s0"], usage["s1"] = None, None
    found = rules.margin_crowded_weak(rule, usage, ret)
    assert [symbol for symbol, holds in found.items() if holds] == ["s18", "s19"]
    assert found["s0"] is None and found["s1"] is None and found["s5"] is False
    assert rules.avoid_holds(rule, flags=[], crowded_weak=None) is None
    disposition = parse().avoid[0]
    assert rules.avoid_holds(disposition, flags=["disposition"], crowded_weak=None) is True
    assert rules.avoid_holds(disposition, flags=[], crowded_weak=True) is False
