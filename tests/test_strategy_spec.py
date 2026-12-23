"""Tests for the pure screening-strategy validator."""

from __future__ import annotations

import pytest

from quant_signal.quant.strategy_spec import (
    HOLD_CHOICES,
    MAX_FILTERS,
    MAX_NAME,
    SpecFilter,
    StrategySpec,
    parse_strategy,
)

NUMERIC = frozenset({"pe", "pb", "momentum_20"})
BOOL = frozenset({"is_dividend_payer"})
SORT = frozenset({"pe", "momentum_20", "market_cap"})

VALID = {
    "name": "低本益比動能",
    "filters": [
        {"key": "pe", "min": 0.0, "max": 15.0},
        {"key": "momentum_20", "min": 5},
        {"key": "is_dividend_payer", "equals": True},
    ],
    "sort": "momentum_20",
    "order": "desc",
    "top_n": 20,
    "hold_sessions": 20,
    "rationale": "便宜且動能強",
}

EXPECTED_CANONICAL = {
    "name": "低本益比動能",
    "filters": [
        {"key": "is_dividend_payer", "equals": True},
        {"key": "momentum_20", "min": 5.0},
        {"key": "pe", "min": 0.0, "max": 15.0},
    ],
    "sort": "momentum_20",
    "order": "desc",
    "top_n": 20,
    "hold_sessions": 20,
    "rationale": "便宜且動能強",
}


def _parse(raw: object) -> tuple[StrategySpec | None, list[str]]:
    return parse_strategy(raw, numeric_keys=NUMERIC, bool_keys=BOOL, sort_keys=SORT)


def test_valid_strategy_canonical_round_trip() -> None:
    spec, errors = _parse(VALID)
    assert errors == []
    assert spec is not None
    assert spec.canonical() == EXPECTED_CANONICAL
    assert spec.filters == (
        SpecFilter(key="pe", min=0.0, max=15.0),
        SpecFilter(key="momentum_20", min=5.0),
        SpecFilter(key="is_dividend_payer", equals=True),
    )


def test_defaults_are_filled_in() -> None:
    spec, errors = _parse({"name": "簡單", "sort": "pe"})
    assert errors == []
    assert spec is not None
    assert spec.filters == ()
    assert spec.order == "desc"
    assert spec.top_n == 20
    assert spec.hold_sessions == 20
    assert spec.rationale == ""
    assert spec.canonical()["filters"] == []


def test_rationale_is_trimmed_and_cut() -> None:
    spec, errors = _parse({**VALID, "rationale": f"  {'字' * 600}  "})
    assert errors == []
    assert spec is not None
    assert spec.rationale == "字" * 500


def test_raw_must_be_a_dict() -> None:
    spec, errors = _parse(["name"])
    assert spec is None
    assert "策略內容必須是物件" in errors[0]


def test_unknown_top_level_key_is_reported() -> None:
    _, errors = _parse({**VALID, "risk": "low"})
    assert any("不認得的欄位：risk" in message for message in errors)


def test_name_rules() -> None:
    _, errors = _parse({key: value for key, value in VALID.items() if key != "name"})
    assert any("缺少 name" in message for message in errors)

    _, errors = _parse({**VALID, "name": "   "})
    assert any("name 不可為空" in message for message in errors)

    _, errors = _parse({**VALID, "name": 7})
    assert any("name 必須是文字" in message for message in errors)

    _, errors = _parse({**VALID, "name": "名" * (MAX_NAME + 1)})
    assert any(f"name 長度不可超過 {MAX_NAME} 字" in message for message in errors)


def test_filters_must_be_a_list_of_a_size() -> None:
    _, errors = _parse({**VALID, "filters": {"key": "pe"}})
    assert any("filters 必須是清單" in message for message in errors)

    many = [{"key": "pe", "min": 1}] * (MAX_FILTERS + 1)
    _, errors = _parse({**VALID, "filters": many})
    assert any(f"filters 最多 {MAX_FILTERS} 個" in message for message in errors)

    _, errors = _parse({**VALID, "filters": ["pe"]})
    assert any("filters 第 1 項必須是物件" in message for message in errors)

    _, errors = _parse({**VALID, "filters": [{"min": 1}]})
    assert any("缺少 key" in message for message in errors)


def test_unknown_filter_key_is_reported() -> None:
    _, errors = _parse({**VALID, "filters": [{"key": "no_such_metric", "min": 1}]})
    assert any("不認得的篩選欄位：no_such_metric" in message for message in errors)


def test_duplicate_filter_key_is_reported() -> None:
    _, errors = _parse({**VALID, "filters": [{"key": "pe", "min": 1}, {"key": "pe", "max": 2}]})
    assert any("篩選欄位重複：pe" in message for message in errors)


