"""營收驚奇: the two revenue metrics, the ``surprise`` family, its catalogue entry and preset."""

from __future__ import annotations

from datetime import UTC, datetime

import numpy as np
import pytest

from quant_signal.application.factor_study import PRESET_DESIGNED_ON
from quant_signal.application.screener import PRESET_BY_KEY
from quant_signal.application.strategy_lab import lab_catalogue
from quant_signal.domain.models import MonthlyRevenue
from quant_signal.quant import screener as s
from quant_signal.quant.revenue_trend import revenue_trend

# 25 consecutive months, oldest first
REVENUES = [
    100, 110, 95, 120, 130, 105, 115, 125, 118, 122, 140, 160,
    112, 118, 108, 126, 151, 109, 130, 131, 140, 125, 171, 168,
    190,
]  # fmt: skip


def _rows(revenues: list[int | None]) -> list[MonthlyRevenue]:
    """Monthly rows from 2024-01; ``None`` leaves that month out."""
    return [
        MonthlyRevenue(
            symbol="2330.TW",
            period=f"{2024 + i // 12:04d}-{i % 12 + 1:02d}",
            revenue=value,
            source="test",
            available_at=datetime(2024, 1, 1, tzinfo=UTC),
        )
        for i, value in enumerate(revenues)
        if value is not None
    ]


def _expected(revenues: list[int | None]) -> float:
    ly = []
    for t in range(12, len(revenues)):
        now, before = revenues[t], revenues[t - 12]
        if now is None or before is None or now <= 0 or before <= 0:
            ly.append(np.nan)
        else:
            ly.append(np.log(np.clip(now / before, 0.05, 20)))
    past = np.array(ly[-13:-1])
    past = past[~np.isnan(past)]
    return float((ly[-1] - past.mean()) / past.std(ddof=1))


def _surprise(revenues: list[int | None]) -> float | None:
    trend = revenue_trend(_rows(revenues))
    assert trend is not None
    return trend.surprise


def _vs_high(revenues: list[int | None]) -> float | None:
    trend = revenue_trend(_rows(revenues))
    assert trend is not None
    return trend.vs_12m_high_pct


def test_surprise_matches_the_numpy_reference_and_ignores_row_order() -> None:
    assert _surprise(REVENUES) == pytest.approx(_expected(REVENUES), abs=1e-4)
    shuffled = revenue_trend(list(reversed(_rows(REVENUES))))
    assert shuffled is not None and shuffled.surprise == _surprise(REVENUES)


def test_surprise_clips_extreme_ratios() -> None:
    revenues = [*REVENUES[:-1], REVENUES[12] * 1000]
    assert _surprise(revenues) == pytest.approx(_expected(revenues), abs=1e-4)
    assert _surprise(revenues) == _surprise([*REVENUES[:-1], REVENUES[12] * 100])


def test_surprise_needs_eight_of_the_previous_twelve_months() -> None:
    assert _surprise(REVENUES[-21:]) == pytest.approx(_expected(REVENUES[-21:]), abs=1e-4)
    assert _surprise(REVENUES[-20:]) is None  # only seven comparable months before
    # holes are not closed up: a missing month removes its own ratio and the one a year on
    holes: list[int | None] = list(REVENUES)
    for index in (13, 14, 15, 16):
        holes[index] = None
    assert _surprise(holes) == pytest.approx(_expected(holes), abs=1e-4)
    holes[17] = None
    assert _surprise(holes) is None


def test_surprise_is_none_without_a_comparable_latest_month_or_any_spread() -> None:
    no_twin: list[int | None] = list(REVENUES)
    no_twin[12] = None
    assert _surprise(no_twin) is None
    for bad in (0, -5):
        assert _surprise([*REVENUES[:-1], bad]) is None
        assert _surprise([*REVENUES[:12], bad, *REVENUES[13:]]) is None
    # every earlier month grew by exactly the same ratio
    flat = [*(v * 10 for v in REVENUES[:12]), *(v * 11 for v in REVENUES[:12]), 2000]
    assert _surprise(flat) is None


def test_revenue_against_the_prior_high() -> None:
    assert _vs_high(REVENUES) == pytest.approx((190 / 171 - 1) * 100, abs=0.01)
    assert _vs_high([*REVENUES[:-1], 90]) == pytest.approx((90 / 171 - 1) * 100, abs=0.01)
    eleven: list[int | None] = list(REVENUES)
    eleven[-5] = None
    assert _vs_high(eleven) is not None
    eleven[-6] = None
    assert _vs_high(eleven) is None
    assert _vs_high(REVENUES[-11:]) is None
    for bad in (0, -5):
        assert _vs_high([*REVENUES[:-1], bad]) is None
    assert _vs_high([*[0] * 12, 10]) is None


def test_official_metrics_carry_both_values() -> None:
    trend = revenue_trend(_rows(REVENUES))
    assert trend is not None
    out = s.official_metrics(datetime(2026, 2, 11).date(), trend=trend)
    assert out["revenue_surprise"] == trend.surprise
    assert out["revenue_vs_12m_high_pct"] == trend.vs_12m_high_pct


def test_surprise_score_needs_all_four_inputs_and_is_not_in_the_composite() -> None:
    assert "surprise" in s.STRICT_FAMILIES and "surprise" not in s.COMPOSITE_WEIGHTS
    keys = [key for key, _, _ in s.FAMILY_INPUTS["surprise"]]
    assert keys == ["revenue_surprise", "revenue_vs_12m_high_pct", "ret_5d", "high_52w_gap_pct"]
    assert all(w == 0.25 and how == "id" for _, w, how in s.FAMILY_INPUTS["surprise"])
    metrics = [dict.fromkeys(keys, float(i)) for i in range(5)]
    metrics += [{**dict.fromkeys(keys, 9.0), missing: None} for missing in keys]
    out = [scores["surprise"] for scores, _ in s.score_universe(metrics)]
    assert [value is not None for value in out] == [True] * 5 + [False] * 4
    assert out[4] > out[0]


def test_the_new_keys_are_in_the_strategy_lab_catalogue() -> None:
    catalogue = {entry.key: entry for entry in lab_catalogue()}
    assert "標準差" in catalogue["revenue_surprise"].description
    assert catalogue["revenue_vs_12m_high_pct"].unit == "%"
    assert catalogue["surprise"].label == "營收驚奇分數" and catalogue["surprise"].kind == "score"


def test_the_preset_is_defined() -> None:
    preset = PRESET_BY_KEY["revenue_surprise"]
    assert preset["sort"] == "surprise" and preset["order"] == "desc"
    assert preset["filters"] == [{"key": "avg_turnover_20d", "min": 50_000_000}]
    assert preset["exclude_risk"] is True and "不是買進建議" in preset["description"]
    assert "revenue_surprise" in PRESET_DESIGNED_ON
