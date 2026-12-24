"""How far a claim may be rated and which claims are left out, on sentences the production
models wrote on 2026-12-24 (their numbers put back as fact ids). The facts come from the real
builders."""

from __future__ import annotations

from importlib import resources

import pytest
from test_playbook_service import FRIDAY, ODDS

from quant_signal.application import playbook_debate
from quant_signal.application.playbook_evidence import (
    FactSheet,
    MarketState,
    add_disposition_facts,
    add_entry_facts,
    add_market_facts,
    add_odds_facts,
    add_price_facts,
    add_rule_facts,
    add_stock_facts,
)
from quant_signal.application.screener import PRESET_BY_KEY
from quant_signal.domain.market_timing import MarketTiming, TimingThreshold
from quant_signal.domain.playbook import ClaimDraft, DebaterOutput
from quant_signal.quant import claim_check
from quant_signal.quant import playbook_rules as rules
from quant_signal.quant.price_levels import PriceLevels


def facts_of(*, surprise=77, chips=132, flags=(), days_to_ex=None, until=None):
    text = resources.files("quant_signal").joinpath("rulebooks", "quarter_line_lists_v1.json")
    book = rules.parse_rulebook(text.read_text("utf-8"), PRESET_BY_KEY)
    sheet = FactSheet(FRIDAY, book.evidence_grades)
    timing = MarketTiming.model_construct(
        threshold=TimingThreshold.model_construct(
            value=42645.0, distance_pct=-10.8, move_needed_pct=12.1
        ),
        confirm=3,
        streak_days=0,
        days_needed=3,
        high=None,
        summary=None,
    )
    market = MarketState(FRIDAY, 0.0, "加權指數", timing=timing, return_20d_pct=-5.0)
    add_market_facts(sheet, market)
    add_rule_facts(sheet, book.setups)
    add_entry_facts(sheet, sessions_left=4, valid_until=FRIDAY, next_review=FRIDAY)
    metrics = dict.fromkeys(
        ("ret_5d", "ret_20d", "ret_60d", "ma60_gap_pct", "ma20_gap_pct", "revenue_yoy_pct"), 3.9
    )
    metrics |= dict.fromkeys(
        ("revenue_yoy_3m_pct", "revenue_surprise", "revenue_vs_12m_high_pct", "trust_streak"), 2.0
    )
    metrics |= {"margin_flow_ratio_20d": -0.9, "dealer_flow_ratio_60d": 2.1}
    metrics["days_to_ex"] = days_to_ex
    add_stock_facts(sheet, metrics=metrics, flags=list(flags), margin_usage_pct=1.2)
    if until:
        add_disposition_facts(sheet, until)
    levels = dict.fromkeys(PriceLevels.__dataclass_fields__)
    levels |= {"close": 225.0, "ma20": 218.5, "ma60": 231.5, "low60": 200.0, "atr14_pct": 3.4}
    add_price_facts(sheet, PriceLevels(**levels))
    add_odds_facts(sheet, "odds", ODDS)
    add_odds_facts(sheet, "odds_ignored", ODDS)
    for key, rank in (("surprise", surprise), ("chips", chips)):
        sheet.add(
            f"stock.rank.{key}", "名單日名次", rank, f"第 {rank} 名", unit="名", in_stats=True
        )
    return {fact.id: fact for fact in sheet.facts}


NOT_LISTED = {}
LISTED = {"surprise": 9, "chips": 10}


