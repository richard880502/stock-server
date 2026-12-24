"""The program checks of the debate: hand-written numbers, unknown ids, comparisons, grade
ceilings and banned words."""

from __future__ import annotations

from datetime import date

import pytest

from quant_signal.domain.playbook import (
    ClaimDraft,
    ComparisonDraft,
    DebaterOutput,
    Fact,
    JudgeOutput,
)
from quant_signal.quant import claim_check


def fact(fact_id, value, text, unit="", grade="untested"):
    return Fact(
        id=fact_id,
        label=fact_id,
        value=value,
        unit=unit,
        text=text,
        as_of=date(2026, 12, 18),
        source="test",
        grade=grade,
    )


FACTS = {
    f.id: f
    for f in (
        fact("price.close", 105.0, "105 元", "元"),
        fact("price.ma60", 110.0, "110 元", "元"),
        fact("trend.ret_5d", -3.0, "-3.0%", "%"),
        fact("stock.rank.surprise", 3.0, "第 3 名", "名", "tested_useful"),
        fact("flow.trust_streak", 5.0, "+5 日", "日", "tested_useless"),
        fact("risk.disposition", False, "否", grade="risk_only"),
        fact("news.1", "接單回溫", "「接單回溫」"),
    )
}


@pytest.mark.parametrize(
    "text",
    [
        "過去 60 日很強",
        "過去６０日很強",
        "漲幅二十多元",
        "上漲 20%",
        "上漲％",
        "百分之五",
        "有三分之一的機會",
        "營收成長三成",
        "本益比兩倍",
        "連續五天上漲",
        "大盤差一千點",
        "跌了十元",
        "只剩兩檔",
        "勝率四成七",
        "近三個月轉弱",
        "過去一年很強",
        "成交值上億元",
        "股價翻倍",
        "有一半的時間在漲",
        "排在第三名",
        "三 成",
        "站上三萬",
        "① 營收好",
    ],
)
def test_hand_written_numbers_are_blocked(text):
    assert claim_check.scan_text(text, FACTS)


@pytest.mark.parametrize(
    "text",
    [
        "收盤跌破季線，也在月線之下",
        "年線還在上揚，半年線走平",
        "三大法人一般不會一直買",
        "一旦大盤轉弱，這不一定成立",
        "唯一的支撐是營收，這是第一時間的反應",
        "統一看法是等下一個交易日再說",
        "前一天與這一波的走勢一樣，另一方面萬一轉弱",
        "有一點過熱，十分擁擠，千萬別只看一邊",
        "融資保證金的壓力",
        "收盤 {{price.close}} 低於季線 {{price.ma60}}",
    ],
)
def test_fixed_words_and_placeholders_pass(text):
    assert claim_check.scan_text(text, FACTS) == []


@pytest.mark.parametrize(
    "word", ["保證", "必漲", "穩賺", "穩賠", "目標價", "一定漲", "一定會跌", "停損價", "建議買進"]
)
def test_banned_words_fail_the_sentence(word):
    assert claim_check.scan_text(f"這檔{word}", FACTS)


def test_unknown_ids_and_broken_placeholders_fail():
    assert "unknown fact id 'price.nope'" in claim_check.scan_text("{{price.nope}}", FACTS)
    assert claim_check.scan_text("收盤 {price.close}", FACTS)
    draft = ClaimDraft(id="S1", text="走弱", facts=["nope"])
    assert claim_check.check_claim(draft, FACTS)[0] is None
    draft = ClaimDraft(id="S1", text="走弱", checks=[{"left": "nope", "op": "positive"}])
    assert claim_check.check_claim(draft, FACTS)[0] is None
    assert claim_check.check_claim(ClaimDraft(id="S1", text="走弱"), FACTS)[0] is None


def test_placeholders_become_the_fact_text():
    parts = claim_check.substitute("收盤 {{price.close}}，偏弱", FACTS)
    assert [(p.text, p.fact_id) for p in parts] == [
        ("收盤 ", None),
        ("105 元", "price.close"),
        ("，偏弱", None),
    ]


