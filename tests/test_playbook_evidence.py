"""The facts behind a verdict, always built by the real builders: what they say, how they are
graded, and that none of them changes what the rules decide."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from test_playbook_service import (
    FRIDAY,
    ODDS,
    STOCKS,
    A,
    B,
    C,
    World,
    at,
    book,
    condition,
    set_levels,
)

from quant_signal.application.playbook import next_entry_review
from quant_signal.application.playbook_evidence import (
    FactSheet,
    MarketState,
    add_market_facts,
    add_odds_facts,
    add_price_facts,
    add_rule_facts,
    add_stock_facts,
    compact_fact,
    contradictions,
    evidence_grade_text,
    index_moves,
    record_notes,
)
from quant_signal.application.screener import VERSION
from quant_signal.domain.models import RiskFlag
from quant_signal.domain.playbook import OddsSet, OddsSlice, PlaybookVerdict
from quant_signal.quant import claim_check
from quant_signal.quant.price_levels import PriceLevels


def by_id(verdict_or_sheet) -> dict:
    return {fact.id: fact for fact in verdict_or_sheet.facts}


def price_levels_of(close=105.0) -> PriceLevels:
    values = {name: None for name in PriceLevels.__dataclass_fields__}
    return PriceLevels(**{**values, "close": close, "ma20": 108.0, "ma60": 110.0})


def built() -> dict:
    """Facts of one stock out of the real builders, for the grading rules."""
    sheet = FactSheet(FRIDAY, book().evidence_grades)
    add_market_facts(sheet, MarketState(FRIDAY, 0.0, "加權指數"))
    add_rule_facts(sheet, book().setups)
    add_stock_facts(
        sheet,
        metrics={"ret_60d": -5.0, "revenue_yoy_pct": 30.0, "trust_streak": 5},
        flags=[],
        margin_usage_pct=3.0,
    )
    add_price_facts(sheet, price_levels_of())
    add_odds_facts(sheet, "odds", ODDS)
    return by_id(sheet)


# --------------------------------------------------------------------------- A1: the close


@pytest.mark.parametrize(
    ("ids", "grade"),
    [
        (["price.close"], "weak"),
        (["price.close", "price.ma60"], "weak"),
        (["price.close", "trend.ret_60d"], "weak"),
        (["price.close", "flow.trust_streak"], "rejected"),  # the close adds nothing
        (["price.close", "odds.win_rate_pct"], "stands"),
        (["market.state"], "stands"),
        (["rule.top_n.surprise"], "weak"),  # a threshold alone says nothing of the stock
    ],
)
def test_the_close_does_not_turn_an_untested_claim_into_one_that_stands(ids, grade):
    facts = built()
    assert not facts["price.close"].in_stats
    assert claim_check.ceiling(ids, facts) == grade


# --------------------------------------------------------------------------- A2, A3: records


def slice_of(label, trades, expectancy):
    return OddsSlice(
        label=label,
        first_day=date(2025, 1, 20),
        last_day=date(2025, 5, 13),
        trades=trades,
        expectancy_pct=expectancy,
        win_rate_pct=40,
        payoff=1.2,
        median_pct=-2,
    )


FULL = ODDS.model_copy(
    update={
        "excess_pct": 1.4,
        "early": slice_of("前段", 120, 4.0),
        "late": slice_of("後段", 300, 1.1),
        "by_year": [slice_of("2022", 252, 0.7), slice_of("2025", 91, -4.1)],
    }
)


async def world_with_records(**kwargs) -> World:
    world = await World(**kwargs).fill(stats=None)
    await world.set_stats("enough")
    stats = world.repo.playbook_stats
    key = next(iter(stats))
    stats[key] = stats[key].model_copy(
        update={
            "setups": {
                "surprise": OddsSet(
                    setup="surprise",
                    label="營收驚奇",
                    normal=FULL,
                    market_ignored=FULL,
                    evidence_grade="enough",
                )
            }
        }
    )
    return world


async def test_both_records_carry_what_tells_whether_they_can_be_trusted():
    world = await world_with_records(market_up=False)
    verdict = await world.verdict(A)
    facts = by_id(verdict)
    for prefix in ("odds", "odds_ignored"):
        for key, text in (
            ("excess_pct", "+1.4%"),
            ("expectancy_low", "+0.6%"),
            ("expectancy_high", "+3.7%"),
            ("late_expectancy_pct", "+1.1%"),
            ("after_design_trades", "0 筆"),
            ("median_sessions", "34 日"),
        ):
            fact = facts[f"{prefix}.{key}"]
            assert (fact.text, fact.in_stats) == (text, True), fact.id
        # 120 trades are fewer than the rulebook asks for.
        early = facts[f"{prefix}.early_expectancy_pct"]
        assert early.text == "+4.0%（只有 120 筆，樣本少）" and not early.in_stats
    assert facts["odds.designed_on"].text == "2026/12/23"
    assert not [fact_id for fact_id in facts if fact_id.startswith("odds.year_")]
    year = facts["odds_ignored.year_2025_expectancy_pct"]
    assert year.text == "2025 年平均每筆 -4.1%（只有 91 筆，樣本少）" and "樣本少" in year.label
    assert claim_check.ceiling([year.id], facts) == "weak"
    assert facts["odds_ignored.year_2022_expectancy_pct"].in_stats
    assert all("不看大盤" not in fact.label for fact in verdict.facts)
    assert facts["odds_ignored.win_rate_pct"].label == "大盤空手時仍照名單買：勝率"


async def test_the_second_record_matches_now_only_while_the_market_rule_is_out():
    down = await (await world_with_records(market_up=False)).verdict(A)
    up = await (await world_with_records()).verdict(A)
    assert "才對應現在的情況" in "".join(record_notes(down.facts))
    assert "不是現在的情況" in "".join(record_notes(up.facts))
    assert "不是這檔股票自己的成績" in record_notes(up.facts)[-1]
    unlisted = await (await World().fill()).verdict(C)
    assert record_notes(unlisted.facts) == []
    assert evidence_grade_text("enough").startswith("達到門檻")
    assert evidence_grade_text(None) == ""


# --------------------------------------------------------------------------- A4: the market


async def test_before_the_crossing_no_number_of_days_is_given():
    world = await World().fill(index=False)
    await set_levels(world, [15000.0] * 5)
    verdict = await world.verdict(A)
    facts = by_id(verdict)
    assert "market.streak" not in facts and "market.days_needed" not in facts
    rule = facts["market.confirm_rule"]
    assert rule.text == "站上均線後，要連續 3 日收盤在均線上才轉為可進場" and rule.in_stats
    assert facts["market.confirm_days"].value == 3
    assert facts["market.ret_20d"].value < -20 and not facts["market.ret_20d"].in_stats
    assert facts["market.line_change_5d"].text.startswith("-")
    needed = condition(verdict, "market").needed_text
    assert "今天的均線" in needed and "近 5 日下移" in needed
    text = (await world.today()).market.change_text
    assert "目前還在均線下方" in text and "連續 0 日" not in text and "近 5 日下移" in text


@pytest.mark.parametrize(
    ("levels", "side", "turn"),
    [([15000.0] * 5 + [25000.0], "上方", "可進場"), ([15000.0] * 2, "下方", "空手")],
)
async def test_after_the_crossing_the_days_say_on_which_side(levels, side, turn):
    world = await World().fill(index=False)
    await set_levels(world, levels)
    facts = by_id(await world.verdict(A))
    assert side in facts["market.streak"].label
    assert turn in facts["market.days_needed"].label
    assert "market.confirm_rule" not in facts


async def test_while_holding_the_rule_is_worded_the_other_way():
    world = await World().fill()
    assert "跌破均線後" in by_id(await world.verdict(A))["market.confirm_rule"].text
    assert "目前還在均線上方" in (await world.today()).market.change_text


def test_the_moves_of_the_index_need_enough_closes():
    assert index_moves([100.0] * 20, 60) == (None, None)
    closes = [100.0] * 60 + [160.0] * 5
    assert index_moves(closes, 60) == (60.0, 5.0)  # five closes of 160 replaced five of 100
    assert index_moves(closes[1:], 60) == (60.0, None)


# --------------------------------------------------------------------------- A5: thresholds


async def test_the_thresholds_and_dates_of_the_list_can_be_quoted():
    facts = by_id(await (await World().fill()).verdict(A))
    texts = {
        "rule.top_n.surprise": "前 2 名",
        "rule.keep_top.surprise": "前 3 名",
        "entry.sessions_left": "4 個交易日",
        "entry.valid_until": "12/24",
        "entry.next_review": "12/24",  # Friday the 25th is a holiday
    }
    assert {fact_id: facts[fact_id].text for fact_id in texts} == texts
    assert all(facts[fact_id].in_stats for fact_id in texts)
    # Not listed: the thresholds and the next list still are facts, this list's dates are not.
    facts = by_id(await (await World().fill()).verdict(C))
    assert "rule.top_n.surprise" in facts and "entry.next_review" in facts
    assert "entry.sessions_left" not in facts and "entry.valid_until" not in facts


async def test_the_last_valid_day_of_a_list_does_not_read_as_expired():
    verdict = await (await World(last=date(2026, 12, 17)).fill()).verdict(A)
    left = by_id(verdict)["entry.sessions_left"]
    assert (verdict.status, left.value, left.unit) == ("enter", 0, "個交易日")
    assert left.text == "0 個交易日（今天是最後一個有效日）" and left.label.startswith("今天之後")


def test_the_next_list_of_a_monthly_rulebook_is_after_the_revenue_deadline():
    monthly = book("revenue_hold_v1.json")
    reviews = [date(2026, 12, 4), date(2026, 12, 11)]
    assert next_entry_review(monthly, reviews, FRIDAY) == date(2027, 1, 15)
    assert next_entry_review(book(), reviews, date(2026, 12, 16)) == FRIDAY


async def test_a_list_that_expires_before_the_market_can_turn_is_pointed_out():
    async def keys(last, levels):
        world = await World(last=last).fill(index=False)
        await set_levels(world, levels)
        verdict = await world.verdict(A)
        return {item.key: item for item in verdict.contradictions}, verdict

    # Two sessions left and three closes needed.
    found, verdict = await keys(date(2026, 12, 22), [15000.0] * 5)
    assert verdict.entry.sessions_left == 2 and "12/24" in found["list_expires_first"].text
    assert set(found["list_expires_first"].fact_ids) <= set(by_id(verdict))
    assert "list_expires_first" not in (await keys(FRIDAY, [15000.0] * 5))[0]  # four left
    # Already two closes above the line: one more turns it in time.
    found, _ = await keys(date(2026, 12, 22), [15000.0] * 5 + [25000.0] * 2)
    assert "listed_market_off" in found and "list_expires_first" not in found


@pytest.mark.parametrize(("left", "days"), [(None, 3), (2, None), (3, 3)])
def test_nothing_is_said_of_the_expiry_when_it_is_not_certain(left, days):
    found = contradictions(
        as_of=FRIDAY,
        listed_keep_top={"surprise": 3},
        rank_now={"surprise": 1},
        market_exposure=0,
        metrics={},
        atr_pct=None,
        sessions_left=left,
        market_days_needed=days,
        next_review=date(2026, 12, 24),
    )
    assert [item.key for item in found] == ["listed_market_off"]


# --------------------------------------------------------------------------- A6: disposition


def flag(kind="disposition", end=date(2026, 12, 24), **changes) -> RiskFlag:
    data = {
        "symbol": A,
        "kind": kind,
        "start_date": date(2026, 12, 14),
        "end_date": end,
        "reason": "連續三次",
        "source": "twse_punish",
        "available_at": at(date(2026, 12, 11)),
        **changes,
    }
    return RiskFlag(**data)


DISPOSED = {A: {"score": 85, "flags": ("disposition",)}}


async def test_a_disposition_says_until_when():
    world = await World().fill(rows=DISPOSED)
    later = flag(start_date=date(2026, 12, 16), end=date(2026, 12, 29))
    notice = flag("attention", date(2026, 12, 31), source="twse_notice")
    await world.repo.upsert_risk_flags([flag(), later, notice])
    verdict = await world.verdict(A)
    facts = by_id(verdict)
    until = facts["risk.disposition_until"]
    assert (until.text, until.grade) == ("目前公告到 12/29", "risk_only")
    # 12/21-24, 12/28 and 12/29; the 25th is a holiday.
    assert facts["risk.disposition_sessions_left"].text == "6 個交易日"
    assert verdict.status == "avoid"
    text = verdict.avoid[0].text
    assert text.startswith("處置股不進場。目前公告到 12/29") and "下一次名單日" in text


@pytest.mark.parametrize(
    ("start", "end", "known", "text"),
    [
        # Announced this evening: overlapping, or from the session after the current period.
        (date(2026, 12, 21), date(2027, 1, 6), at(FRIDAY, 17), "目前公告到 1/6"),
        (date(2026, 12, 28), date(2027, 1, 8), at(FRIDAY, 17), "目前公告到 1/8"),
        (date(2026, 12, 21), date(2027, 1, 6), at(date(2026, 12, 19), 9), "目前公告到 12/24"),
        (date(2027, 1, 4), date(2027, 1, 15), at(FRIDAY, 17), "目前公告到 12/24"),  # after a gap
    ],
)
async def test_an_announced_extension_counts_before_it_starts(start, end, known, text):
    world = await World().fill(rows=DISPOSED)
    extension = flag(start_date=start, end=end, available_at=known)
    await world.repo.upsert_risk_flags([flag(), extension])
    verdict = await world.verdict(A)
    assert by_id(verdict)["risk.disposition_until"].text == text
    assert text in verdict.avoid[0].text


async def test_a_disposition_without_a_date_is_missing_not_guessed():
    world = await World().fill(rows=DISPOSED)
    await world.repo.upsert_risk_flags([flag(end=None)])
    verdict = await world.verdict(A)
    assert "risk.disposition_until" in {item.id for item in verdict.missing}
    assert (verdict.status, verdict.avoid[0].text) == ("avoid", "處置股不進場。")


async def test_an_attention_flag_gives_no_date():
    world = await World().fill(rows={A: {"score": 85, "flags": ("attention",)}})
    await world.repo.upsert_risk_flags([flag("attention")])
    verdict = await world.verdict(A)
    assert not [fact_id for fact_id in by_id(verdict) if "disposition_" in fact_id]
    assert not [item for item in verdict.missing if "disposition_" in item.id]


# --------------------------------------------------------------------------- A7: revenue


@pytest.mark.parametrize(
    ("period", "text", "end"),
    [("2026-11", "11 月營收", date(2026, 11, 30)), ("2025-12", "12 月營收", date(2025, 12, 31))],
)
async def test_revenue_is_dated_by_its_month(period, text, end):
    world = await World().fill(rows={A: {"score": 85, "metrics": {"revenue_period": period}}})
    facts = by_id(await world.verdict(A))
    assert (facts["revenue.period"].text, facts["revenue.period"].as_of) == (text, end)
    assert facts["revenue.yoy"].as_of == facts["revenue.surprise"].as_of == end
    assert facts["trend.ret_60d"].as_of == FRIDAY


# --------------------------------------------------------------------------- A9: context

CONTEXT = {
    "stock.industry",
    "trend.vs_industry_60d",
    "flow.foreign_ratio_60d",
    "value.pe_percentile",
    "flow.margin_change_20d",
}


async def with_industry(world: World, members: list[str]) -> None:
    rows = await world.repo.list_market_factors(FRIDAY, VERSION)
    extra = {
        "foreign_flow_ratio_60d": -2.5,
        "pe_percentile_250d": 88.0,
        "margin_change_20d_pct": 12.0,
    }
    await world.repo.replace_market_factors(
        FRIDAY,
        VERSION,
        [
            row.model_copy(
                update={
                    "industry_code": "24" if row.symbol in members else "17",
                    "industry_name": "半導體業" if row.symbol in members else "金融保險業",
                    "metrics": {**row.metrics, **(extra if row.symbol == A else {})},
                }
            )
            for row in rows
        ],
    )


async def test_context_facts_are_untested_and_need_enough_peers():
    world = await World().fill()
    symbols = list(STOCKS)
    await with_industry(world, symbols[:6])
    verdict = await world.verdict(A)
    facts = by_id(verdict)
    assert set(facts) >= CONTEXT
    assert {(facts[i].grade, facts[i].in_stats) for i in CONTEXT} == {("untested", False)}
    assert facts["stock.industry"].text == "半導體業"
    # 20 against the median of its five peers, 19 to 15.
    assert facts["trend.vs_industry_60d"].text == "+3.0 個百分點"
    assert facts["flow.foreign_ratio_60d"].text == "-2.5%"
    await with_industry(world, symbols[:5])  # four peers
    assert "trend.vs_industry_60d" not in by_id(await world.service.for_symbol(A, as_of=FRIDAY))


async def test_missing_context_is_left_out_not_reported():
    verdict = await (await World().fill()).verdict(A)
    assert not CONTEXT & set(by_id(verdict))
    assert not CONTEXT & {item.id for item in verdict.missing}


# --------------------------------------------------------------------------- A10: the payload


def test_a_compact_fact_leaves_the_defaults_out():
    facts = built()
    assert compact_fact(facts["trend.ret_60d"], FRIDAY) == {
        "id": "trend.ret_60d",
        "label": "近 60 日報酬",
        "text": "-5.0%",
        "unit": "%",
    }
    state = compact_fact(facts["market.state"], FRIDAY + timedelta(days=3))
    assert state["in_win_rate"] is True and state["as_of"] == "2026-12-18" and "unit" not in state
    assert compact_fact(facts["risk.disposition"], FRIDAY)["grade"] == "risk_only"


# --------------------------------------------------------------------------- the verdict stays


@pytest.mark.parametrize(
    ("kwargs", "fill", "expected"),
    [
        ({}, {}, {A: "enter", B: "enter", C: "not_listed"}),
        ({"market_up": False}, {}, {A: "wait", B: "wait", C: "not_listed"}),
        ({}, {"stats": None}, {A: "wait", B: "wait", C: "not_listed"}),
        ({}, {"stats": "weak"}, {A: "wait", B: "wait", C: "not_listed"}),
        ({}, {"stats": "poor"}, {A: "wait", B: "wait", C: "not_listed"}),
        ({}, {"rows": DISPOSED}, {A: "avoid", B: "enter", C: "enter"}),
        (
            {},
            {"rows": {A: {"score": None, "metrics": {"revenue_surprise": None}}}},
            {A: "insufficient", B: "enter", C: "enter"},
        ),
    ],
)
async def test_no_fact_changes_what_the_rules_say(kwargs, fill, expected):
    world = await World(**kwargs).fill(**fill)
    before = {symbol: (await world.verdict(symbol)).status for symbol in expected}
    assert before == expected
    listed = {e.symbol: e.status for e in (await world.today()).lists[0].entries}
    assert listed == {s: status for s, status in expected.items() if s in listed}

    # The same day with every new input present.
    await with_industry(world, list(STOCKS))
    await world.repo.upsert_risk_flags([flag()])
    for symbol, status in expected.items():
        verdict = await world.service.for_symbol(symbol, as_of=FRIDAY)
        assert verdict.status == status
        assert len(by_id(verdict)) == len(verdict.facts)  # no id twice
        PlaybookVerdict.model_validate(verdict.model_dump(mode="json"))


def test_a_number_that_rounds_to_zero_has_no_sign():
    from quant_signal.application.playbook_evidence import number_text

    assert number_text(-0.04, "%", signed=True) == "0.0%"
    assert number_text(0.04, "%", signed=True) == "0.0%"
    assert number_text(-0.04, "%") == "0.0%"
    assert number_text(-0.06, "%", signed=True) == "-0.1%"
    assert number_text(0.06, "%", signed=True) == "+0.1%"
