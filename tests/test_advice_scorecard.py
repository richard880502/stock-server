"""Tests for the pure advice scorecard module."""

from __future__ import annotations

from datetime import UTC, date, datetime
from uuid import UUID, uuid4

from quant_signal.application.advice_scorecard import (
    ScoredSample,
    eligible,
    group_by,
    latest_per_sample_key,
    summarize,
)
from quant_signal.domain.advice import (
    MIN_RATE_SAMPLES,
    AdviceKind,
    AdviceRecord,
    AdviceStance,
)


def make_sample(
    *,
    kind: str = "guide",
    prompt_version: str = "v1",
    regime: str | None = "risk_on",
    stance: AdviceStance | None = "bullish",
    signal_action: str | None = "increase",
    return_pct: float = 0.0,
    excess_pct: float | None = None,
    first_hit: str | None = None,
    has_levels: bool = False,
) -> ScoredSample:
    return ScoredSample(
        kind=kind,
        prompt_version=prompt_version,
        regime=regime,
        stance=stance,
        signal_action=signal_action,
        return_pct=return_pct,
        excess_pct=excess_pct,
        first_hit=first_hit,
        has_levels=has_levels,
    )


def make_record(
    *,
    record_id: UUID | None = None,
    kind: AdviceKind = "guide",
    symbol: str = "2330",
    as_of: date = date(2024, 1, 2),
    created_at: datetime | None = None,
    model: str = "model-a",
    prompt_version: str = "v1",
    backdated: bool = False,
    data_sufficient: bool = True,
) -> AdviceRecord:
    return AdviceRecord(
        id=record_id or uuid4(),
        kind=kind,
        symbol=symbol,
        as_of=as_of,
        created_at=created_at or datetime(2024, 1, 2, 8, 0, tzinfo=UTC),
        model=model,
        prompt_version=prompt_version,
        backdated=backdated,
        data_sufficient=data_sufficient,
    )


def enough(samples: list[ScoredSample]) -> list[ScoredSample]:
    """The samples repeated past the threshold: rates and means stay the same."""
    return samples * MIN_RATE_SAMPLES


def test_summarize_empty_input_has_no_rates_and_zero_counts():
    group = summarize("all", [])
    assert group.key == "all"
    assert (group.count, group.directional, group.hits) == (0, 0, 0)
    assert (group.bullish, group.bearish) == (0, 0)
    assert (group.paired, group.paired_hits, group.signal_hits) == (0, 0, 0)
    assert group.hit_rate is None
    assert group.bullish_avg_return_pct is None
    assert group.bearish_avg_return_pct is None
    assert group.avg_directional_excess_pct is None
    assert group.paired_hit_rate is None
    assert group.signal_hit_rate is None
    assert (group.with_levels, group.target_first, group.stop_first) == (0, 0, 0)


def test_group_by_empty_input_is_empty():
    assert group_by([], "kind") == []
    assert group_by([], "stance") == []


def test_neutral_and_unknown_stances_count_but_are_not_directional():
    samples = [
        make_sample(stance="bullish", return_pct=1.0),
        make_sample(stance="neutral", return_pct=5.0),
        make_sample(stance=None, return_pct=-7.0),
    ]
    group = summarize("all", enough(samples))
    assert group.count == 3 * MIN_RATE_SAMPLES
    assert group.directional == group.hits == MIN_RATE_SAMPLES
    assert group.hit_rate == 1.0
    assert group.bullish_avg_return_pct == 1.0
    assert group.bearish_avg_return_pct is None


def test_a_stock_that_rose_after_bearish_advice_does_not_lift_the_bullish_average():
    samples = [
        make_sample(stance="bullish", return_pct=1.0),
        make_sample(stance="bearish", return_pct=20.0),
        make_sample(stance="cautious", return_pct=10.0),
    ]
    group = summarize("all", enough(samples))
    assert group.bullish == MIN_RATE_SAMPLES
    assert group.bearish == 2 * MIN_RATE_SAMPLES
    assert group.bullish_avg_return_pct == 1.0
    assert group.bearish_avg_return_pct == 15.0


