"""Recording advice: stance line parsing, evidence trimming, the recorder and the proposal hook."""

from __future__ import annotations

import json
import logging
from datetime import date
from uuid import uuid4

import pytest
from paper_proposal_support import SYMBOL, answer, harness, real_context
from paper_support import THU, market_repo

from quant_signal.application.advice_recorder import (
    AdviceRecorder,
    headline_of,
    parse_stance_line,
    trim_evidence,
)
from quant_signal.application.llm_analysis import (
    DEBATE_PROMPT_VERSION,
    PROMPT_VERSION,
    STREAM_GUIDANCE_PROMPT,
    STREAM_GUIDANCE_PROMPT_VERSION,
)
from quant_signal.application.paper_proposals import TRADE_PROPOSAL_PROMPT_VERSION
from quant_signal.domain.advice import HEADLINE_LIMIT, TEXT_LIMIT
from quant_signal.domain.models import (
    DebateAnalysisReport,
    DebateCase,
    LLMAnalysisReport,
    LLMJudgement,
)
from quant_signal.infrastructure.memory import MemoryQuantRepository

# --- the stance line --------------------------------------------------------------


@pytest.mark.parametrize(
    ("last_line", "stance"),
    [
        ("立場：偏多", "bullish"),
        ("立場:中性", "neutral"),
        ("  立場 ： 謹慎  ", "cautious"),
        ("立場：偏空。", "bearish"),
    ],
)
def test_stance_line_is_split_off(last_line: str, stance: str) -> None:
    body, found = parse_stance_line(f"先觀察量能。\n\n{last_line}\n")

    assert found == stance
    assert body == "先觀察量能。"


@pytest.mark.parametrize(
    "text",
    ["", "沒有立場行", "立場：很樂觀", "立場：偏多\n後面還有一行", "我的立場：偏多"],
)
def test_text_without_a_stance_line_is_returned_unchanged(text: str) -> None:
    assert parse_stance_line(text) == (text, None)


def test_the_stream_prompt_asks_for_the_stance_line() -> None:
    assert STREAM_GUIDANCE_PROMPT_VERSION == "stream_guide_v2"
    for word in ("立場：偏多", "立場：中性", "立場：謹慎", "立場：偏空"):
        assert word in STREAM_GUIDANCE_PROMPT


def test_headline_is_the_first_real_line_without_markdown() -> None:
    assert headline_of("\n\n## **先觀望，等量能**\n其餘") == "先觀望，等量能"
    assert headline_of("- **條列**") == "條列"
    assert len(headline_of("字" * 1000)) == HEADLINE_LIMIT
    assert headline_of("   \n ") == ""


# --- trimming ---------------------------------------------------------------------


def test_trim_drops_series_and_keeps_the_rest() -> None:
    payload = {
        "symbol_signal": {"score": 61.0, "action": "hold"},
        "backtest": {
            "total_return": 0.2,
            "equity_curve": [{"d": i} for i in range(300)],
            "buy_hold_curve": [{"d": i} for i in range(300)],
            "transactions": [{"d": 1}],
        },
        "long_list": list(range(500)),
        "short_list": [1, 2, 3],
    }

    trimmed = trim_evidence(payload)

    assert trimmed == {
        "symbol_signal": {"score": 61.0, "action": "hold"},
        "backtest": {"total_return": 0.2},
        "short_list": [1, 2, 3],
    }
    assert "equity_curve" in payload["backtest"]  # the input is not modified


def test_trim_falls_back_to_the_key_list_when_still_too_big() -> None:
    payload = {"news": ["字" * 50 for _ in range(100)], "symbol_signal": {"score": 1}}

    assert trim_evidence(payload, max_bytes=500) == {
        "truncated": True,
        "keys": ["news", "symbol_signal"],
    }
    assert trim_evidence(payload, max_bytes=100_000) == payload


# --- the recorder -----------------------------------------------------------------


