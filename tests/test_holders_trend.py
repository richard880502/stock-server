"""Tests for the weekly holder-concentration trend helper."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from quant_signal.domain.models import ShareholdingSnapshot
from quant_signal.quant.holders import concentration_trend

WEEK_1 = date(2024, 1, 1)


def week(number: int) -> date:
    """The Monday ``number`` weeks after the first test week."""
    return WEEK_1 + timedelta(weeks=number)


def make_snapshot(
    data_date: date,
    *,
    pct_ge400: float = 40.0,
    pct_ge1000: float = 12.0,
    retail_holders: int = 500_000,
    available_at: datetime | None = None,
    symbol: str = "2330",
) -> ShareholdingSnapshot:
    """One weekly snapshot; only the fields the trend reads vary."""
    return ShareholdingSnapshot(
        symbol=symbol,
        data_date=data_date,
        total_holders=900_000,
        total_shares=1_000_000,
        holders_ge400=120,
        pct_ge400=pct_ge400,
        holders_ge1000=40,
        pct_ge1000=pct_ge1000,
        retail_holders=retail_holders,
        retail_pct=55.0,
        source="test",
        available_at=available_at or datetime(2024, 1, 8, tzinfo=UTC),
    )


def test_fewer_than_two_rows_is_none():
    assert concentration_trend([]) is None
    assert concentration_trend([make_snapshot(WEEK_1)]) is None


def test_four_week_concentrating_run():
    rows = [
        make_snapshot(week(0), pct_ge400=30.0, pct_ge1000=8.0, retail_holders=600_000),
        make_snapshot(week(1), pct_ge400=32.5, pct_ge1000=9.0, retail_holders=560_000),
        make_snapshot(week(2), pct_ge400=34.0, pct_ge1000=10.5, retail_holders=520_000),
        make_snapshot(week(3), pct_ge400=36.25, pct_ge1000=11.0, retail_holders=480_000),
    ]
    trend = concentration_trend(rows)
    assert trend is not None
    assert trend.weeks == 4
    assert trend.steps == 3
    assert trend.first_date == week(0)
    assert trend.last_date == week(3)
    assert trend.big_pct_change == 6.25
    assert trend.whale_pct_change == 3.0
    assert trend.big_up_weeks == 3
    assert trend.concentrating_streak == 3
    assert trend.dispersing_streak == 0
    assert trend.retail_holders_change_pct == -20.0


def test_flat_week_breaks_both_streaks():
    rows = [
        make_snapshot(week(0), pct_ge400=30.0, retail_holders=600_000),
        make_snapshot(week(1), pct_ge400=32.0, retail_holders=560_000),
        make_snapshot(week(2), pct_ge400=32.0, retail_holders=560_000),
        make_snapshot(week(3), pct_ge400=35.0, retail_holders=500_000),
    ]
    trend = concentration_trend(rows)
    assert trend is not None
    assert trend.big_up_weeks == 2
    assert trend.concentrating_streak == 1
    assert trend.dispersing_streak == 0


def test_dispersing_run():
    rows = [
        make_snapshot(week(0), pct_ge400=45.0, retail_holders=400_000),
        make_snapshot(week(1), pct_ge400=43.0, retail_holders=450_000),
        make_snapshot(week(2), pct_ge400=41.0, retail_holders=500_000),
    ]
    trend = concentration_trend(rows)
    assert trend is not None
    assert trend.big_pct_change == -4.0
    assert trend.big_up_weeks == 0
    assert trend.dispersing_streak == 2
    assert trend.concentrating_streak == 0
    assert trend.retail_holders_change_pct == 25.0


def test_duplicate_dates_keep_newest_available_at():
    stale = make_snapshot(
        week(0),
        pct_ge400=30.0,
        retail_holders=600_000,
        available_at=datetime(2024, 1, 8, tzinfo=UTC),
    )
    fresh = make_snapshot(
        week(0),
        pct_ge400=31.0,
        retail_holders=580_000,
        available_at=datetime(2024, 1, 9, tzinfo=UTC),
    )
    rows = [fresh, make_snapshot(week(1), pct_ge400=33.0, retail_holders=540_000), stale]
    trend = concentration_trend(rows)
    assert trend is not None
    assert trend.weeks == 2
    assert trend.steps == 1
    assert trend.big_pct_change == 2.0
    assert trend.concentrating_streak == 1


def test_gap_cuts_the_series():
    rows = [
        make_snapshot(week(0), pct_ge400=20.0, retail_holders=700_000),
        make_snapshot(week(1), pct_ge400=25.0, retail_holders=650_000),
        make_snapshot(week(6), pct_ge400=30.0, retail_holders=600_000),
        make_snapshot(week(7), pct_ge400=32.0, retail_holders=550_000),
    ]
    trend = concentration_trend(rows)
    assert trend is not None
    assert trend.first_date == week(6)
    assert trend.last_date == week(7)
    assert trend.weeks == 2
    assert trend.steps == 1
    assert trend.big_pct_change == 2.0


def test_newest_run_of_one_week_is_none():
    rows = [make_snapshot(week(0)), make_snapshot(week(1)), make_snapshot(week(9))]
    assert concentration_trend(rows) is None


def test_gap_within_the_limit_keeps_the_series():
    rows = [
        make_snapshot(WEEK_1, pct_ge400=30.0),
        make_snapshot(WEEK_1 + timedelta(days=21), pct_ge400=33.0),
    ]
    trend = concentration_trend(rows)
    assert trend is not None
    assert trend.weeks == 2
    assert trend.steps == 1


def test_max_weeks_keeps_only_the_newest_window():
    rows = [
        make_snapshot(week(0), pct_ge400=10.0, retail_holders=800_000),
        make_snapshot(week(1), pct_ge400=20.0, retail_holders=700_000),
        make_snapshot(week(2), pct_ge400=30.0, retail_holders=600_000),
        make_snapshot(week(3), pct_ge400=40.0, retail_holders=500_000),
    ]
    trend = concentration_trend(rows, max_weeks=2)
    assert trend is not None
    assert trend.weeks == 2
    assert trend.steps == 1
    assert trend.first_date == week(2)
    assert trend.big_pct_change == 10.0


def test_zero_first_retail_count_has_no_change():
    rows = [
        make_snapshot(week(0), pct_ge400=30.0, retail_holders=0),
        make_snapshot(week(1), pct_ge400=33.0, retail_holders=100),
    ]
    trend = concentration_trend(rows)
    assert trend is not None
    assert trend.retail_holders_change_pct is None
    # Retail holders rose here, so the step does not count toward the concentrating streak.
    assert trend.concentrating_streak == 0