def test_zero_return_is_not_a_hit_for_either_side():
    samples = [
        make_sample(stance="bullish", return_pct=0.0),
        make_sample(stance="bearish", return_pct=0.0),
    ]
    group = summarize("all", enough(samples))
    assert group.directional == 2 * MIN_RATE_SAMPLES
    assert group.hits == 0
    assert group.hit_rate == 0.0


def test_cautious_counts_as_minus_one():
    samples = [
        make_sample(stance="cautious", return_pct=-2.0),
        make_sample(stance="cautious", return_pct=3.0),
    ]
    group = summarize("all", enough(samples))
    assert group.hits == MIN_RATE_SAMPLES
    assert group.hit_rate == 0.5


def test_directional_excess_is_signed_and_skips_neutral_and_missing():
    samples = [
        make_sample(stance="bullish", excess_pct=0.2),
        make_sample(stance="bearish", excess_pct=1.0),
        make_sample(stance="neutral", excess_pct=9.0),
        make_sample(stance="bullish", excess_pct=None),
    ]
    group = summarize("all", enough(samples))
    # bullish +0.2, bearish -1 * 1.0 = -1.0, so (-0.8) / 2
    assert group.avg_directional_excess_pct == -0.4
    assert group.directional_excess_count == 2 * MIN_RATE_SAMPLES < group.directional


def test_rates_and_averages_are_rounded_to_four_decimals():
    samples = [
        make_sample(stance="bullish", return_pct=1.0),
        make_sample(stance="bullish", return_pct=-1.0),
        make_sample(stance="bullish", return_pct=-1.0),
    ]
    group = summarize("all", enough(samples))
    assert group.hit_rate == 0.3333
    assert group.bullish_avg_return_pct == -0.3333


def test_no_percentage_one_sample_short_of_the_threshold():
    sample = make_sample(stance="bullish", return_pct=1.0, excess_pct=0.5)
    short = summarize("all", [sample] * (MIN_RATE_SAMPLES - 1))
    assert short.directional == short.paired == MIN_RATE_SAMPLES - 1
    assert short.hit_rate is None
    assert short.bullish_avg_return_pct is None
    assert short.avg_directional_excess_pct is None
    assert short.paired_hit_rate is None
    assert short.signal_hit_rate is None

    full = summarize("all", [sample] * MIN_RATE_SAMPLES)
    assert full.hit_rate == full.paired_hit_rate == full.signal_hit_rate == 1.0
    assert full.bullish_avg_return_pct == 1.0
    assert full.avg_directional_excess_pct == 0.5


def test_ai_and_signal_are_compared_only_where_both_took_a_side():
    samples = [
        # both took a side
        make_sample(stance="bullish", signal_action="increase", return_pct=1.0),
        make_sample(stance="bullish", signal_action="reduce", return_pct=-1.0),
        make_sample(stance="bearish", signal_action="avoid", return_pct=1.0),
        # only one of them did
        make_sample(stance="bullish", signal_action="hold", return_pct=1.0),
        make_sample(stance="bullish", signal_action=None, return_pct=1.0),
        make_sample(stance="neutral", signal_action="increase", return_pct=1.0),
    ]
    group = summarize("all", enough(samples))
    assert group.directional == 5 * MIN_RATE_SAMPLES
    assert group.paired == 3 * MIN_RATE_SAMPLES
    assert group.paired_hits == MIN_RATE_SAMPLES
    assert group.signal_hits == 2 * MIN_RATE_SAMPLES
    assert group.paired_hit_rate == round(1 / 3, 4)
    assert group.signal_hit_rate == round(2 / 3, 4)


def test_levels_and_first_hit_counts():
    samples = [
        make_sample(has_levels=True, first_hit="target"),
        make_sample(has_levels=True, first_hit="stop"),
        make_sample(has_levels=True, first_hit="both"),
        make_sample(has_levels=False, first_hit=None),
    ]
    group = summarize("all", samples)
    assert group.with_levels == 3
    assert group.target_first == 1
    # "both" is counted as reaching the stop side too
    assert group.stop_first == 2


def test_group_by_sorts_by_count_then_key():
    samples = [
        make_sample(kind="guide"),
        make_sample(kind="guide"),
        make_sample(kind="debate"),
        make_sample(kind="proposal"),
        make_sample(kind="proposal"),
    ]
    groups = group_by(samples, "kind")
    assert [group.key for group in groups] == ["guide", "proposal", "debate"]
    assert [group.count for group in groups] == [2, 2, 1]


