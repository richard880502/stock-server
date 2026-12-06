"""Fixed-rule verdict tests: the same numbers must always give the same sentences."""

from __future__ import annotations

from quant_signal.quant.strategy_verdict import Check, Verdict, VerdictInput, judge


def _base(**overrides: object) -> VerdictInput:
    """A backtest that passes every rule; each test changes one field at a time."""
    fields: dict[str, object] = {
        "sample_dates": 67,
        "dates_with_picks": 65,
        "avg_picks": 18.4,
        "periods": 16,
        "total_return_pct": 78.24,
        "benchmark_return_pct": 22.05,
        "excess_return_pct": 56.19,
        "max_drawdown_pct": -19.67,
        "benchmark_max_drawdown_pct": -31.90,
        "period_win_share": 0.69,
        "start_excess_pct": (41.20, 52.10, 60.02),
        "excess_early_pct": 2.10,
        "excess_late_pct": 1.35,
        "cost_paid_pct": 1.234,
        "tried_before": 0,
    }
    fields.update(overrides)
    return VerdictInput(**fields)


def _check(verdict: Verdict, code: str) -> Check:
    """The check with this code, or a failure naming the missing code."""
    for item in verdict.checks:
        if item.code == code:
            return item
    raise AssertionError(f"no check named {code}")


def _codes(verdict: Verdict) -> list[str]:
    return [item.code for item in verdict.checks]


def test_enough_picks_ok() -> None:
    item = _check(judge(_base()), "enough_picks")
    assert item.ok is True
    assert item.text == "條件平均每次選出 18.4 檔，67 個取樣日中有 65 個選得出足夠的股票。"


def test_enough_picks_too_strict_stops_early() -> None:
    verdict = judge(_base(avg_picks=2.1, dates_with_picks=20))
    assert _codes(verdict) == ["enough_picks", "enough_periods"]
    item = _check(verdict, "enough_picks")
    assert item.ok is False
    assert item.text == (
        "選出的股票太少：平均每次只選出 2.1 檔，67 個取樣日中只有 20 個選得出至少 5 檔，"
        "樣本不足以判斷（條件可能太嚴，或較早的日子還沒有這些資料）。"
    )
    assert verdict.level == "insufficient"
    assert verdict.headline == "樣本不足，無法判斷這個策略"


def test_enough_picks_without_sample_dates() -> None:
    verdict = judge(_base(sample_dates=0, dates_with_picks=0))
    assert _check(verdict, "enough_picks").ok is False
    assert verdict.level == "insufficient"


def test_enough_periods_ok() -> None:
    item = _check(judge(_base()), "enough_periods")
    assert item.ok is True
    assert item.text == "資金曲線涵蓋 16 個持有期間。"


def test_enough_periods_too_few() -> None:
    verdict = judge(_base(periods=3))
    item = _check(verdict, "enough_periods")
    assert item.ok is False
    assert item.text == "只有 3 個持有期間（至少要 6 個），樣本不足以判斷。"
    assert verdict.level == "insufficient"
    assert len(verdict.checks) == 2


def test_enough_periods_without_curve() -> None:
    verdict = judge(_base(periods=None))
    item = _check(verdict, "enough_periods")
    assert item.ok is False
    assert item.text == "選得出股票的日子太少，畫不出資金曲線。"
    assert verdict.level == "insufficient"


def test_beats_universe_ok() -> None:
    item = _check(judge(_base()), "beats_universe")
    assert item.ok is True
    assert item.text == (
        "扣除手續費與證交稅後，這段期間報酬 +78.24%，"
        "同期全體流動股平均 +22.05%，高出 56.19 個百分點。"
    )


def test_beats_universe_loses() -> None:
    verdict = judge(
        _base(total_return_pct=-9.57, benchmark_return_pct=10.49, excess_return_pct=-20.06)
    )
    item = _check(verdict, "beats_universe")
    assert item.ok is False
    assert item.text == (
        "扣除手續費與證交稅後，這段期間報酬 -9.57%，"
        "同期全體流動股平均 +10.49%，落後 20.06 個百分點。"
    )
    assert verdict.level == "fail"
    assert verdict.headline == "過去這段期間沒有贏過全體平均"


def test_period_consistency() -> None:
    ok_item = _check(judge(_base()), "period_consistency")
    assert ok_item.ok is True
    assert ok_item.text == "16 個持有期間中，有 69% 的期間贏過全體平均。"

    weak = judge(_base(period_win_share=0.4))
    bad_item = _check(weak, "period_consistency")
    assert bad_item.ok is False
    assert bad_item.text == "16 個持有期間中，有 40% 的期間贏過全體平均。"
    assert weak.level == "weak"
    assert weak.headline == "過去有贏過全體平均，但有不穩定的地方"


