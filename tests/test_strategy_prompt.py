"""Tests for the pure prompt builder in quant_signal.quant.strategy_prompt."""

from __future__ import annotations

import json
from dataclasses import dataclass

import pytest

from quant_signal.quant import strategy_spec
from quant_signal.quant.strategy_prompt import (
    MAX_GOAL,
    SYSTEM_PROMPT,
    build_catalogue,
    build_payload,
    clean_goal,
    key_sets,
)


@dataclass(frozen=True)
class Metric:
    """Stand-in for a screener metric definition."""

    key: str
    label: str
    group: str
    unit: str
    description: str
    kind: str = "number"


METRICS = (
    Metric("pe_ratio", "本益比", "value", "倍", "股價除以每股稅後純益"),
    Metric("trend_aligned", "均線多頭排列", "price", "", "收盤價在均線之上", "bool"),
    Metric("note", "備註", "info", "", "文字說明", "text"),
)
SCORES = {"quality_score": "品質分數", "momentum_score": "動能分數"}


def test_build_catalogue_drops_text_metrics() -> None:
    catalogue = build_catalogue(METRICS, SCORES)
    keys = [entry.key for entry in catalogue]
    assert "note" not in keys
    assert keys[:2] == ["pe_ratio", "trend_aligned"]


def test_build_catalogue_appends_scores_in_order() -> None:
    catalogue = build_catalogue(METRICS, SCORES)
    keys = [entry.key for entry in catalogue]
    assert keys[2:4] == ["quality_score", "momentum_score"]
    score = catalogue[2]
    assert score.kind == "score"
    assert score.group == "score"
    assert score.unit == "分"
    assert score.description == "0 到 100 分，分數越高代表這個面向在全市場的排名越前面"


def test_build_catalogue_appends_composite() -> None:
    catalogue = build_catalogue(METRICS, SCORES)
    assert catalogue[-1].key == "composite"
    assert catalogue[-1].label == "多因子參考分"
    assert catalogue[-1].kind == "score"


def test_build_catalogue_does_not_duplicate_composite() -> None:
    metrics = METRICS + (Metric("composite", "自訂綜合", "score", "分", "自訂"),)
    catalogue = build_catalogue(metrics, SCORES)
    assert [entry.key for entry in catalogue].count("composite") == 1
    composite = next(entry for entry in catalogue if entry.key == "composite")
    assert composite.label == "自訂綜合"


def test_key_sets_groups_by_kind() -> None:
    numeric, boolean, sort = key_sets(build_catalogue(METRICS, SCORES))
    assert numeric == frozenset(
        {"pe_ratio", "quality_score", "momentum_score", "composite"}
    )
    assert boolean == frozenset({"trend_aligned"})
    assert sort == numeric


def test_clean_goal_collapses_whitespace_and_newlines() -> None:
    assert clean_goal("  低\n\n估值\t便宜  的\n股票  ") == "低 估值 便宜 的 股票"


def test_clean_goal_drops_control_characters() -> None:
    assert clean_goal("高\u0000股息\u0007\n") == "高股息"


def test_clean_goal_cuts_to_max_goal() -> None:
    assert clean_goal("股" * (MAX_GOAL + 50)) == "股" * MAX_GOAL


def test_clean_goal_rejects_empty_text() -> None:
    with pytest.raises(ValueError, match="請先寫下你想找什麼樣的股票"):
        clean_goal("  \n\u0000\t ")


def test_build_payload_keys_without_errors() -> None:
    payload = build_payload("低估值高股息", build_catalogue(METRICS, SCORES))
    assert set(payload) == {"goal", "metrics", "limits", "output_format"}
    assert payload["goal"] == "低估值高股息"
    assert set(payload["output_format"]) == {
        "name",
        "filters",
        "sort",
        "order",
        "top_n",
        "hold_sessions",
        "rationale",
        "universe",
        "market_filter",
    }


def test_build_payload_keys_with_errors() -> None:
    payload = build_payload(
        "低估值高股息",
        build_catalogue(METRICS, SCORES),
        previous={"name": "舊策略"},
        errors=["name 不可為空", "sort 不在允許的排序欄位中"],
    )
    assert set(payload) == {
        "goal",
        "metrics",
        "limits",
        "output_format",
        "previous_attempt",
        "problems",
    }
    assert payload["previous_attempt"] == {"name": "舊策略"}
    assert payload["problems"] == ["name 不可為空", "sort 不在允許的排序欄位中"]