def test_group_by_uses_the_unknown_key_for_missing_values():
    samples = [
        make_sample(regime=None),
        make_sample(regime=None),
        make_sample(regime="risk_off"),
    ]
    groups = group_by(samples, "regime")
    assert [group.key for group in groups] == ["unknown", "risk_off"]
    assert groups[0].count == 2
    assert groups[1].count == 1


def test_group_by_stance_and_prompt_version():
    samples = [
        make_sample(stance="bullish", prompt_version="v1"),
        make_sample(stance="bullish", prompt_version="v2"),
        make_sample(stance=None, prompt_version="v2"),
    ]
    by_stance = group_by(samples, "stance")
    assert [group.key for group in by_stance] == ["bullish", "unknown"]
    by_version = group_by(samples, "prompt_version")
    assert [group.key for group in by_version] == ["v2", "v1"]


def test_eligible_requires_fresh_and_sufficient_data():
    assert eligible(make_record()) is True
    assert eligible(make_record(backdated=True)) is False
    assert eligible(make_record(data_sufficient=False)) is False
    assert eligible(make_record(backdated=True, data_sufficient=False)) is False


def test_latest_per_sample_key_is_empty_for_empty_input():
    assert latest_per_sample_key([]) == []


def test_latest_per_sample_key_keeps_the_newest_record():
    older = make_record(created_at=datetime(2024, 1, 2, 8, 0, tzinfo=UTC))
    newer = make_record(created_at=datetime(2024, 1, 3, 8, 0, tzinfo=UTC))
    assert latest_per_sample_key([older, newer]) == [newer]
    assert latest_per_sample_key([newer, older]) == [newer]


def test_latest_per_sample_key_breaks_a_tie_with_the_id():
    low = make_record(record_id=UUID("00000000-0000-0000-0000-000000000001"))
    high = make_record(record_id=UUID("00000000-0000-0000-0000-000000000002"))
    assert latest_per_sample_key([low, high]) == [high]
    assert latest_per_sample_key([high, low]) == [high]


def test_latest_per_sample_key_treats_a_different_key_as_a_different_sample():
    records = [
        make_record(model="model-a"),
        make_record(model="model-b"),
        make_record(symbol="2310"),
        make_record(kind="debate"),
        make_record(prompt_version="v2"),
        make_record(as_of=date(2024, 1, 3)),
    ]
    assert len(latest_per_sample_key(records)) == 6


def test_latest_per_sample_key_orders_the_result():
    early = make_record(
        record_id=UUID("00000000-0000-0000-0000-000000000001"),
        symbol="2330",
        as_of=date(2024, 1, 2),
        created_at=datetime(2024, 1, 2, 8, 0, tzinfo=UTC),
    )
    late = make_record(
        record_id=UUID("00000000-0000-0000-0000-000000000002"),
        symbol="2310",
        as_of=date(2024, 1, 2),
        created_at=datetime(2024, 1, 2, 9, 0, tzinfo=UTC),
    )
    next_day = make_record(
        record_id=UUID("00000000-0000-0000-0000-000000000003"),
        symbol="2312",
        as_of=date(2024, 1, 3),
        created_at=datetime(2024, 1, 3, 7, 0, tzinfo=UTC),
    )
    assert latest_per_sample_key([next_day, late, early]) == [early, late, next_day]


def test_latest_per_sample_key_uses_the_entry_session_when_given():
    friday = make_record(
        as_of=date(2024, 1, 5), created_at=datetime(2024, 1, 5, 12, 0, tzinfo=UTC)
    )
    saturday = make_record(
        as_of=date(2024, 1, 6), created_at=datetime(2024, 1, 6, 2, 0, tzinfo=UTC)
    )
    unmeasured = make_record(as_of=date(2024, 1, 6))
    entry = {friday.id: date(2024, 1, 5), saturday.id: date(2024, 1, 5)}

    assert latest_per_sample_key([friday, saturday], entry) == [saturday]
    # without an entry session the as_of is the day: two samples
    assert len(latest_per_sample_key([friday, saturday])) == 2
    assert latest_per_sample_key([friday, unmeasured], entry) == [friday, unmeasured]