def test_numeric_filter_needs_a_bound() -> None:
    _, errors = _parse({**VALID, "filters": [{"key": "pe"}]})
    assert any("篩選欄位 pe 需要 min 或 max" in message for message in errors)


def test_numeric_filter_rejects_bad_bounds() -> None:
    _, errors = _parse({**VALID, "filters": [{"key": "pe", "min": "20"}]})
    assert any("篩選欄位 pe 的 min 必須是數字" in message for message in errors)

    _, errors = _parse({**VALID, "filters": [{"key": "pe", "min": True}]})
    assert any("篩選欄位 pe 的 min 必須是數字" in message for message in errors)

    _, errors = _parse({**VALID, "filters": [{"key": "pe", "min": float("nan")}]})
    assert any("篩選欄位 pe 的 min 必須是有限數字" in message for message in errors)

    _, errors = _parse({**VALID, "filters": [{"key": "pe", "max": float("inf")}]})
    assert any("篩選欄位 pe 的 max 必須是有限數字" in message for message in errors)

    _, errors = _parse({**VALID, "filters": [{"key": "pe", "min": 9.0, "max": 1.0}]})
    assert any("篩選欄位 pe 的 min 不可大於 max" in message for message in errors)

    _, errors = _parse({**VALID, "filters": [{"key": "pe", "min": 1, "equals": True}]})
    assert any("篩選欄位 pe 不支援 equals" in message for message in errors)


def test_bool_filter_rules() -> None:
    _, errors = _parse({**VALID, "filters": [{"key": "is_dividend_payer"}]})
    assert any("篩選欄位 is_dividend_payer 需要 equals" in message for message in errors)

    _, errors = _parse({**VALID, "filters": [{"key": "is_dividend_payer", "equals": "yes"}]})
    assert any("篩選欄位 is_dividend_payer 的 equals 必須是布林值" in message for message in errors)

    _, errors = _parse(
        {**VALID, "filters": [{"key": "is_dividend_payer", "equals": True, "min": 1}]}
    )
    assert any("篩選欄位 is_dividend_payer 有不認得的欄位：min" in message for message in errors)


def test_unknown_field_inside_a_numeric_filter() -> None:
    _, errors = _parse({**VALID, "filters": [{"key": "pe", "min": 1, "unit": "x"}]})
    assert any("篩選欄位 pe 有不認得的欄位：unit" in message for message in errors)


def test_sort_rules() -> None:
    _, errors = _parse({key: value for key, value in VALID.items() if key != "sort"})
    assert any("缺少 sort" in message for message in errors)

    _, errors = _parse({**VALID, "sort": "unknown_metric"})
    assert any("sort 不在允許的排序欄位中：unknown_metric" in message for message in errors)

    _, errors = _parse({**VALID, "sort": 3})
    assert any("sort 必須是文字" in message for message in errors)


def test_order_rules() -> None:
    _, errors = _parse({**VALID, "order": "sideways"})
    assert any("order 只能是 desc 或 asc" in message for message in errors)

    spec, errors = _parse({**VALID, "order": "asc"})
    assert errors == []
    assert spec is not None
    assert spec.order == "asc"


def test_top_n_rules() -> None:
    _, errors = _parse({**VALID, "top_n": "20"})
    assert any("top_n 必須是整數" in message for message in errors)

    _, errors = _parse({**VALID, "top_n": True})
    assert any("top_n 必須是整數" in message for message in errors)

    _, errors = _parse({**VALID, "top_n": 4})
    assert any("top_n 必須介於" in message for message in errors)

    _, errors = _parse({**VALID, "top_n": 51})
    assert any("top_n 必須介於" in message for message in errors)


def test_hold_sessions_rules() -> None:
    _, errors = _parse({**VALID, "hold_sessions": 10})
    allowed = "、".join(str(choice) for choice in HOLD_CHOICES)
    assert any(f"hold_sessions 只能是 {allowed}" in message for message in errors)

    _, errors = _parse({**VALID, "hold_sessions": "20"})
    assert any("hold_sessions 只能是" in message for message in errors)

    spec, errors = _parse({**VALID, "hold_sessions": 60})
    assert errors == []
    assert spec is not None
    assert spec.hold_sessions == 60


def test_rationale_must_be_text() -> None:
    _, errors = _parse({**VALID, "rationale": 12})
    assert any("rationale 必須是文字" in message for message in errors)