def test_build_payload_without_previous_maps_to_empty() -> None:
    payload = build_payload("目標", build_catalogue(METRICS, SCORES), errors=["缺少 name"])
    assert payload["previous_attempt"] == {}


def test_payload_limits_match_strategy_spec() -> None:
    payload = build_payload("目標", build_catalogue(METRICS, SCORES))
    limits = payload["limits"]
    assert limits == {
        "max_filters": strategy_spec.MAX_FILTERS,
        "top_n_min": strategy_spec.MIN_TOP,
        "top_n_max": strategy_spec.MAX_TOP,
        "hold_sessions": list(strategy_spec.HOLD_CHOICES),
        "max_name": strategy_spec.MAX_NAME,
        "max_rationale": strategy_spec.MAX_RATIONALE,
        "universe": list(strategy_spec.UNIVERSES),
        "market_filter_kind": list(strategy_spec.MARKET_FILTER_KINDS),
        "window_min": strategy_spec.WINDOW_RANGE[0],
        "window_max": strategy_spec.WINDOW_RANGE[1],
        "confirm_min": strategy_spec.CONFIRM_RANGE[0],
        "confirm_max": strategy_spec.CONFIRM_RANGE[1],
    }


def test_payload_lists_the_industries_only_when_they_are_known() -> None:
    catalogue = build_catalogue(METRICS, SCORES)
    payload = build_payload("目標", catalogue, industry_names=["半導體業", "通信網路業"])
    assert payload["limits"]["industries"] == ["半導體業", "通信網路業"]
    assert payload["limits"]["max_industries"] == strategy_spec.MAX_INDUSTRIES
    assert "industries" in payload["output_format"]
    plain = build_payload("目標", catalogue)
    assert "industries" not in plain["limits"] and "industries" not in plain["output_format"]
    assert "industries" in SYSTEM_PROMPT


def test_payload_metrics_mirror_catalogue() -> None:
    catalogue = build_catalogue(METRICS, SCORES)
    payload = build_payload("目標", catalogue)
    metrics = payload["metrics"]
    assert [item["key"] for item in metrics] == [entry.key for entry in catalogue]
    assert set(metrics[0]) == {"key", "label", "group", "unit", "kind", "description"}


def test_payload_is_json_able() -> None:
    payload = build_payload(
        "目標", build_catalogue(METRICS, SCORES), previous={"name": "舊"}, errors=["缺少 name"]
    )
    text = json.dumps(payload, ensure_ascii=False)
    assert "低估值" not in text
    assert json.loads(text)["limits"]["max_filters"] == strategy_spec.MAX_FILTERS


def test_system_prompt_content_and_length() -> None:
    assert "JSON" in SYSTEM_PROMPT
    assert "metrics" in SYSTEM_PROMPT
    assert len(SYSTEM_PROMPT) <= 2500


def test_build_payload_without_history_leaves_the_new_fields_out() -> None:
    payload = build_payload("目標", build_catalogue(METRICS, SCORES))
    assert all("history_dates" not in item for item in payload["metrics"])
    assert "min_history_dates" not in payload["limits"]
    assert "sample_dates" not in payload


def test_build_payload_reports_history_dates_and_min_history_dates() -> None:
    catalogue = build_catalogue(METRICS, SCORES)
    payload = build_payload(
        "目標",
        catalogue,
        history_dates={catalogue[0].key: 51},
        sample_dates=67,
        min_history_dates={5: 7, 20: 22, 60: 62},
    )
    metrics = payload["metrics"]
    assert [item["history_dates"] for item in metrics] == [51, 0, 0, 0, 0]
    assert payload["sample_dates"] == 67
    assert payload["limits"]["min_history_dates"] == {"5": 7, "20": 22, "60": 62}


def test_build_payload_with_history_is_json_able() -> None:
    payload = build_payload(
        "目標",
        build_catalogue(METRICS, SCORES),
        history_dates={"pe_ratio": 51},
        sample_dates=67,
        min_history_dates={5: 7},
    )
    text = json.dumps(payload, ensure_ascii=False)
    assert json.loads(text)["sample_dates"] == 67
    assert json.loads(text)["limits"]["min_history_dates"] == {"5": 7}


def test_system_prompt_mentions_the_history_fields() -> None:
    assert "history_dates" in SYSTEM_PROMPT
    assert "min_history_dates" in SYSTEM_PROMPT


def test_the_prompt_tells_the_model_about_the_universe_and_the_market_filter() -> None:
    for text in ('universe', '"tech"', 'non_tech', 'market_filter', 'index_above_ma'):
        assert text in SYSTEM_PROMPT
