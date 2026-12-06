"""Status rules of the data-health report on synthetic inputs (no database)."""

from __future__ import annotations

from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from quant_signal.application.data_health_catalogue import Schedule
from quant_signal.application.data_health_schedule import (
    daily_due,
    is_last_session_of_week,
    monthly_due_date,
    period_due,
    quarterly_due_date,
    sessions_after,
    weekly_due,
)
from quant_signal.domain.data_health import (
    classify_cell,
    dataset_level,
    missing_run,
    partial_run,
    recent_normal,
    run_start,
)

TAIPEI = ZoneInfo("Asia/Taipei")
NONE: frozenset[date] = frozenset()


def at(day: date, clock: time) -> datetime:
    return datetime.combine(day, clock, TAIPEI)


# --- one cell ------------------------------------------------------------------------------


def cell(count, *, due, now, normal=1900.0, check_partial=True, due_day=None):
    return classify_cell(
        count=count,
        due=due,
        now=now,
        today=now.date(),
        normal=normal,
        due_day=due_day,
        check_partial=check_partial,
    )


def test_a_day_nothing_is_expected_for_is_not_expected():
    now = at(date(2026, 12, 7), time(20))
    assert cell(0, due=None, now=now) == "not_expected"
    # rows on a day that is not expected (a holiday) change nothing about the verdict
    assert cell(5, due=None, now=now) == "not_expected"


def test_after_the_due_moment_absence_is_missing_and_rows_are_complete():
    due = at(date(2026, 12, 4), time(19))
    now = at(date(2026, 12, 7), time(9))
    assert cell(0, due=due, now=now, due_day=due.date()) == "missing"
    assert cell(1950, due=due, now=now, due_day=due.date()) == "complete"


def test_far_fewer_rows_than_the_recent_normal_is_partial():
    due = at(date(2026, 12, 4), time(19))
    now = at(date(2026, 12, 7), time(9))
    assert cell(700, due=due, now=now) == "partial"
    assert cell(1200, due=due, now=now) == "complete"  # above 60% of 1900
    assert cell(700, due=due, now=now, check_partial=False) == "complete"
    assert cell(700, due=due, now=now, normal=None) == "complete"  # too little history to judge


def test_before_the_due_moment_nothing_is_missing():
    now = at(date(2026, 12, 7), time(18))
    due = at(date(2026, 12, 7), time(19))
    # expected later today
    assert cell(0, due=due, now=now, due_day=now.date()) == "pending"
    # a lagging dataset whose day is not due before a later day: not shown as anything
    later = at(date(2026, 12, 8), time(23, 30))
    assert cell(0, due=later, now=now, due_day=later.date()) == "not_expected"
    # half loaded and still arriving
    assert cell(300, due=due, now=now, due_day=now.date()) == "pending"
    # already complete early
    assert cell(1900, due=due, now=now, due_day=now.date()) == "complete"


# --- recent normal ---------------------------------------------------------------------------


def test_recent_normal_is_the_median_of_the_last_twenty_positive_counts():
    assert recent_normal([100, 100, 100]) is None  # fewer than five days
    assert recent_normal([0, 0, 10, 10, 10, 10, 10]) == 10.0  # zeros are not history
    history = [1] * 30 + [500] * 20
    assert recent_normal(history) == 500.0  # only the newest twenty count


# --- consecutive gaps ------------------------------------------------------------------------


def test_consecutive_missing_run_skips_weekends_and_pending_days():
    days = [date(2026, 12, d) for d in (1, 2, 3, 4, 5, 6, 7)]
    statuses = [
        "complete", "missing", "missing", "missing", "not_expected", "not_expected", "pending",
    ]  # fmt: skip
    assert missing_run(statuses) == 3
    assert run_start(days, statuses, 3) == date(2026, 12, 2)


def test_a_day_with_rows_ends_the_run_and_partial_counts_as_arrived():
    statuses = ["missing", "missing", "complete", "missing"]
    assert missing_run(statuses) == 1
    assert missing_run(["missing", "missing", "partial"]) == 0
    assert missing_run([]) == 0
    assert run_start([date(2026, 12, 1)], ["complete"], 0) is None


def test_levels():
    assert dataset_level(run=0, latest_status="complete", has_data=True, periodic=False) == "ok"
    assert dataset_level(run=1, latest_status="missing", has_data=True, periodic=False) == "watch"
    assert dataset_level(run=2, latest_status="missing", has_data=True, periodic=False) == "alert"
    # one missed monthly deadline is already serious
    assert dataset_level(run=1, latest_status="missing", has_data=True, periodic=True) == "alert"
    assert dataset_level(run=0, latest_status="partial", has_data=True, periodic=False) == "watch"
    assert dataset_level(run=0, latest_status=None, has_data=False, periodic=False) == "watch"