def _judgement(**overrides) -> LLMJudgement:
    base = {
        "headline": "多方較強",
        "stance": "bullish",
        "operation_guide": "分批試單，跌破支撐停損。",
        "key_evidence": ["訊號偏多"],
    }
    base.update(overrides)
    return LLMJudgement(**base)


async def _report(repo, **judgement) -> LLMAnalysisReport:
    context = await real_context(repo)
    return LLMAnalysisReport(
        symbol=SYMBOL,
        as_of=THU,
        model="fake-analyst",
        prompt_version=PROMPT_VERSION,
        generated_at=context.symbol_signal.data_available_at,
        judgement=_judgement(**judgement),
        context=context,
    )


async def _only_record(repo):
    records, total = await repo.list_advice(limit=10)
    assert total == 1
    return await repo.get_advice(records[0].id)


async def test_record_report_stores_the_guide_with_the_signal_baseline() -> None:
    repo = await market_repo()
    report = await _report(repo)
    payload = {"symbol_signal": report.context.symbol_signal.model_dump(mode="json")}
    user = uuid4()

    advice_id = await AdviceRecorder(repo).record_report(report, payload=payload, user_id=user)

    record = await _only_record(repo)
    assert record.id == advice_id and record.user_id == user
    assert record.kind == "guide" and record.channel == "web"
    assert record.prompt_version == PROMPT_VERSION and record.model == "fake-analyst"
    assert record.stance == "bullish" and record.headline == "多方較強"
    assert record.text == "分批試單，跌破支撐停損。"
    assert record.as_of == THU
    assert record.signal_action == report.context.symbol_signal.action.value
    assert record.signal_score == pytest.approx(report.context.symbol_signal.score)
    assert record.regime == report.context.symbol_signal.regime.value
    assert record.backdated is False and record.data_sufficient is True
    assert record.evidence == payload
    assert record.evidence_bytes == len(json.dumps(payload, ensure_ascii=False).encode())


async def test_overlong_text_and_headline_are_cut_not_rejected() -> None:
    repo = await market_repo()
    report = await _report(repo, headline="標" * 900, operation_guide="文" * 20_000)

    assert await AdviceRecorder(repo).record_report(report, payload={}) is not None

    record = await _only_record(repo)
    assert len(record.headline) == HEADLINE_LIMIT and len(record.text) == TEXT_LIMIT


async def test_record_debate_uses_the_judge_model_and_the_final_stance() -> None:
    repo = await market_repo()
    base = await _report(repo, stance="cautious", headline="先降低曝險")
    case = {"thesis": "t", "key_evidence": ["e"]}
    report = DebateAnalysisReport(
        symbol=SYMBOL,
        as_of=THU,
        model="fake-debater",
        judge_model="fake-judge",
        prompt_version=DEBATE_PROMPT_VERSION,
        generated_at=base.generated_at,
        bull_case=DebateCase(stance="bullish", **case),
        bear_case=DebateCase(stance="bearish", **case),
        judgement=base.judgement,
        context=base.context,
        data_sufficient=False,
    )

    await AdviceRecorder(repo).record_debate(report, payload={"x": 1}, channel="mcp")

    record = await _only_record(repo)
    assert record.kind == "debate" and record.channel == "mcp" and record.user_id is None
    assert record.model == "fake-debater" and record.judge_model == "fake-judge"
    assert record.stance == "cautious" and record.data_sufficient is False
    assert record.prompt_version == DEBATE_PROMPT_VERSION


async def test_record_guide_text_keeps_the_text_without_the_stance_line() -> None:
    repo = await market_repo()
    text = "## 先等回測確認\n條件成立再加碼。\n立場：謹慎"

    await AdviceRecorder(repo).record_guide_text(
        symbol=SYMBOL, as_of=THU, model="m", text=text, payload={}
    )

    record = await _only_record(repo)
    assert record.stance == "cautious"
    assert record.text == "## 先等回測確認\n條件成立再加碼。"
    assert record.headline == "先等回測確認"
    assert record.prompt_version == STREAM_GUIDANCE_PROMPT_VERSION