@pytest.mark.parametrize(
    ("side", "world", "text", "limit"),
    [
        # 2317 B1: the close against its averages.
        (
            "bull", NOT_LISTED,
            "收盤 {{price.close}} 高於月線 {{price.ma20}}，近期報酬 {{trend.ret_20d}} 為正，"
            "但股價仍在季線 {{price.ma60}} 之下。",
            "weak",
        ),
        # 2317 B2: a rank outside the list does not make a bull claim stronger.
        (
            "bull", NOT_LISTED,
            "最新營收年增率 {{revenue.yoy}}，高於近期累計營收年增 {{revenue.yoy_3m}}，"
            "不過營收驚奇名單日名次為{{stock.rank.surprise}}，未進入規則名單。",
            "weak",
        ),
        # 2454 B1, the same with the threshold beside it.
        (
            "bull", {"surprise": 107, "chips": 267},
            "營收驚奇達 {{revenue.surprise}}，在營收驚奇名單日排在{{stock.rank.surprise}}，"
            "名單只取{{rule.top_n.surprise}}，基本面數據仍偏正向。",
            "weak",
        ),
        # 2881 B2: risks that did not happen.
        (
            "bull", NOT_LISTED,
            "籌碼面的風險標記較少：融資使用率估計為 {{risk.margin_usage_pct}}，"
            "處置股為{{risk.disposition}}，董監高質押為{{risk.high_pledge}}。",
            "weak",
        ),
        # 3037 B1: revenue alone.
        (
            "bull", NOT_LISTED,
            "最新營收年增率為 {{revenue.yoy}}，近期累計營收年增為 {{revenue.yoy_3m}}，"
            "顯示成長沒有放慢。",
            "weak",
        ),
        # 6446 B1: on both lists.
        (
            "bull", LISTED,
            "這檔同時列在營收驚奇名單{{stock.rank.surprise}}與強勢籌碼名單{{stock.rank.chips}}，"
            "營收與籌碼條件都符合規則。",
            "stands",
        ),
        ("bull", {"surprise": 20}, "營收驚奇名單日名次為{{stock.rank.surprise}}。", "stands"),
        ("bull", {"surprise": 21}, "營收驚奇名單日名次為{{stock.rank.surprise}}。", "weak"),
        # On one list and off the other: the one that supports the side counts.
        (
            "bull", {"surprise": 2, "chips": 102},
            "營收驚奇{{stock.rank.surprise}}，強勢籌碼{{stock.rank.chips}}。", "stands",
        ),
        # 2881 S1, 6526 S4.
        (
            "bear", {"surprise": 467, "chips": 254},
            "這檔在營收驚奇名單日排在{{stock.rank.surprise}}，強勢籌碼名單日排在"
            "{{stock.rank.chips}}，都未達名單條件。",
            "stands",
        ),
        (
            "bear", {"surprise": 2, "chips": 102},
            "營收驚奇名單日名次為{{stock.rank.surprise}}，但強勢籌碼名單日名次只有"
            "{{stock.rank.chips}}，籌碼面沒有同步領先。",
            "stands",
        ),
        # 2603 S4: inside the list, if only just.
        (
            "bear", {"surprise": 20},
            "名次為{{stock.rank.surprise}}，正好落在名單邊緣，名單只取{{rule.top_n.surprise}}。",
            "weak",
        ),
        # 2317 S3: below its line.
        (
            "bear", NOT_LISTED,
            "收盤{{price.close}}仍低於季線{{price.ma60}}，波段報酬為{{trend.ret_60d}}。", "weak",
        ),
        # 6614 S2, with the flag raised and not.
        (
            "bear", {"flags": ("disposition",)},
            "該股是否為處置股的資料為「{{risk.disposition}}」，符合規則的避開條件。", "stands",
        ),
        (
            "bear", NOT_LISTED,
            "該股是否為處置股的資料為「{{risk.disposition}}」，但仍有風險。", "weak",
        ),
        ("bear", {"days_to_ex": 3}, "距除權息日 {{risk.days_to_ex}}，股價會調整。", "stands"),
        ("bear", NOT_LISTED, "融資使用率 {{risk.margin_usage_pct}} 偏高。", "weak"),
        # A risk never speaks for the bull, and a far ex-date for nobody.
        (
            "bull", {"flags": ("disposition",)},
            "這檔雖是處置股（{{risk.disposition}}），但營收年增{{revenue.yoy}}，成長仍強。", "weak",
        ),
        (
            "bull", {"flags": ("high_pledge",)},
            "董監高質押為{{risk.high_pledge}}，但營收年增{{revenue.yoy}}。", "weak",
        ),
        (
            "bull", {"days_to_ex": 170},
            "營收年增{{revenue.yoy}}，距除權息日還有{{risk.days_to_ex}}。", "weak",
        ),
        (
            "bull", {"days_to_ex": 3},
            "投信連買{{flow.trust_streak}}，距除權息日{{risk.days_to_ex}}。", "weak",
        ),
        ("bear", {"days_to_ex": 170}, "距除權息日 {{risk.days_to_ex}}。", "weak"),
        # The dates of a 處置 speak of one that is on.
        (
            "bear", {"flags": ("disposition",), "until": FRIDAY},
            "這是處置股，{{risk.disposition_until}}。", "stands",
        ),
        (
            "bear", {"flags": ("disposition",), "until": FRIDAY},
            "處置還剩{{risk.disposition_sessions_left}}。", "stands",
        ),
        ("bear", {"until": FRIDAY}, "這檔的處置{{risk.disposition_until}}。", "weak"),
        # The market rule and the record count for both sides.
        ("bear", LISTED, "大盤規則目前為{{market.state}}。", "stands"),
        ("bull", LISTED, "歷史勝率為{{odds.win_rate_pct}}。", "stands"),
        # 6526 B4, 2379 S4 and 2603 B1: the market or the record beside facts of the stock is
        # background and lifts nothing.
        (
            "bull", LISTED,
            "收盤{{price.close}}高於月線{{price.ma20}}，在大盤與均線距離為"
            "{{market.distance_pct}}的環境下，個股走勢相對強勢，但後續走勢仍不確定。",
            "weak",
        ),
        (
            "bear", LISTED,
            "歷史勝率為{{odds.win_rate_pct}}，中位數為{{odds.median_pct}}，"
            "名單名次領先{{stock.rank.surprise}}仍有風險。",
            "weak",
        ),
        (
            "bull", {"chips": 20},
            "強勢籌碼名單日名次為{{stock.rank.chips}}，符合名單條件；同類訊號的歷史勝率"
            "{{odds.win_rate_pct}}高於打平勝率{{odds.breakeven_win_pct}}。",
            "stands",
        ),
        # 1795 S2: a raised flag stands on its own.
        (
            "bear", {"flags": ("disposition",)},
            "處置股欄位為「{{risk.disposition}}」，符合規則的避開條件，而大盤規則同時為"
            "{{market.state}}。",
            "stands",
        ),
        # The close or a date beside the market does not make it a claim on the stock.
        ("bear", LISTED, "收盤{{price.close}}，大盤規則為{{market.state}}。", "stands"),
        ("bear", LISTED, "大盤規則為{{market.state}}，名單還剩{{entry.sessions_left}}。", "stands"),
        ("bull", LISTED, "投信連買{{flow.trust_streak}}，大盤規則為{{market.state}}。", "rejected"),
        # Useless data stays useless beside a price or a threshold.
        (
            "bull", LISTED,
            "投信連買 {{flow.trust_streak}}，收盤 {{price.close}}，名單只取{{rule.top_n.chips}}。",
            "rejected",
        ),
    ],
)
def test_the_ceiling_on_real_sentences(side, world, text, limit):
    facts = facts_of(**world)
    checked, reasons = claim_check.check_claim(ClaimDraft(id="X1", text=text), facts, side)
    assert reasons == []
    assert checked.ceiling == checked.claim.max_verdict == limit