def test_consecutive_partial_days_escalate_to_alert_on_the_third():
    def level(partial):
        return dataset_level(
            run=0, latest_status="partial", has_data=True, periodic=False, partial=partial
        )

    assert (level(1), level(2), level(3)) == ("watch", "watch", "alert")
    # skipped days (weekend, pending, disabled) do not end the run; complete or missing do
    assert partial_run(["partial", "not_expected", "pending", "partial", "partial"]) == 3
    assert partial_run(["partial", "partial", "complete", "partial"]) == 1
    assert partial_run(["partial", "partial", "missing", "partial"]) == 1
    assert partial_run(["complete", "disabled"]) == 0


def test_an_accruing_day_stays_pending_instead_of_partial():
    now = at(date(2026, 12, 7), time(13))
    low = dict(
        count=60,
        due=at(date(2026, 12, 7), time(12)),
        now=now,
        today=now.date(),
        normal=200.0,
        due_day=now.date(),
    )
    assert classify_cell(**low) == "partial"
    assert classify_cell(**low, day_over=False) == "pending"
    # an empty accruing day is still missing once it is due
    assert classify_cell(**{**low, "count": 0}, day_over=False) == "missing"


def test_recent_normal_is_taken_over_complete_days_only():
    # the service feeds it complete days only, so a long run of low days leaves it untouched
    assert recent_normal([1950] * 8) == 1950.0


# --- calendar rules ----------------------------------------------------------------------------


def test_trading_day_schedule_has_no_due_moment_on_weekends_and_holidays():
    schedule = Schedule("tw", ready=time(19))
    assert daily_due(schedule, date(2026, 12, 5), NONE) is None  # Saturday
    assert daily_due(schedule, date(2026, 10, 9), NONE) is None  # national day, moved to Friday
    assert daily_due(schedule, date(2026, 12, 4), NONE) == at(date(2026, 12, 4), time(19))
    # an unscheduled closure found from the exchanges' own records
    assert daily_due(schedule, date(2026, 12, 4), frozenset({date(2026, 12, 4)})) is None


def test_lagging_dataset_is_due_two_sessions_later():
    schedule = Schedule("tw", ready=time(23, 30), lag_sessions=2)
    # Friday 12-04 + 2 sessions = Tuesday 12-08
    assert daily_due(schedule, date(2026, 12, 4), NONE) == at(date(2026, 12, 8), time(23, 30))
    # Wednesday 12-02 + 2 sessions = Friday
    assert daily_due(schedule, date(2026, 12, 2), NONE) == at(date(2026, 12, 4), time(23, 30))


def test_every_day_schedule_includes_weekends():
    assert daily_due(Schedule("every_day", ready=time(12)), date(2026, 12, 6), NONE) == at(
        date(2026, 12, 6), time(12)
    )


def test_us_series_follow_the_new_york_calendar_and_publication_lag():
    nasdaq = Schedule("us", series="nasdaq100")
    assert daily_due(nasdaq, date(2026, 11, 26), NONE) is None  # Thanksgiving
    due = daily_due(nasdaq, date(2026, 12, 4), NONE)
    assert due is not None and due.date() >= date(2026, 12, 5)  # published well after the close


def test_weekly_table_is_expected_for_the_last_session_of_the_week():
    assert is_last_session_of_week(date(2026, 12, 4), NONE)  # Friday
    assert not is_last_session_of_week(date(2026, 12, 3), NONE)
    # a Friday closure moves the week's last session to Thursday
    assert is_last_session_of_week(date(2026, 12, 3), frozenset({date(2026, 12, 4)}))
    assert weekly_due(date(2026, 12, 4), NONE) == at(date(2026, 12, 6), time(12))
    assert weekly_due(date(2026, 12, 3), NONE) is None


def test_statutory_deadlines_roll_to_the_next_session():
    assert monthly_due_date("2026-10", 10) == date(2026, 11, 10)
    assert monthly_due_date("2026-11", 10) == date(2026, 12, 10)
    assert monthly_due_date("2026-12", 10) == date(2027, 1, 11)  # Jan 10 2027 is a Sunday
    assert quarterly_due_date("2026Q3") == date(2026, 11, 16)  # Nov 14 is a Saturday
    assert quarterly_due_date("2026Q1") == date(2026, 5, 15)
    assert quarterly_due_date("2025Q4") == date(2026, 3, 31)  # the annual report
    assert quarterly_due_date("nonsense") is None
    # a period is missed only from the day after its deadline
    schedule = Schedule("monthly", deadline_day=10)
    assert period_due(schedule, "2026-10") == at(date(2026, 11, 11), time(0))


def test_sessions_after_counts_only_days_the_calendar_trades():
    # Friday 12-04 is the latest stored day; Monday and Tuesday have traded since
    assert sessions_after("tw", date(2026, 12, 4), date(2026, 12, 8)) == [
        date(2026, 12, 7),
        date(2026, 12, 8),
    ]
    assert len(sessions_after("every_day", date(2026, 12, 4), date(2026, 12, 8))) == 4
