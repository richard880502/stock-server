"""強勢籌碼: the three volume-ratio metrics, the ``chips`` family, its catalogue and preset."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from quant_signal.application.factor_study import PRESET_DESIGNED_ON
from quant_signal.application.screener import PRESET_BY_KEY
from quant_signal.application.strategy_lab import lab_catalogue
from quant_signal.quant import screener as s

N = 70
KEYS = ["ret_60d", "high_52w_gap_pct", "revenue_yoy_3m_pct"]
KEYS += ["margin_flow_ratio_20d", "dealer_flow_ratio_60d"]


def _history(
    *,
    n: int = N,
    volume: list[int] | None = None,
    margin_change: list[float | None] | None = None,
    margin_known: int | None = None,
) -> s.StockHistory:
    """Flat price; dealers buy 100 shares and foreigners sell 50 a day (the first 10 differ).

    ``margin_change`` is in lots; ``margin_known`` sessions have a margin balance.
    """
    volume = volume if volume is not None else [10_000] * n
    changes = margin_change if margin_change is not None else [2.0] * n
    known = n if margin_known is None else margin_known
    rows = []
    for i in range(n):
        dealer, foreign = (100, -50) if i >= n - 60 else (9_999, 9_999)
        balance = 500.0 if i < known else None
        rows.append(
            (
                date(2026, 1, 1) + timedelta(days=i),
                100.0,
                0.0,
                100.0,
                100.0,
                volume[i],
                volume[i] * 100.0,
                foreign,
                0,
                dealer,
                0,
                balance,
                changes[i] if i < known else None,
                None,
                None,
            )
        )
    return s.history_from_rows("2330.TW", "TSMC", "TW", rows)


def _metrics(history: s.StockHistory) -> dict:
    m = s.compute_metrics(history, history.dates[-1])
    assert m is not None
    return m


def test_the_three_ratios_by_hand() -> None:
    volume = [10_000] * (N - 20) + [40_000] * 20
    changes: list[float | None] = [500.0] * (N - 20) + [3.0] * 15 + [-1.0] * 5
    m = _metrics(_history(volume=volume, margin_change=changes))
    traded60 = 40 * 10_000 + 20 * 40_000
    assert m["dealer_flow_ratio_60d"] == pytest.approx(60 * 100 / traded60 * 100, abs=1e-3)
    assert m["foreign_flow_ratio_60d"] == pytest.approx(-60 * 50 / traded60 * 100, abs=1e-3)
    # 40 lots = 40,000 shares over the 800,000 shares of the same 20 sessions
    assert m["margin_flow_ratio_20d"] == pytest.approx(5.0)


def test_margin_flow_window_ends_at_the_last_reported_credit_day() -> None:
    volume = [10_000] * (N - 2) + [1_000_000] * 2
    m = _metrics(_history(volume=volume, margin_known=N - 2))
    assert m["margin_flow_ratio_20d"] == pytest.approx(40 * 1000 / 200_000 * 100)


def test_margin_flow_ratio_is_none_when_it_cannot_be_computed() -> None:
    missing: list[float | None] = [2.0] * N
    missing[-10] = None
    cases = {
        "a missing change": _history(margin_change=missing),
        "stale": _history(margin_known=N - 3),
        "no credit at all": _history(margin_known=0),
        "under 20 sessions of credit": _history(n=21, margin_known=19),
        "no volume": _history(volume=[10_000] * (N - 20) + [0] * 20),
    }
    for name, history in cases.items():
        assert _metrics(history)["margin_flow_ratio_20d"] is None, name


def test_the_metric_definitions() -> None:
    for key in ("margin_flow_ratio_20d", "dealer_flow_ratio_60d", "foreign_flow_ratio_60d"):
        metric = s.METRIC_BY_KEY[key]
        assert metric.unit == "%" and metric.decimals == 1 and metric.higher_is_better is True
        assert metric.group == ("credit" if key.startswith("margin") else "flow")


def test_chips_needs_all_five_inputs_and_is_not_in_the_composite() -> None:
    assert "chips" in s.STRICT_FAMILIES and "chips" not in s.COMPOSITE_WEIGHTS
    assert s.FAMILY_INPUTS["chips"] == [(key, 0.2, "id") for key in KEYS]
    metrics = [dict.fromkeys(KEYS, float(i)) for i in range(5)]
    metrics += [{**dict.fromkeys(KEYS, 9.0), missing: None} for missing in KEYS]
    out = [scores["chips"] for scores, _ in s.score_universe(metrics)]
    assert [value is not None for value in out] == [True] * 5 + [False] * 5
    assert out[4] > out[0]


def test_the_new_keys_are_in_the_strategy_lab_catalogue() -> None:
    catalogue = {entry.key: entry for entry in lab_catalogue()}
    assert "換算成股數" in catalogue["margin_flow_ratio_20d"].description
    assert catalogue["dealer_flow_ratio_60d"].unit == "%"
    assert catalogue["chips"].label == "強勢籌碼分數" and catalogue["chips"].kind == "score"


def test_the_preset_is_defined() -> None:
    preset = PRESET_BY_KEY["chip_momentum"]
    assert preset["label"] == "強勢籌碼"
    assert preset["sort"] == "chips" and preset["order"] == "desc"
    assert preset["filters"] == PRESET_BY_KEY["revenue_surprise"]["filters"]
    assert preset["requires"] == [
        "avg_turnover_20d",
        "margin_flow_ratio_20d",
        "dealer_flow_ratio_60d",
    ]
    assert preset["exclude_risk"] is True and "不是買進建議" in preset["description"]
    assert PRESET_DESIGNED_ON["chip_momentum"] == date(2026, 12, 23)