def test_without_its_threshold_a_rank_supports_neither_side():
    facts = facts_of(**LISTED)
    del facts["rule.top_n.surprise"]
    for side in ("bull", "bear"):
        assert claim_check.ceiling(["stock.rank.surprise"], facts, side) == "weak"


# 2379, 2395 and 8050: what the bear and the bull wrote about the market and the record.
MARKET = (
    "大盤規則目前是{{market.state}}，規則持股比例為{{market.exposure}}，加權指數與季線的距離為"
    "{{market.distance_pct}}，進場條件尚未符合。"
)
EXPIRY = "大盤到均線還需{{market.move_needed_pct}}，名單還剩{{entry.sessions_left}}，仍不確定。"
DEEPER = (
    "大盤空手時照名單買，賠的平均為{{odds_ignored.avg_loss_pct}}，"
    "遵守規則時為{{odds.avg_loss_pct}}。"
)
RECORD = "歷史勝率為{{odds.win_rate_pct}}，中位數為{{odds.median_pct}}，虧損的樣本較多。"
STRETCH = (
    "收盤{{price.close}}與月線的距離達{{trend.ma20_gap_pct}}，平常日波動為{{price.atr14_pct}}。"
)
STANDING = "名次{{stock.rank.surprise}}，歷史勝率為{{odds.win_rate_pct}}。"


def checked_side(*claims, strongest="S1", **world):
    output = DebaterOutput(
        claims=[
            {"id": f"S{n}", **(c if isinstance(c, dict) else {"text": c})}
            for n, c in enumerate(claims, 1)
        ],
        strongest=strongest,
        concede={"fact": "revenue.yoy", "text": "營收年增{{revenue.yoy}}"},
    )
    return claim_check.check_side(output, facts_of(**{**LISTED, **world}), "bear")