@pytest.mark.parametrize(
    ("check", "holds"),
    [
        ({"left": "price.close", "op": "lt", "right": "price.ma60"}, True),
        ({"left": "price.close", "op": "gt", "right": "price.ma60"}, False),
        ({"left": "trend.ret_5d", "op": "negative"}, True),
        ({"left": "trend.ret_5d", "op": "positive"}, False),
        ({"left": "risk.disposition", "op": "is_false"}, True),
        ({"left": "risk.disposition", "op": "is_true"}, False),
    ],
)
def test_comparisons_are_worked_out_and_a_false_one_returns_the_claim(check, holds):
    result = claim_check.evaluate_check(ComparisonDraft(**check), FACTS)
    assert result.holds is holds and result.text.endswith("成立")
    claim = claim_check.check_claim(ClaimDraft(id="S1", text="走弱", checks=[check]), FACTS)[0]
    assert claim.claim.status == ("accepted" if holds else "returned")


@pytest.mark.parametrize(
    "check",
    [
        {"left": "price.close", "op": "gt", "right": "trend.ret_5d"},  # different units
        {"left": "price.close", "op": "gt", "right": "news.1"},
        {"left": "news.1", "op": "positive"},
        {"left": "price.close", "op": "is_true"},
    ],
)
def test_a_comparison_that_cannot_be_made_fails_the_claim(check):
    assert isinstance(claim_check.evaluate_check(ComparisonDraft(**check), FACTS), str)


def test_the_evidence_grade_limits_the_verdict():
    assert claim_check.ceiling(["flow.trust_streak"], FACTS) == "rejected"
    assert claim_check.ceiling(["news.1"], FACTS) == "weak"
    assert claim_check.ceiling(["price.close", "flow.trust_streak"], FACTS) == "weak"
    assert claim_check.ceiling(["stock.rank.surprise", "news.1"], FACTS) == "stands"
    assert claim_check.cap("stands", "weak") == "weak"
    assert claim_check.cap("rejected", "weak") == "rejected"
    # A padded "facts" list does not lift a claim that only quotes the useless number.
    draft = ClaimDraft(
        id="B1", text="投信連買 {{flow.trust_streak}}", facts=["stock.rank.surprise"]
    )
    assert claim_check.check_claim(draft, FACTS)[0].ceiling == "rejected"


def test_a_side_keeps_what_passes_and_says_why_the_rest_did_not():
    output = DebaterOutput(
        claims=[
            {"id": "S1", "text": "收盤 {{price.close}} 偏弱"},
            {"id": "S2", "text": "跌了 60 天", "facts": ["price.close"]},
        ],
        strongest="S9",
        concede={"fact": "nope", "text": "排名靠前"},
    )
    side = claim_check.check_side(output, FACTS)
    assert [item.draft.id for item in side.accepted] == ["S1"]
    assert (side.dropped, side.concede, side.strongest) == (1, None, None)
    assert "claim S2: raw number '60' — use a {{fact_id}} placeholder" in side.reasons
    assert any(r.startswith("concede:") for r in side.reasons)
    assert any(r.startswith("strongest:") for r in side.reasons)


def test_the_judge_is_scanned_sentence_by_sentence():
    output = JudgeOutput(
        view="caution",
        rulings=[
            {"claim": "B1", "verdict": "stands", "reason": "排名 {{stock.rank.surprise}}。"},
            {"claim": "S1", "verdict": "weak", "reason": "跌了三成。只是短線。"},
            {"claim": "S7", "verdict": "weak", "reason": "無"},
        ],
        strongest_bull="B1",
        strongest_bear="B1",
        summary="S1 的說法偏弱。保證會漲。",
        watch_items=[
            {"text": "留意季線", "facts": ["price.ma60"]},
            {"text": "留意 100 元"},
            {"text": "留意量能", "facts": ["nope"]},
        ],
    )
    judged = claim_check.check_judge(output, FACTS, bull=["B1"], bear=["S1"])
    assert "".join(p.text for p in judged.summary) == "S1 的說法偏弱。"
    assert "".join(p.text for p in judged.rulings["S1"].reason) == "只是短線。"
    assert set(judged.rulings) == {"B1", "S1"}
    assert [w.fact_ids for w in judged.watch_items] == [["price.ma60"]]
    assert (judged.strongest_bull, judged.strongest_bear) == ("B1", None)
    assert judged.reasons