def test_every_problem_is_reported_at_once() -> None:
    _, errors = _parse(
        {
            "name": "名" * (MAX_NAME + 1),
            "sort": "nope",
            "top_n": 0,
            "hold_sessions": 7,
            "filters": [{"key": "ghost", "min": 1}],
            "budget": 100,
        }
    )
    assert any("name 長度不可超過" in message for message in errors)
    assert any("sort 不在允許的排序欄位中" in message for message in errors)
    assert any("top_n 必須介於" in message for message in errors)
    assert any("hold_sessions 只能是" in message for message in errors)
    assert any("不認得的篩選欄位：ghost" in message for message in errors)
    assert any("不認得的欄位：budget" in message for message in errors)


def test_fingerprint_ignores_order_name_and_rationale() -> None:
    first, errors = _parse(VALID)
    assert errors == []
    second, errors = _parse(
        {
            **VALID,
            "name": "完全不同的名字",
            "rationale": "另一段理由",
            "filters": [
                {"key": "is_dividend_payer", "equals": True},
                {"key": "momentum_20", "min": 5.0},
                {"key": "pe", "min": 0.0, "max": 15.0},
            ],
        }
    )
    assert errors == []
    assert first is not None and second is not None
    assert first.fingerprint() == second.fingerprint()


def test_fingerprint_changes_when_a_bound_changes() -> None:
    first, errors = _parse(VALID)
    assert errors == []
    changed, errors = _parse({**VALID, "filters": [{"key": "pe", "min": 0.0, "max": 16.0}]})
    assert errors == []
    assert first is not None and changed is not None
    assert first.fingerprint() != changed.fingerprint()


KNOWN = frozenset({"半導體業", "通信網路業", "光電業"})


def _parse_industries(value: object) -> tuple[StrategySpec | None, list[str]]:
    return parse_strategy(
        {**VALID, "industries": value},
        numeric_keys=NUMERIC,
        bool_keys=BOOL,
        sort_keys=SORT,
        industry_names=KNOWN,
    )


def test_industries_are_kept_sorted_and_left_out_when_empty() -> None:
    spec, errors = _parse_industries(["通信網路業", " 半導體業 "])
    assert errors == [] and spec is not None
    assert spec.industries == ("半導體業", "通信網路業")
    assert spec.canonical()["industries"] == ["半導體業", "通信網路業"]
    for empty in (None, []):
        spec, errors = _parse_industries(empty)
        assert errors == [] and spec is not None
        assert spec.industries == () and "industries" not in spec.canonical()


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("半導體業", "必須是清單"),
        ([1], "每一項"),
        (["  "], "每一項"),
        (["半導體業", "半導體業"], "不可重複"),
        ([f"業{n}" for n in range(9)], "最多 8 個"),
        (["半導體"], "只能填官方產業別名稱"),
    ],
)
def test_bad_industries_are_refused(value: object, message: str) -> None:
    spec, errors = _parse_industries(value)
    assert spec is None
    assert any(message in error for error in errors), errors


def test_industries_cannot_be_checked_against_an_empty_table() -> None:
    spec, errors = parse_strategy(
        {**VALID, "industries": ["半導體業"]},
        numeric_keys=NUMERIC,
        bool_keys=BOOL,
        sort_keys=SORT,
        industry_names=frozenset(),
    )
    assert spec is None and errors == ["目前沒有產業分類資料，無法限定產業"]


def test_industries_change_the_fingerprint_whatever_their_order() -> None:
    plain, _ = _parse(VALID)
    one, _ = _parse_industries(["通信網路業", "半導體業"])
    two, _ = _parse_industries(["半導體業", "通信網路業"])
    assert plain is not None and one is not None and two is not None
    assert one.fingerprint() == two.fingerprint() != plain.fingerprint()


def test_fingerprints_without_industries_are_unchanged() -> None:
    """Pinned from before ``industries`` existed: stored runs are recognised by these.
    A strategy with a market filter is the exception: its rule changed, so it must not be
    answered with an old result."""
    raw = {
        "name": "x",
        "filters": [
            {"key": "pe", "min": 0, "max": 15},
            {"key": "is_dividend_payer", "equals": True},
        ],
        "sort": "momentum_20",
    }
    timed = {**raw, "universe": "tech", "market_filter": {"kind": "index_above_ma"}}
    prints = [
        spec.fingerprint()
        for spec, _errors in (_parse(raw), _parse({**raw, "industries": []}), _parse(timed))
        if spec is not None
    ]
    assert prints == [
        "424771f0bdbaa2781fef6050b3e42d07427ad52f7d97441d537a5aaaa8344211",
        "424771f0bdbaa2781fef6050b3e42d07427ad52f7d97441d537a5aaaa8344211",
        "374f1243bcadb794cbaaca4ecd9e7500018459b186751869036dbbd9ac6b7842",
    ]