@pytest.mark.parametrize(
    ("claims", "kept", "repeated"),
    [
        ((MARKET, DEEPER, RECORD, STRETCH), ["S1", "S4"], 2),  # 8050
        ((MARKET, EXPIRY, DEEPER, RECORD), ["S1"], 3),  # 2379: a date is not about the stock
        ((STRETCH, RECORD), ["S1", "S2"], 0),
        ((STANDING, MARKET), ["S1", "S2"], 0),  # the rank makes it about this stock
        # One that breaks a writing rule is not kept, and the next one takes its place.
        (("大盤{{market.state}}，跌三成", MARKET), ["S2"], 0),
        # A surplus one is not even checked, so it cannot cost a retry.
        ((MARKET, "大盤{{market.state}}，跌三成", STRETCH), ["S1", "S3"], 1),
    ],
)
def test_one_claim_on_the_market_or_the_record_is_kept(claims, kept, repeated):
    side = checked_side(*claims)
    assert [item.draft.id for item in side.claims] == kept
    assert side.repeated == repeated
    assert len(claims) == len(kept) + repeated + side.dropped
    assert all("raw" in r or "written-out" in r for r in side.reasons)


FALSE = {"text": MARKET, "checks": [{"left": "market.distance_pct", "op": "positive"}]}


def test_an_accepted_claim_is_kept_before_a_returned_one():
    side = checked_side(FALSE, RECORD)
    assert [(i.draft.id, i.claim.status) for i in side.claims] == [("S2", "accepted")]
    side = checked_side(FALSE, FALSE)
    assert [(i.draft.id, i.claim.status) for i in side.claims] == [("S1", "returned")]
    assert side.claims[0].claim.max_verdict is None and side.reasons == []


def test_a_later_claim_that_may_be_rated_higher_takes_the_place():
    side = checked_side("大盤近期報酬為{{market.ret_20d}}。", RECORD, MARKET)
    assert [(i.draft.id, i.ceiling) for i in side.claims] == [("S2", "stands")]
    assert (side.repeated, side.reasons) == (2, [])


def test_the_note_on_a_rejected_claim_holds_when_the_market_is_quoted_too():
    facts = facts_of()
    ids = ["flow.trust_streak", "market.state"]
    assert claim_check.ceiling(ids, facts, "bull") == "rejected"
    assert not claim_check.CEILING_REASONS["rejected"].startswith("只引用")


def test_the_side_may_name_a_claim_that_was_left_out():
    side = checked_side(MARKET, RECORD, STRETCH, strongest="S2")
    assert side.strongest is None and side.reasons == []


def test_a_claim_with_facts_only_in_its_list_gets_the_lowest_of_them():
    draft = ClaimDraft(id="B1", text="走勢仍不確定。", facts=["market.state", "revenue.yoy"])
    checked, _ = claim_check.check_claim(draft, facts_of(), "bull")
    assert checked.ceiling == "weak" and not checked.on_the_card


RANK_OUT = "強勢籌碼名單日名次只有{{stock.rank.chips}}，籌碼面沒有同步領先。"


@pytest.mark.parametrize(
    ("claims", "verdicts", "judge_pick", "own", "shown"),
    [
        # A wait day: the market claim stands, the one on this stock is only weak.
        ((MARKET, STRETCH), ("stands", "weak"), "S1", "S1", "S2"),
        # Among the claims on the stock: stands first, then the judge's pick, then its own.
        ((MARKET, STRETCH, RANK_OUT), ("stands", "weak", "stands"), "S2", "S1", "S3"),
        ((MARKET, STRETCH, STRETCH), ("stands", "weak", "weak"), "S3", "S2", "S3"),
        ((MARKET, STRETCH, STRETCH), ("stands", "weak", "weak"), "S1", "S3", "S3"),
        # The market claim only when nothing else is left.
        ((MARKET, STRETCH), ("stands", "rejected"), "S2", "S2", "S1"),
        ((MARKET,), ("stands",), "S1", "S1", "S1"),
        ((MARKET, {"text": STRETCH, "checks": [{"left": "revenue.yoy", "op": "negative"}]}),
         ("stands", None), "S1", "S2", "S1"),
        ((MARKET, STRETCH), ("rejected", "rejected"), "S1", "S1", None),
    ],
)
def test_the_strongest_claim_is_about_the_stock(claims, verdicts, judge_pick, own, shown):
    side = checked_side(*claims, strongest=own, chips=132)
    names = {item.draft.id: item.draft.id for item in side.claims}
    judged = claim_check.CheckedJudge(
        view="agree",
        rulings={
            f"S{n}": claim_check.CheckedRuling(verdict, [])
            for n, verdict in enumerate(verdicts, 1)
            if verdict
        },
    )
    assert playbook_debate._side_result(side, names, judged, judge_pick).strongest == shown