def test_both_halves_ok() -> None:
    item = _check(judge(_base()), "both_halves")
    assert item.ok is True
    assert item.text == "前段與後段的平均超額報酬都是正的（前段 +2.10、後段 +1.35 個百分點）。"


def test_both_halves_split() -> None:
    item = _check(judge(_base(excess_late_pct=-0.80)), "both_halves")
    assert item.ok is False
    assert item.text == (
        "前段與後段表現不一致（前段 +2.10、後段 -0.80 個百分點），"
        "效果可能只出現在某一段時間。"
    )


def test_start_robust_ok() -> None:
    item = _check(judge(_base()), "start_robust")
    assert item.ok is True
    assert item.text == (
        "換成晚 1 到 3 週開始，結果仍然贏過全體平均（超額 +41.20 到 +60.02 個百分點）。"
    )


def test_start_robust_single_start() -> None:
    item = _check(judge(_base(start_excess_pct=(12.5,))), "start_robust")
    assert item.text == "換成晚 1 週開始，結果仍然贏過全體平均（超額 +12.50 個百分點）。"


def test_start_robust_depends_on_start() -> None:
    item = _check(judge(_base(start_excess_pct=(41.20, -5.00, 60.02))), "start_robust")
    assert item.ok is False
    assert item.text == (
        "換成晚幾週開始，3 種起點中有 1 種輸給全體平均，"
        "結果和起始時間點有關，可能帶有運氣成分。"
    )


def test_start_robust_skipped_when_empty() -> None:
    verdict = judge(_base(start_excess_pct=()))
    assert "start_robust" not in _codes(verdict)
    assert verdict.level == "pass"


def test_drawdown_ok() -> None:
    item = _check(judge(_base()), "drawdown")
    assert item.ok is True
    assert item.text == "期間最大回落 -19.67%，全體平均是 -31.90%。"


def test_drawdown_too_deep() -> None:
    item = _check(judge(_base(max_drawdown_pct=-51.57)), "drawdown")
    assert item.ok is False
    assert item.text == (
        "期間最大回落 -51.57%，比全體平均的 -31.90% 深了超過 10 個百分點，"
        "過程中要承受的虧損較大。"
    )


def test_pass_level() -> None:
    verdict = judge(_base())
    assert verdict.level == "pass"
    assert verdict.headline == "過去這段期間穩定贏過全體平均"
    assert _codes(verdict) == [
        "enough_picks",
        "enough_periods",
        "beats_universe",
        "period_consistency",
        "both_halves",
        "start_robust",
        "drawdown",
    ]
    assert all(item.ok for item in verdict.checks)


def test_fail_when_return_numbers_missing() -> None:
    verdict = judge(
        _base(
            total_return_pct=None,
            benchmark_return_pct=None,
            excess_return_pct=None,
        )
    )
    assert "beats_universe" not in _codes(verdict)
    assert verdict.level == "fail"


def test_checks_skipped_when_inputs_missing() -> None:
    verdict = judge(
        _base(
            period_win_share=None,
            excess_early_pct=None,
            excess_late_pct=None,
            max_drawdown_pct=None,
            benchmark_max_drawdown_pct=None,
        )
    )
    assert _codes(verdict) == [
        "enough_picks",
        "enough_periods",
        "beats_universe",
        "start_robust",
    ]
    assert verdict.level == "pass"


def test_nan_treated_as_missing() -> None:
    verdict = judge(
        _base(
            excess_return_pct=float("nan"),
            max_drawdown_pct=float("inf"),
            cost_paid_pct=float("nan"),
        )
    )
    codes = _codes(verdict)
    assert "beats_universe" not in codes
    assert "drawdown" not in codes
    assert verdict.level == "fail"
    assert len(verdict.caveats) == 2


def test_caveats_always_present() -> None:
    verdict = judge(_base())
    assert verdict.caveats[0] == "這是用過去資料回算的結果，不代表未來，也不是投資建議。"
    assert verdict.caveats[1] == "歷史只有一年多，而且以多頭為主，數字會隨資料累積而改變。"


def test_caveats_for_cost_and_previous_tries() -> None:
    verdict = judge(_base(cost_paid_pct=1.234, tried_before=3))
    assert verdict.caveats == (
        "這是用過去資料回算的結果，不代表未來，也不是投資建議。",
        "歷史只有一年多，而且以多頭為主，數字會隨資料累積而改變。",
        "期間累計付出的手續費與證交稅約占起始資金的 1.23%，未計滑價。",
        "你已經測試過 3 個不同的策略；在同一段歷史上試得越多，越容易剛好碰到一個過去看起來很好的。",
    )


def test_no_cost_caveat_when_cost_missing() -> None:
    verdict = judge(_base(cost_paid_pct=None, tried_before=0))
    assert len(verdict.caveats) == 2