async def test_a_stream_without_a_stance_line_is_stored_with_no_stance() -> None:
    repo = await market_repo()

    await AdviceRecorder(repo).record_guide_text(
        symbol=SYMBOL, as_of=THU, model="m", text="只有一段文字", payload={}
    )

    assert (await _only_record(repo)).stance is None


async def test_backdated_when_two_sessions_already_follow_the_advice_date() -> None:
    repo = await market_repo()  # trading dates 11/25 and 11/26
    recorder = AdviceRecorder(repo)

    for as_of in (date(2026, 11, 26), date(2026, 11, 25), date(2026, 11, 24)):
        await recorder.record_guide_text(
            symbol=SYMBOL, as_of=as_of, model="m", text="x", payload={}
        )

    by_day = {r.as_of: r.backdated for r in (await repo.list_advice(limit=10))[0]}
    assert by_day == {
        date(2026, 11, 26): False,
        date(2026, 11, 25): False,  # only one later session
        date(2026, 11, 24): True,
    }


async def test_a_calendar_failure_means_not_backdated(caplog) -> None:
    repo = await market_repo()

    async def broken(*args, **kwargs):
        raise RuntimeError("calendar down")

    repo.list_market_trading_dates = broken  # type: ignore[method-assign]
    with caplog.at_level(logging.WARNING):
        advice_id = await AdviceRecorder(repo).record_guide_text(
            symbol=SYMBOL, as_of=date(2026, 11, 24), model="m", text="x", payload={}
        )

    assert advice_id is not None and (await _only_record(repo)).backdated is False


async def test_a_failing_repository_is_logged_and_swallowed(caplog) -> None:
    repo = MemoryQuantRepository()

    async def broken(record):
        raise RuntimeError("disk full")

    repo.save_advice = broken  # type: ignore[method-assign]
    with caplog.at_level(logging.WARNING):
        advice_id = await AdviceRecorder(repo).record_guide_text(
            symbol=SYMBOL, as_of=THU, model="m", text="x", payload={}
        )

    assert advice_id is None
    assert "could not record" in caplog.text


# --- proposals --------------------------------------------------------------------


async def test_creating_a_proposal_records_it_without_account_data() -> None:
    h = await harness(answer(entry_price=100.04, stop_loss=95, take_profit=112))
    user = h.user

    proposal = await h.create()

    record = await _only_record(h.repo)
    assert record.kind == "proposal" and record.source_id == proposal.id
    assert record.user_id == user and record.channel == "web"
    assert record.symbol == SYMBOL and record.name == "台泥" and record.as_of == THU
    assert record.stance == "bullish" and record.confidence == "medium"
    assert record.prompt_version == TRADE_PROPOSAL_PROMPT_VERSION
    assert record.model == "fake-trader"
    assert record.entry_price == proposal.order.limit_price
    assert record.stop_loss == proposal.stop_loss and record.take_profit == proposal.take_profit
    assert record.horizon_days == 20 and record.text.startswith("個股訊號轉強")
    assert record.signal_action is not None and record.signal_score is not None
    # market context only: no account, trading-rule or sizing data anywhere in the record
    assert record.evidence is not None
    assert "account" not in record.evidence and "trading_rules" not in record.evidence
    stored = record.model_dump_json()
    for forbidden in ("cash_available", "equity", str(h.account_id), "lots", "sizing"):
        assert forbidden not in stored


async def test_a_hold_proposal_is_neutral() -> None:
    h = await harness(
        answer(action="hold", entry_price=None, stop_loss=None, take_profit=None, size_hint=None)
    )

    await h.create()

    record = await _only_record(h.repo)
    assert record.stance == "neutral" and record.entry_price is None


async def test_a_proposal_survives_a_failing_advice_store() -> None:
    h = await harness(answer())

    async def broken(record):
        raise RuntimeError("storage down")

    h.repo.save_advice = broken  # type: ignore[method-assign]

    proposal = await h.create()

    assert proposal.status == "pending"
